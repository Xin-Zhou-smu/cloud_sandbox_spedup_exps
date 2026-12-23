"""Local archive and retry index. No cloud calls."""
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import uuid

LAYOUT = json.loads((Path(__file__).parent / "swerpg/result_layout.json").read_text())
ROOT = Path(LAYOUT["root"])
if not ROOT.is_absolute():
    ROOT = Path(__file__).resolve().parent / ROOT
DIRECT = {"daytona-hub":"opencode-2.2.5", "daytona-codex":"codex-0.166.0",
          "daytona-claude":"claude-code-2.1.316"}


def atomic(path, text):
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex)
    tmp.write_text(text)
    tmp.replace(path)


def read(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


GROUPS = ("FAIL_TO_PASS", "PASS_TO_PASS")


PLATFORMS = ("daytona", "e2b", "docker")
HARBOR_CAMPAIGN_SIZES = {"without-kimi": 15, "kimi-only": 9, "all": 24}


def enabled(matrix, agent, model):
    return (agent in matrix.get("versions", {}) and model in matrix.get("response_models", {})
            and model not in matrix.get("skip_models", []) and agent in matrix.get("models", {}).get(model, []))


def pair_matrix(matrix, agent, model):
    """Freeze one explicit choice. The catalogue itself never schedules a job."""
    if not agent or not model:
        raise ValueError("Select both --agent and --model")
    if not enabled(matrix, agent, model):
        raise ValueError("Invalid or disabled agent/model combination")
    return dict(matrix, selected_agent=agent, selected_model=model, models={model:[agent]},
                response_models={model:matrix["response_models"][model]})


def harbor_matrix(matrix, instance, agent, model):
    """Bind a v2.1 campaign to exactly one approved CLI, model and task."""
    if not isinstance(instance, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", instance):
        raise ValueError("Invalid Harbor task ID")
    return dict(pair_matrix(matrix, agent, model), dataset="SWERPG-Bench-v2.1", instance_id=instance, harbor=True)


def pool_matrix(matrix, platform, instances, agent, model):
    """One explicit pair and a fixed, ordered set of distinct Harbor tasks."""
    if (platform not in PLATFORMS or not isinstance(instances, list) or not instances
            or any(not isinstance(i, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", i)
                   for i in instances) or len(set(instances)) != len(instances)):
        raise ValueError("Select one platform and distinct Harbor task IDs")
    snapshot = pair_matrix(matrix, agent, model)
    del snapshot["instance_id"]
    return dict(snapshot, dataset="SWERPG-Bench-v2.1", harbor=True, pool_platform=platform, pool_tasks=list(instances))


def capacity_matrix(matrix, tasks):
    """One isolated 10+10 admission test. No verifier or retry queue."""
    if (not isinstance(tasks, list) or len(tasks) != 20 or len(set(tasks)) != 20
            or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", t) for t in tasks)):
        raise ValueError("Expected 20 distinct task IDs")
    snapshot = pair_matrix(matrix, "codex", "og-6-2-astra-standard")
    del snapshot["instance_id"]
    return dict(snapshot, dataset="SWERPG-Bench-v2.1", experiment="sandbox-capacity",
                harbor=True, capacity_tasks=tasks)


def harbor_campaign(matrix, instance, scope):
    """Only an explicit scope may select multiple pairs."""
    if (scope not in HARBOR_CAMPAIGN_SIZES or not isinstance(instance, str)
            or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", instance)):
        raise ValueError("Invalid v2.1 Harbor campaign")
    models = {}
    for model, agents in matrix["models"].items():
        if model in matrix["skip_models"]:
            continue
        if scope != "all" and (model == "kimi-k2-7-code-standard") != (scope == "kimi-only"):
            continue
        if any(not enabled(matrix, a, model) for a in agents):
            raise ValueError("Invalid Harbor pair")
        models[model] = list(agents)
    return dict(matrix, dataset="SWERPG-Bench-v2.1", instance_id=instance, harbor=True,
                harbor_scope=scope, job_order="pair-first", models=models,
                response_models={m:matrix["response_models"][m] for m in models})


def campaign_jobs(batch):
    """Archived platform-first batches must retain their original position numbers."""
    if "pool_tasks" in batch:
        return [(batch["pool_platform"], batch["selected_agent"], batch["selected_model"]) for _ in batch["pool_tasks"]]
    pairs = [(a, m) for m, agents in batch["models"].items() for a in agents]
    if batch.get("job_order") == "pair-first":
        return [(p, a, m) for a, m in pairs for p in PLATFORMS]
    return [(p, a, m) for p in PLATFORMS for a, m in pairs]


def parallel_matrix(matrix, model, agent):
    """Limit parallel trials to one explicitly selected pair."""
    permitted = {("opencode", "kimi-k2-7-code-standard"),
                 ("mini-swe-agent", "deepseek-v4-1-flash-1214-standard"),
                 ("mini-swe-agent", "kimi-k2-7-code-standard"),
                 ("pi", "deepseek-v4-1-flash-1214-standard"),
                 ("pi", "kimi-k2-7-code-standard")}
    if (agent, model) not in permitted:
        raise ValueError("Parallel trial not enabled for this combination")
    return dict(pair_matrix(matrix, agent, model), parallel_platforms=True)


def validate_campaign(matrix, batch):
    """Rebuild the selection from the current allowlist and check the frozen snapshot."""
    agent, model = batch.get("selected_agent"), batch.get("selected_model")
    if batch.get("dataset") == "SWERPG-Bench-v2.1":
        if "pool_tasks" in batch:
            expected = pool_matrix(matrix, batch["pool_platform"], batch["pool_tasks"], agent, model)
        elif "harbor_scope" in batch:
            expected = harbor_campaign(matrix, batch.get("instance_id"), batch["harbor_scope"])
        else:
            expected = harbor_matrix(matrix, batch.get("instance_id"), agent, model)
    elif batch.get("parallel_platforms"):
        expected = parallel_matrix(matrix, model, agent)
    else:
        expected = pair_matrix(matrix, agent, model)
        if batch.get("harbor"):
            if agent != "pi" or model != "deepseek-v4-1-flash-1214-standard":
                raise ValueError("Invalid Harbor pilot")
            expected["harbor"] = True
    if "optional_agents" in batch:
        # Previously, mini and Pi were separate. Their old v1.3 serial snapshots
        # retained both models and filtered by selected_model after numbering.
        choices = {a: [m for m, agents in matrix["models"].items() if a in agents]
                   for a in ("mini-swe-agent", "pi")}
        expected["optional_agents"] = choices
        expected.pop("job_order", None)
        if not batch.get("dataset") and not batch.get("parallel_platforms") and agent in choices:
            expected["models"] = {m: [agent] for m in choices[agent]}
            expected["response_models"] = {m: matrix["response_models"][m] for m in choices[agent]}
    if batch != expected or campaign_jobs(batch) != campaign_jobs(expected):
        raise ValueError("Configuration differs from saved campaign")
    return expected


def tokenhub_matrix():
    matrix = read(Path(__file__).parent / "swerpg/experiment_matrix.json")
    agent, model = os.getenv("TH_AGENT"), os.getenv("TH_MODEL")
    series = os.getenv("TH_SERIES")
    batch = read(ROOT/"series"/series/"matrix.json") if series else {}
    harbor = os.getenv("TH_HARBOR") == "1"
    parallel = os.getenv("TH_PARALLEL_PLATFORMS") == "1"
    if bool(batch.get("harbor")) != harbor:
        raise ValueError("Harbor setting differs from campaign")
    if parallel:
        if (not series or not batch.get("parallel_platforms") or os.getenv("RETRY_OF")
                or series != (ROOT/"tokenhub-current").read_text().strip()):
            raise ValueError("Configuration differs from parallel campaign")
    elif batch.get("parallel_platforms") and not os.getenv("RETRY_OF"):
        raise ValueError("Only an explicit retry may run a parallel trial alone")
    if not series:
        return pair_matrix(matrix, agent, model)
    if "capacity_tasks" in batch:
        pos = int(os.environ["TH_POSITION"])
        if (batch != capacity_matrix(matrix, batch["capacity_tasks"]) or not 1 <= pos <= 20
                or os.getenv("TH_PLATFORM") != ("e2b" if pos <= 10 else "docker")
                or (agent, model) != (batch["selected_agent"], batch["selected_model"])
                or os.getenv("RETRY_OF") or not os.getenv("TH_CAPACITY_FD")):
            raise ValueError("Wrong concurrency probe selection")
        return dict(batch, instance_id=batch["capacity_tasks"][pos-1])
    snapshot = validate_campaign(matrix, batch)
    jobs = campaign_jobs(snapshot)
    position = int(os.getenv("TH_POSITION", "0"))
    if (not 1 <= position <= len(jobs) or jobs[position-1] != (os.getenv("TH_PLATFORM"), agent, model)
            or snapshot.get("selected_model", model) != model or not enabled(matrix, agent, model)):
        raise ValueError("Position or pair differs from saved campaign")
    if "pool_tasks" in snapshot:
        snapshot["instance_id"] = snapshot["pool_tasks"][position-1]
    return snapshot


def expected_tests(instance):
    with Path(LAYOUT["test_source"]).open() as source:
        for line in source:
            if instance not in line:
                continue
            row = json.loads(line)
            if row["instance_id"] == instance:
                tests = {key: row[key] for key in GROUPS}
                for names in tests.values():
                    if (not isinstance(names, list) or not all(isinstance(n,str) and n for n in names)
                            or len(names) != len(set(names))):
                        raise ValueError("Invalid official test IDs")
                a, b = tests.values()
                if not (a or b) or set(a).intersection(b):
                    raise ValueError("Empty or conflicting official test lists")
                return tests
    raise ValueError(f"Missing test manifest for {instance}")


def harbor_grading_error(folder, meta, tests):
    """v2.1 can use JUnit XML, pytest JSON or text. Check the official parser's statuses."""
    if meta.get("verifier_exit_code") != 0 or meta.get("missing_verifier_files") != []:
        return "v2.1 verifier did not finish archiving"
    result = read(folder/"results.json")
    report = read(folder/"report.json")
    codes = read(folder/"stage_exit_codes.json")
    status = read(folder/"status.json")
    parser = report.get("parser")
    if (not isinstance(parser,dict) or parser.get("ok") is not True or not status
            or parser.get("status_count") != len(status) or result.get("complete") is not True
            or report.get("instance_id") != meta["instance_id"]
            or any(result.get(k) != v for k,v in report.items())):
        return "incomplete or inconsistent v2.1 parser report"
    code = codes.get("test")
    if (type(code) is not int or code not in (0,1) or (code and "fail" not in status.values())
            or report.get("exit_code") != code or report.get("stage_exit_codes") != codes
            or any(codes.get(k) != 0 for k in ("test_patch","agent_patch","rebuild","print"))):
        return "invalid v2.1 stage exit codes"
    with (folder/"tests.log").open("rb") as stream:
        if report.get("log_sha256") != hashlib.file_digest(stream, "sha256").hexdigest():
            return "v2.1 test log mismatch"
    resolved = True
    for key in GROUPS:
        if not tests[key] or len(set(tests[key])) != len(tests[key]):
            return f"{key}: invalid manifest"
        if any(status.get(name) not in ("pass","fail") for name in tests[key]):
            return f"{key}: missing or skipped test"
        ok = sorted(name for name in tests[key] if status[name] == "pass")
        failed = sorted(name for name in tests[key] if status[name] == "fail")
        if (report.get(key) != dict(success=ok, failure=failed, skipped=[], missing=[])
                or result.get(key+"_counts") != {"pass":len(ok),"fail":len(failed),"unexecuted":0}):
            return f"{key}: inconsistent v2.1 test IDs or counts"
        resolved = resolved and not failed
    reward = folder/"reward.txt"
    if (result.get("resolved") is not resolved or not reward.is_file()
            or reward.read_bytes() != (b"1\n" if resolved else b"0\n")):
        return "inconsistent Harbor reward"
    return None


def grading_error(folder):
    meta = read(folder/"metadata.json")
    if meta.get("timed_out_phase") in ("agent", "grading"):
        return "phase timeout"
    if not all((folder/f).is_file() for f in LAYOUT["files"]):
        return "missing artifacts"
    tests = meta.get("expected_tests")
    if (not isinstance(tests,dict) or not any(tests.get(k) for k in GROUPS)
            or any(not isinstance(tests.get(k),list) or
                   not all(isinstance(n,str) and n for n in tests[k]) for k in GROUPS)):
        return "missing test manifest"
    if meta.get("dataset") == "SWERPG-Bench-v2.1":
        return harbor_grading_error(folder, meta, tests)
    result = read(folder/"results.json")
    code = result.get("exit_code")
    if (type(code) is not int or code not in (0,1)
            or read(folder/"report.json").get("exit_code") != code):
        return "invalid pytest exit status"
    log = (folder/"tests.log").read_text(errors="replace")
    if not re.search(r"^=+ .* in [0-9.]+s.*=+\s*\Z",log,re.M):
        return "pytest summary missing"
    observed = {}
    for name,status in re.findall(r"^(\S+::.+?)\s+(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b",log,re.M):
        observed.setdefault(name,set()).add(status)
    passed = code == 0
    for k in GROUPS:
        group = result.get(k)
        expected = tests.get(k)
        if not isinstance(group,dict) or not isinstance(expected,list):
            return f"{k}: missing group"
        names = []
        counts = {}
        for bucket,field,allowed in (("success","pass",{"PASSED"}),("failure","fail",{"FAILED","ERROR"}),
                                     ("missing","unexecuted",set()),("skipped","unexecuted",set())):
            items = group.get(bucket)
            if not isinstance(items,list) or not all(isinstance(n,str) for n in items):
                return f"{k}: invalid {bucket}"
            if items and not allowed:
                return f"{k}: {bucket} {items[0]}"
            for name in items:
                if not observed.get(name) or not observed[name] <= allowed:
                    return f"{k}: log mismatch {name}"
            counts[field] = counts.get(field,0)+len(items)
            names.extend(items)
        if len(set(names)) != len(names) or sorted(names) != sorted(expected):
            return f"{k}: test IDs differ from manifest"
        actual = result.get(k+"_counts")
        if actual != counts or not all(type(v) is int for v in actual.values()):
            return f"{k}: incorrect counts"
        passed = passed and not counts["fail"]
    if result.get("resolved") is not passed:
        return "inconsistent resolved flag"
    return None


def graded(folder):
    return grading_error(folder) is None


def collect_pilot(folder, meta):
    workspace = Path(meta["workspace"])
    if read(workspace/"metadata.json").get("run_id") != folder.name:
        return
    for name in (set(LAYOUT["files"])-{"metadata.json"}) | {
            "agent.id","test.id","probe.jsonl","probe.err","solve.log","test-stage.log"}:
        src = workspace/name
        if src.is_file() and not src.is_symlink():
            shutil.copyfile(src, folder/name)


def recover():
    # The supervisor and its bash worker share an advisory lock until both exit.
    for folder in (ROOT/"running").glob("*/*/*/*/*/*/*"):
        try:
            owner = (folder/".owner").open("r")
        except FileNotFoundError:
            continue
        with owner:
            try:
                fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            meta = read(folder/"metadata.json")
            if not meta or not folder.exists():
                continue
            if meta.get("workspace"):
                collect_pilot(folder,meta)
            if meta.get("cleanup") not in ("verified_deleted","not_started"):
                meta["cleanup"] = "unconfirmed"
            meta["failure"] = "supervisor exited before archiving"
            atomic(folder/"metadata.json",json.dumps(meta,indent=2))
            move_result(folder,meta.get("runner"))


def reason(folder, meta):
    if meta.get("timed_out_phase") in ("agent", "grading"):
        return meta.get("failure") or meta["timed_out_phase"] + " timeout"
    if meta.get("timed_out"):
        return "timeout"
    if meta.get("failure"):
        return meta["failure"]
    if meta.get("attempt_exit_code") == 130:
        return "interrupted"
    if meta.get("grading_error"):
        return meta["grading_error"]
    if meta.get("provider")=="TokenHub" and (folder/"solve.log").is_file():
        text = (folder/"solve.log").read_text(errors="replace")
        if "RuntimeError: probe mismatch" in text:
            return "模型探测未返回要求的文本"
        if "401 Client Error: Unauthorized for url: https://public-api.docker.com/" in text:
            return "Docker management HTTP 401"
        if re.search(r"^agent [0-9]+ 124 ",text,re.M):
            return f"agent command timed out ({meta.get('agent_timeout_seconds',1500)}s)"
        error = re.search(r"^(probe|agent) ([45]\d\d) set\(\)",text,re.M)
        if error:
            return f"TokenHub HTTP {error[2]} during {error[1]}"
    for name, stage in (("results.json","grading"), ("test.id","testing"),
                        ("agent.patch","patch"), ("solve.log","agent"),
                        ("probe-stage.log","probe"), ("setup.log","setup")):
        if (folder/name).exists():
            return stage
    return "preparation"


def refresh():
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / ".index.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        recover()
        old = read(ROOT / "retry_history.json")
        marker = ROOT / "tokenhub-current"
        current = marker.read_text().strip() if marker.exists() else None
        pool_series = {p: (ROOT/f"tokenhub-current-{p}").read_text().strip()
                       for p in PLATFORMS if (ROOT/f"tokenhub-current-{p}").exists()}
        matrix = read(Path(__file__).parent / "swerpg/experiment_matrix.json")
        records = []
        children = {}
        for state in LAYOUT["states"]:
            for folder in (ROOT/state).glob("*/*/*/*/*/*/*"):
                if not folder.is_dir():
                    continue
                m = read(folder/"metadata.json")
                parent = m.get("retry_of") or old.get(folder.name)
                if parent:
                    children[parent] = folder.name
                records.append((state, folder, m))
        pending, rows = [], []
        for state, folder, m in sorted(records, key=lambda r:r[1].name):
            detail = ""
            marker_series = pool_series.get(m.get("pool_platform"), current)
            if state == "incomplete" and m.get("experiment")=="sandbox-capacity":
                detail = "并发测试，未评分 | " + (m.get("failure") or m.get("capacity_status","未完成"))
            elif state == "incomplete" and marker_series and m.get("provider")=="TokenHub" and m.get("series")!=marker_series:
                detail = reason(folder, m) + " | 历史批次"
            elif state=="incomplete" and m.get("provider")=="TokenHub" and not enabled(
                    matrix, m.get("agent_cli"), m.get("model")):
                detail=reason(folder,m)+" | 已按指示停用"
            elif state == "incomplete":
                detail = reason(folder, m)
                if folder.name in children:
                    detail += " | 已重试 " + children[folder.name]
                else:
                    safe = m.get("cleanup") in ("verified_deleted","not_started")
                    detail += " | 待重试" if safe else " | 先核实资源清理"
                    pending.append(dict(run_id=folder.name, path=str(folder),
                                        reason=reason(folder,m), cleanup=m.get("cleanup"),
                                        exit_code=m.get("attempt_exit_code"),
                                        missing=[f for f in LAYOUT["files"] if not (folder/f).exists()],
                                        ready=safe))
            elif state == "running" and m.get("started_at"):
                age = (dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(m["started_at"])).total_seconds()
                if age > m.get("attempt_timeout_seconds",1800):
                    detail = "已超时限，请核对进程和云端清理状态"
            elif state == "completed":
                detail = "解题成功" if read(folder/"results.json").get("resolved") else "解题未通过"
                if m.get("cleanup") == "unconfirmed":
                    detail += " | 核实清理"
            rows.append(f"{state}\t{folder.relative_to(ROOT/state)}\t{detail}")
        atomic(ROOT/"attempts.tsv", "状态\t实验路径\t说明\n"+"".join(x+"\n" for x in rows))
        atomic(ROOT/"retry.jsonl", "".join(json.dumps(x,ensure_ascii=False)+"\n" for x in pending))
        return pending


def begin(mode, limit, *, agent_timeout_seconds=None, grading_timeout_seconds=None):
    direct = mode == "direct"
    now = dt.datetime.now(dt.timezone.utc)
    fields = dict(experiment="dockerhub-direct" if direct else "cloud-platform-pilot",
                  dataset="SWERPG-Bench-v1.3",
                  agent=DIRECT[Path.cwd().name] if direct else "opencode-1.18.15",
                  model="gpt-5.6-terra", resources="4vcpu-8gib-10gib",
                  platform="daytona" if direct else mode, instance_id="sympy__sympy-26822",
                  run_id=now.strftime("%Y%m%dT%H%M%S%fZ--")+uuid.uuid4().hex,
                  started_at=now.isoformat(), attempt_timeout_seconds=limit)
    if agent_timeout_seconds is not None:
        fields.update(agent_timeout_seconds=agent_timeout_seconds, grading_timeout_seconds=grading_timeout_seconds)
    if mode == "tokenhub":
        matrix = tokenhub_matrix()
        agent, model, platform = (os.environ[k] for k in ("TH_AGENT","TH_MODEL","TH_PLATFORM"))
        if model in matrix.get("skip_models",[]) or agent not in matrix["models"].get(model,[]) or platform not in ("daytona","docker","e2b"):
            raise ValueError("Unsupported combination")
        if os.getenv("TH_SERIES"):
            fields.update(series=os.environ["TH_SERIES"],position=int(os.environ["TH_POSITION"]))
            if "pool_platform" in matrix:
                fields["pool_platform"] = matrix["pool_platform"]
            campaign = read(ROOT / "series" / fields["series"] / "matrix.json")
            if campaign.get("parallel_platforms"):
                if campaign.get("selected_model") != model or campaign["instance_id"] != matrix["instance_id"]:
                    raise ValueError("Configuration differs from parallel campaign")
                fields["parallel_platforms"] = True
        fields.update(experiment=matrix["experiment"], provider=matrix["provider"], platform=platform,
                      agent=agent+"-"+matrix["versions"][agent], agent_cli=agent,
                      agent_version=matrix["versions"][agent], model=model, instance_id=matrix["instance_id"],
                      response_model=matrix["response_models"][model])
        if os.getenv("TH_HARBOR") == "1":
            fields.update(harbor=True, network_mode="no-network")
    if mode == "tokenhub" and matrix.get("dataset") == "SWERPG-Bench-v2.1":
        task_root = Path(__file__).parent/"swerpg/harbor_tasks/v2.1"/fields["instance_id"]
        spec = read(task_root/"tests/spec.json")
        if spec.get("instance_id") != fields["instance_id"]:
            raise ValueError("Missing v2.1 verifier manifest")
        fields.update(dataset=matrix["dataset"], expected_tests={k: spec[k] for k in GROUPS})
    else:
        fields["expected_tests"] = expected_tests(fields["instance_id"])
    if not direct and mode != "tokenhub":
        fields["workspace"] = str(Path.cwd())
    fields["runner"] = Path.cwd().name if direct else None
    folder = ROOT / LAYOUT["path"].format(**fields)
    parent = os.getenv("RETRY_OF")
    if parent:
        # Serialize claims on a retry source until the new run is visible.
        claim = (ROOT/".retry.lock").open("a")
        fcntl.flock(claim, fcntl.LOCK_EX)
        source = next((r for r in refresh() if r["run_id"] == parent and r["ready"]), None)
        if not source or Path(source["path"]).relative_to(ROOT/"incomplete").parent != folder.relative_to(ROOT/"running").parent:
            raise ValueError("Retry unavailable or configuration differs")
        if read(Path(source["path"])/"metadata.json").get("harbor") != fields.get("harbor"):
            raise ValueError("Cannot change Harbor isolation on retry")
        fields["retry_of"] = parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    owner = (folder/".owner.tmp").open("x")
    fcntl.flock(owner,fcntl.LOCK_EX)
    atomic(folder/"metadata.json", json.dumps(fields,indent=2))
    (folder/".owner.tmp").rename(folder/".owner")
    if direct:
        atomic(Path("current"), str(folder))
    if parent:
        claim.close()
    refresh()
    return folder, owner


def move_result(folder, runner):
    error = grading_error(folder)
    state = "incomplete" if error else "completed"
    if error and (folder/"results.json").exists():
        m = read(folder/"metadata.json")
        m["grading_error"] = error
        atomic(folder/"metadata.json",json.dumps(m,indent=2))
    dest = ROOT/state/folder.relative_to(ROOT/"running")
    dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.exists():
        raise FileExistsError(dest)
    folder.rename(dest)
    (dest/".owner").unlink(missing_ok=True)
    if runner in DIRECT:
        pointer = ROOT.parent/runner/"current"
        if pointer.exists() and pointer.read_text().strip()==str(folder):
            atomic(pointer,str(dest))
    print(state, dest, flush=True)
    return state


def finalize(folder, direct):
    # Concurrent workers must not move a directory during another index scan.
    with (ROOT/".index.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = move_result(folder, Path.cwd().name if direct else None)
    refresh()
    return state


if __name__ == "__main__":
    pending = refresh()
    print((ROOT/"attempts.tsv").read_text(),end="")
    print("待处理",len(pending))
    for item in pending:
        if not item["ready"]:
            continue
        folder=Path(item["path"])
        experiment,_,agent,_,platform,_,_=folder.relative_to(ROOT/"incomplete").parts
        if experiment=="tokenhub-compat":
            metadata = read(folder/"metadata.json")
            matrix = read(Path(__file__).parent / "swerpg/experiment_matrix.json")
            if not enabled(matrix, metadata.get("agent_cli"), metadata.get("model")):
                continue
            prefix = ""
            if metadata.get("series"):
                prefix = "TH_SERIES="+shlex.quote(metadata["series"])+" TH_POSITION="+str(int(metadata["position"]))+" "
            command = prefix + "bash " + shlex.quote(str(Path(__file__).resolve().parent/"swerpg/tokenhub/run.sh")) + " " + shlex.join([platform,read(folder/"metadata.json")["agent_cli"],read(folder/"metadata.json")["model"]])
            if metadata.get("harbor"):
                command += " --harbor"
        elif experiment=="dockerhub-direct":
            runner=next((k for k,v in DIRECT.items() if agent.split("--")[0]==v),None)
            if not runner:
                continue
            command="bash "+shlex.quote(str(ROOT.parent/runner/"run.sh"))
        elif experiment=="cloud-platform-pilot" and platform in ("docker","daytona","e2b"):
            base = shlex.quote(str(ROOT.parent))
            command = (f"bash -ec 'cd {base}; d=$(mktemp -d ./replay-XXXXXXXX); "
                       f'cp {platform}-single/*.py {platform}-single/*.sh "$d"/; bash "$d/run.sh"\'')
        else:
            continue
        print("核对预算和清理状态后手动重试", "RETRY_OF="+shlex.quote(folder.name),command)
