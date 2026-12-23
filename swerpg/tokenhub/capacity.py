"""One-shot 10+10 Harbor creation probe. No changes to the active solve series."""
from collections import Counter
from contextlib import ExitStack
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiment_results import ROOT, atomic, capacity_matrix, read, refresh
from run_attempt import update
from tokenhub.pool import history_usd, platform_lock

HERE = Path(__file__).resolve().parent
REPO = HERE.parent


def await_launch(results, out, archive, digest):
    log = results/"series"/os.environ["TH_SERIES"]
    fd = int(os.environ["TH_CAPACITY_FD"])
    platform = os.environ["TH_PLATFORM"]
    if not os.path.samestat(os.fstat(fd), (results/f".th-{platform}.lock").stat()):
        raise ValueError("Missing capacity supervisor")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("Codex archive checksum")
    (log/(os.environ["TH_POSITION"]+".ready")).touch()
    while not (log/"GO").exists():
        if (log/"STOP").exists():
            raise RuntimeError("No creation authorized")
        time.sleep(.05)
    if time.time() - (log/"GO").stat().st_mtime > 5 or (log/"STOP").exists():
        raise RuntimeError("Expired creation window")
    update(out/"metadata.json",capacity_status="ready",gt_executed=False)


def create_probe(api, platform, out, ttl):
    meta = out/"metadata.json"
    start = time.time()
    status = None
    try:
        if platform == "docker":
            r = api.s.post(api.url,json=api.config["docker"],timeout=60,allow_redirects=False)
            status = r.status_code
            r.raise_for_status()
            sid = r.json()["id"]
            atomic(out/"agent.id",sid)
            api.wait(r)
            host = api.Box(sid)
        else:
            box = api.Sandbox.create(**api.config["e2b"], timeout=ttl, api_key=api.key, retries=0,
                                     metadata={"capacity_run":out.name},request_timeout=60)
            sid = box.sandbox_id
            atomic(out/"agent.id", sid)
            host = api.Box(box)
        # common.existing() reconnects from the private worker directory.
        # The archived copy above is also required if setup ends prematurely.
        atomic(Path("agent.id"),sid)
        update(meta,create_requested=start,create_ready=time.time(),creation_http=status,
               capacity_status="sandbox_ready")
        print("Sandbox ready",platform,round(time.time()-start,3),flush=True)
        return host
    except Exception as exc:
        response = getattr(exc,"response",None)
        status = response.status_code if response is not None else getattr(exc,"status_code",status)
        rejected = bool(status and 400 <= status < 500 and not (out/"agent.id").exists())
        msg = response.text if response is not None else str(exc)
        msg = re.sub(r'(?i)(?:bearer |[\w-]{36,})\S*', '[redacted]', msg[:550])
        update(meta,create_requested=start,create_failed=time.time(),creation_http=status,
               creation_rejected=rejected,capacity_status="creation_error",failure=type(exc).__name__+" "+msg)
        raise RuntimeError(f"Sandbox creation failed ({status}) {msg}") from None


def reserve(cfg, platform):
    if cfg["max_concurrency"][platform] != 10:
        raise RuntimeError("This trial requires ten slots per platform")
    if dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")!="2026-12":
        raise RuntimeError("Reconcile billing period")
    total = history_usd(ROOT, platform)
    # Each isolated probe has just one 600s sandbox and no grader. $0.25
    # covers over four times the higher of the two compute rates for 600s.
    bound = total + 10*.25 + 5
    if bound >= cfg["hard_stop_usd"][platform]:
        raise RuntimeError("Budget insufficient")
    return bound


def select():
    prior = {read(f).get("instance_id") for f in ROOT.glob("*/*/*/*/*/*/*/*/metadata.json")}
    tasks = read(REPO/"harbor_tasks/v2.1/manifest.json")["tasks"]
    # Interleave repositories on the two platforms; avoid optional attachments.
    candidates = sorted((row for row in tasks if row["pl"]=="python" and not row["attachments"]
                         and row["instance_id"] not in prior),key=lambda r:(
                         r["repo"] not in ("sympy/sympy","pdm-project/pdm","aws-cloudformation/cfn-lint",
                                           "joke2k/faker","falconry/falcon","pvlib/pvlib-python"),
                         r["repo"],r["instance_id"]))
    tasks = [r["instance_id"] for r in candidates[:20]]
    return tasks[::2]+tasks[1::2]


def main():
    with ExitStack() as stack:
        locks={p:stack.enter_context(platform_lock(ROOT,p)) for p in ("e2b","docker")}
        run(locks)


