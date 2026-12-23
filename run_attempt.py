"""Enforce phase limits inside the single monotonic attempt deadline."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import shutil
from experiment_results import ROOT, begin, finalize, collect_pilot, read, tokenhub_matrix

CONFIG = Path(__file__).with_name("sandbox_resources.json")


def time_limits(config):
    limits = {}
    for phase, maximum in (("attempt", 2400), ("agent", 1800), ("grading", 600)):
        key = phase + "_timeout_seconds"
        seconds = config[key]
        if type(seconds) is not int or not 0 < seconds <= maximum:
            raise ValueError("Invalid " + key)
        limits[key] = seconds
    return limits


def sandbox_lifetime(phase, *, minutes=False, reserve=0):
    """Bound a new instance or connection by the original attempt deadline."""
    remaining = int(float(os.environ["ATTEMPT_DEADLINE"]) - time.monotonic()) - reserve
    if phase == "test":
        meta = read(Path(os.environ["ATTEMPT_DIR"])/"metadata.json")
        remaining = min(remaining, meta["grading_timeout_seconds"])
    value = remaining // 60 if minutes else remaining
    if value < 1:
        raise SystemExit(124)
    return value


@contextmanager
def stage_timeout(phase):
    """Interrupt blocking SDK calls too. The supervisor's total timer keeps running."""
    meta = Path(os.environ["ATTEMPT_DIR"])/"metadata.json"
    seconds = read(meta)[phase + "_timeout_seconds"]

    def expire(signum, frame):
        raise SystemExit(124)

    previous = signal.signal(signal.SIGALRM, expire)
    started = time.monotonic()
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield seconds
    except SystemExit as exc:
        if exc.code == 124:
            update(meta, timed_out_phase=phase, failure=f"{phase} timed out ({seconds}s)",
                   phase_elapsed_seconds=round(time.monotonic() - started, 3))
        raise
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def update(path, **fields):
    data = json.loads(path.read_text()) if path.exists() else {}
    data.update(fields)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def cleanup_single(platform):
    # Only IDs from the fresh working directory, never from a previous attempt.
    sys.path.insert(0, str(Path.cwd()))
    import common as api
    for phase in ("test", "agent"):
        path = Path(phase + ".id")
        if not path.exists():
            continue
        sid = path.read_text().strip()
        if platform == "docker":
            box = api.existing(phase)
            if api.s.get(box.u, timeout=10).status_code != 404:
                api.close(box)
            if api.s.get(box.u, timeout=10).status_code != 404:
                raise RuntimeError(f"Check Docker sandbox {sid}")
        elif platform == "daytona":
            from daytona import DaytonaNotFoundError
            try:
                api.close(api.existing(phase))
                api.existing(phase)
            except DaytonaNotFoundError:
                continue
            raise RuntimeError(f"Check Daytona sandbox {sid}")
        else:
            api.Sandbox.kill(sid, api_key=api.key)
            from e2b import SandboxNotFoundException
            try:
                api.Sandbox.get_info(sid, api_key=api.key)
            except SandboxNotFoundException:
                continue
            raise RuntimeError(f"Check E2B sandbox {sid}")


def main(mode, script):
    limits = time_limits(json.loads(CONFIG.read_text()))
    limit = limits["attempt_timeout_seconds"]
    if (mode == "tokenhub" and os.getenv("TH_HARBOR") == "1"
            and tokenhub_matrix().get("dataset") == "SWERPG-Bench-v2.1"):
        limit = min(limit, 600 if tokenhub_matrix().get("capacity_tasks") else 1800)
    direct = mode == "direct"
    pilot = not direct and mode != "tokenhub"
    if pilot and Path("metadata.json").exists():
        raise FileExistsError("Use a fresh run directory")
    folder, owner = begin(mode, limit, agent_timeout_seconds=limits["agent_timeout_seconds"],
                          grading_timeout_seconds=limits["grading_timeout_seconds"])
    meta = folder/"metadata.json"
    os.environ["ATTEMPT_DIR"] = str(folder)
    # The platform-specific workers also import stage_timeout from this directory.
    os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, (str(CONFIG.parent/"swerpg"), str(CONFIG.parent), os.getenv("PYTHONPATH"))))
    if pilot:
        shutil.copyfile(meta, "metadata.json")
    started = time.monotonic()
    deadline = started + limit
    os.environ["ATTEMPT_DEADLINE"] = str(deadline)
    inherited = (owner.fileno(),)
    if mode == "tokenhub":
        for key in ("TH_CAPACITY_FD", "TH_POOL_FD"):
            if os.getenv(key):
                inherited += (int(os.environ[key]),)
    proc = subprocess.Popen(["bash", "-euo", "pipefail", "-c", script],
                            start_new_session=True, pass_fds=inherited)
    timed_out = False
    budget_stop = (ROOT/"series"/os.environ["TH_SERIES"]/"BUDGET_STOP"
                   if mode == "tokenhub" and (os.getenv("TH_POOL_FD") or os.getenv("TH_CAPACITY_FD")) else None)
    try:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.default_int_handler)
        while True:
            if budget_stop and budget_stop.exists():
                raise KeyboardInterrupt
            remaining = max(0, deadline-time.monotonic())
            try:
                code = proc.wait(timeout=min(1, remaining) if budget_stop else remaining)
                break
            except subprocess.TimeoutExpired:
                if not budget_stop or time.monotonic() >= deadline:
                    raise
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        timed_out = isinstance(exc, subprocess.TimeoutExpired)
        code = 124 if timed_out else 130
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        if budget_stop and budget_stop.exists():
            update(meta, failure="Platform budget stop", budget_aborted=True)
        print("Experiment timed out" if timed_out else "Interrupted", file=sys.stderr)

    elapsed = time.monotonic() - started
    try:
        if timed_out:
            update(meta, timed_out_phase="attempt")
        update(meta, attempt_timeout_seconds=limit, timed_out=code == 124,
               attempt_exit_code=code, attempt_elapsed_seconds=round(elapsed, 3))
        if mode == "tokenhub":
            subprocess.run([sys.executable, str(Path(__file__).parent/"swerpg/tokenhub/job.py"), "finish"], check=True,pass_fds=(owner.fileno(),))
        elif direct:
            if not read(meta).get("snapshot"):
                update(meta, cleanup="not_started")
            elif read(meta).get("cleanup") != "verified_deleted":
                subprocess.run([sys.executable, "finish.py"], check=True)
        elif Path("agent.id").exists() or Path("test.id").exists():
            cleanup_single(mode)
            update(meta, cleanup="verified_deleted")
        else:
            update(meta, cleanup="unconfirmed" if Path("solve.log").exists() else "not_started")
    except Exception:
        print(f"Cleanup unconfirmed. Check IDs for {folder.name}", file=sys.stderr)
        update(meta, cleanup="unconfirmed")
        raise
    finally:
        if pilot:
            collect_pilot(folder, read(meta))
            shutil.copyfile(meta, "metadata.json")
        state = finalize(folder, direct)
        owner.close()
    return code or int(state != "completed")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.stdin.read()))
