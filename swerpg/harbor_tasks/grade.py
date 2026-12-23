"""Harbor verifier entry point. Run only inside a fresh grading container."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

INPUT = Path("/tests")
OUTPUT = Path("/logs/verifier")
GROUPS = ("FAIL_TO_PASS", "PASS_TO_PASS")


def write(name, data):
    (OUTPUT / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def main():
    sys.path.insert(0, str(INPUT))
    from official import run_parser, status_to_report

    spec = json.loads((INPUT / "spec.json").read_bytes())
    work = spec["working_dir"]
    git = ["git", "-c", f"safe.directory={work}"]
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], cwd=work, text=True).strip()
    if commit != spec["base_commit"]:
        raise RuntimeError("Wrong verifier image baseline")

    codes = {}

    def stage(name, argv, log):
        with (OUTPUT / log).open("ab") as stream:
            rc = subprocess.run(argv, cwd=work, stdout=stream, stderr=subprocess.STDOUT).returncode
        codes[name] = rc
        write("stage_exit_codes.json", codes)
        return rc

    for name, patch in (("test_patch", INPUT / "test.patch"),
                        ("agent_patch", Path("/logs/artifacts/agent.patch"))):
        if not patch.is_file() or not patch.stat().st_size:
            raise RuntimeError(f"Missing or empty {name}")
        if stage(name, [*git, "apply", "--whitespace=nowarn", patch], "apply.log"):
            raise RuntimeError(f"Could not apply {name}")

    stage("rebuild", ["bash", INPUT / "rebuild.sh"], "rebuild.log")
    rc = stage("test", ["bash", INPUT / "run-tests.sh"], "test.log")
    if rc == 95:
        raise RuntimeError("Official pre-test report cleanup failed")
    stage("print", ["bash", INPUT / "print.sh"], "tests.log")
    log_path = OUTPUT / "tests.log"
    log = log_path.read_text(encoding="utf-8", errors="replace")
    status, parser = run_parser((INPUT / "log_parser.py").read_text(), log)
    write("status.json", status)
    report = status_to_report(spec, status)
    with log_path.open("rb") as stream:
        report.update(parser=parser, exit_code=rc, stage_exit_codes=codes,
                      log_sha256=hashlib.file_digest(stream, "sha256").hexdigest())
    write("report.json", report)
    # A failing command can also reflect failures outside the required IDs.
    complete = (parser["ok"] and not codes["rebuild"] and not codes["print"]
                and (rc == 0 or (rc == 1 and "fail" in status.values())))
    result = report.copy()
    for group in GROUPS:
        entries = report[group]
        unexecuted = len(entries["missing"]) + len(entries["skipped"])
        complete = complete and not unexecuted
        result[group + "_counts"] = {
            "pass": len(entries["success"]), "fail": len(entries["failure"]),
            "unexecuted": unexecuted,
        }
    result.update(complete=complete, resolved=complete and report["resolved"])
    write("results.json", result)
    if not complete:
        raise RuntimeError("Incomplete grading, see stage_exit_codes.json and report.json")
    (OUTPUT / "reward.txt").write_text("1\n" if report["resolved"] else "0\n")


if __name__ == "__main__":
    main()
