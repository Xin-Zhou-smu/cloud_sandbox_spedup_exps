"""Local archive and retry index. No cloud calls."""
import datetime as dt
import fcntl
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import uuid

LAYOUT = json.loads(Path(__file__).with_name("result_layout.json").read_text())
ROOT = Path(LAYOUT["root"])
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


def grading_error(folder):
    if not all((folder/f).is_file() for f in LAYOUT["files"]):
        return "missing artifacts"
    tests = read(folder/"metadata.json").get("expected_tests")
    if (not isinstance(tests,dict) or not any(tests.get(k) for k in GROUPS)
            or any(not isinstance(tests.get(k),list) or
                   not all(isinstance(n,str) and n for n in tests[k]) for k in GROUPS)):
        return "missing test manifest"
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
            return "agent command timed out (1500s)"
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
        excluded=read(Path(__file__).with_name("experiment_matrix.json")).get("skip_models",[])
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
            if state == "incomplete" and current and m.get("provider")=="TokenHub" and m.get("series")!=current:
                detail = reason(folder, m) + " | 历史批次"
            elif state=="incomplete" and m.get("provider")=="TokenHub" and m.get("model") in excluded:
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


def begin(mode, limit):
    direct = mode == "direct"
    now = dt.datetime.now(dt.timezone.utc)
    fields = dict(experiment="dockerhub-direct" if direct else "cloud-platform-pilot",
                  dataset="SWERPG-Bench-v1.3",
                  agent=DIRECT[Path.cwd().name] if direct else "opencode-1.18.15",
                  model="gpt-5.6-terra", resources="4vcpu-8gib-10gib",
                  platform="daytona" if direct else mode, instance_id="sympy__sympy-26822",
                  run_id=now.strftime("%Y%m%dT%H%M%S%fZ--")+uuid.uuid4().hex,
                  started_at=now.isoformat(), attempt_timeout_seconds=limit)
    if mode == "tokenhub":
        matrix = read(Path(__file__).with_name("experiment_matrix.json"))
        agent, model, platform = (os.environ[k] for k in ("TH_AGENT","TH_MODEL","TH_PLATFORM"))
        if model in matrix.get("skip_models",[]) or agent not in matrix["models"][model] or platform not in ("daytona","docker","e2b"):
            raise ValueError("Unsupported combination")
        if os.getenv("TH_SERIES"):
            fields.update(series=os.environ["TH_SERIES"],position=int(os.environ["TH_POSITION"]))
        fields.update(experiment=matrix["experiment"], provider=matrix["provider"], platform=platform,
                      agent=agent+"-"+matrix["versions"][agent], agent_cli=agent,
                      agent_version=matrix["versions"][agent], model=model, instance_id=matrix["instance_id"],
                      response_model=matrix["response_models"][model])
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
            models = read(Path(__file__).with_name("experiment_matrix.json"))["models"]
            if metadata.get("agent_cli") not in models.get(metadata.get("model"), []):
                continue
            prefix = ""
            if metadata.get("series"):
                prefix = "TH_SERIES="+shlex.quote(metadata["series"])+" TH_POSITION="+str(int(metadata["position"]))+" "
            command = prefix + "bash " + shlex.quote(str(Path(__file__).resolve().parent/"tokenhub/run.sh")) + " " + shlex.join([platform,read(folder/"metadata.json")["agent_cli"],read(folder/"metadata.json")["model"]])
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