def run(locks):
    import requests
    from dotenv import dotenv_values
    from harbor_tasks.cloud import load_task
    os.umask(0o077)
    cfg=read(REPO.parent/"sandbox_resources.json")
    refresh()
    matrix=capacity_matrix(read(REPO/"experiment_matrix.json"),select())
    platforms=("e2b","docker")
    bounds={p:reserve(cfg,p) for p in platforms}
    for n,task in enumerate(matrix["capacity_tasks"]):
        load_task(task,cfg,ROOT.parent,platforms[n//10])
    if sys.argv[1:]==["--check"]:
        print("Validated",len(set(matrix["capacity_tasks"])),"unique tasks, bounds USD",bounds)
        return
    if sys.argv[1:]!=["--start"]:
        raise SystemExit("Use --check or --start")
    creds=dotenv_values(Path.home()/".config/cloud-sandbox/credentials.env")
    sys.path.insert(0,str(ROOT.parent/"docker-single"))
    import common
    from tokenhub.docker_auth import enable
    enable(common.s, common.keys)
    def live():
        r=requests.get("https://api.e2b.app/v2/sandboxes",headers={"X-API-Key":creds["E2B_API_KEY"]},timeout=8)
        r.raise_for_status()
        d=common.s.get(common.url,timeout=8)
        d.raise_for_status()
        return dict(e2b=len(r.json()), docker=d.json()["total_count"],
                    docker_states=dict(Counter(box.get("status",box.get("state","unknown"))
                                               for box in d.json()["sandboxes"])))
    if any(live()[p] for p in platforms):
        raise RuntimeError("Other sandboxes active")
    series="capacity-"+dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    log=ROOT/"series"/series
    log.mkdir(mode=0o700)
    atomic(log/"matrix.json",json.dumps(matrix,indent=2))
    atomic(log/"budget.json",json.dumps(bounds))
    print("series",series,"USD bounds",bounds,flush=True)
    procs=[]
    begin=time.monotonic()
    try:
        for n in range(1,21):
            p=platforms[(n-1)//10]
            env=dict(os.environ,TH_SERIES=series,TH_POSITION=str(n),TH_CAPACITY_FD=str(locks[p]))
            env.pop("RETRY_OF",None)
            env.pop("TH_POOL_FD",None)
            with (log/f"{n:02}.log").open("x") as f:
                procs.append(subprocess.Popen(["bash",str(HERE/"run.sh"),p,matrix["selected_agent"],
                          matrix["selected_model"],"--capacity-probe"],env=env,cwd=REPO,
                          pass_fds=(locks[p],),stdout=f,stderr=subprocess.STDOUT,start_new_session=True))
            time.sleep(.15)
        while len(list(log.glob("*.ready")))<20:
            if any(p.poll() is not None for p in procs) or time.monotonic()-begin>120:
                raise RuntimeError("Some workers not ready; no creation")
            time.sleep(.2)
        state=live()
        if any(state[p] for p in platforms):
            raise RuntimeError("Another sandbox appeared")
        (log/"GO").touch()
        print("20 workers released",flush=True)
        peaks={p:0 for p in platforms}
        while any(p.poll() is None for p in procs):
            try:
                state=live()
                for p in platforms:
                    peaks[p]=max(peaks[p],state[p])
                with (log/"live.jsonl").open("a") as f:
                    print(json.dumps(dict(time=time.time(),**state)),file=f)
                print("live",state,"peaks",peaks,flush=True)
            except Exception as exc:
                print("List check",type(exc).__name__,flush=True)
            # No further admissions. Even all 20 running to TTL are reserved.
            if any(bounds[p]>=read(REPO.parent/"sandbox_resources.json")["hard_stop_usd"][p] for p in platforms):
                (log/"BUDGET_STOP").touch()
            if (log/"STOP").exists():
                break
            time.sleep(2 if time.monotonic()-begin<65 else 6)
    finally:
        if any(p.poll() is None for p in procs):
            (log/"STOP").touch()
            if (log/"GO").exists():
                for p in procs:
                    if p.poll() is None:p.terminate()
        for p in procs:p.wait()
        refresh()
        state=live()
        print("final",state,flush=True)
        entries=[read(f) for f in ROOT.glob("*/sandbox-capacity/*/*/*/*/*/*/metadata.json") if read(f).get("series")==series]
        atomic(log/"summary.json",json.dumps(dict(final=state,attempts=[{k:m.get(k) for k in
               ("position","instance_id","platform","run_id","capacity_status","failure","creation_http",
                "create_requested","create_ready","network_agent_verified","cleanup","total_seconds","sandbox_cost_usd")}
                for m in entries]),ensure_ascii=False,indent=2))
        if len(entries)!=20 or any(state[p] for p in platforms) or any(m.get("cleanup") not in
                ("verified_deleted","not_started") for m in entries):
            raise RuntimeError("Check capacity test cleanup")


if __name__=="__main__":
    main()
