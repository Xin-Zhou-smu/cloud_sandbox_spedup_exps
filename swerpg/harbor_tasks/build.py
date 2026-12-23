"""Build or statically check the local SWERPG v2.1 Harbor dataset."""
import argparse
import ast
from collections import Counter
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from tempfile import TemporaryDirectory

from harbor.models.task.task import Task
from harbor.models.task.verifier_mode import resolve_verifier_environment_definition

HERE = Path(__file__).resolve().parent
OUT = HERE / "v2.1"
SOURCE = Path("/root/SWERPG-Bench/refined_swerpg_2612/v2.1")
MERGED = "data/swe_rpg_merged_java_python_audited.jsonl"
EVALUATOR = "evaluation/evaluate_docker.py"
PINS = {
    MERGED: "6c0c2ca9e0e437bf8e0c148d7a800803df7f2c312af4bf22d8fd4d546754bf7d",
    EVALUATOR: "0e7e1875a19ba2574a1212637568afd55514fe466c1041567fa3c6a7d47b86f6",
}
LANGUAGES = {"java": 83, "python": 78}
PUBLIC = ("repo", "instance_id", "base_commit", "problem_statement", "attachments")
GROUPS = ("FAIL_TO_PASS", "PASS_TO_PASS")
COMMANDS = {"rebuild.sh": "rebuild_cmds", "run-tests.sh": "test_cmds", "print.sh": "print_cmds"}
SPEC = ("instance_id", "base_commit", "working_dir", *GROUPS, *COMMANDS.values())
REPO = HERE.parent.parent
RESOURCES = json.loads((REPO / "sandbox_resources.json").read_bytes())
PYTHON = json.loads((HERE.parent / "agent_dist/staged/manifest.json").read_bytes())["python"]
RUNTIME = "tests/python.tar.gz"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inputs(source):
    # Only the explicitly named release files below may become task inputs.
    sums = {}
    for line in (source / "SHA256SUMS").read_text().splitlines():
        digest, _, name = line.partition("  ./")
        if name in PINS or name in {f"public/{pl}_tasks.jsonl" for pl in LANGUAGES} or \
                name.startswith(("public/assets/", "groundtruths/patch/")):
            sums[name] = digest

    def read(name):
        path = source / name
        require(path.resolve() == path and name in sums, f"Unexpected source path {name}")
        data = path.read_bytes()
        require(sha(data) == sums[name] == PINS.get(name, sums[name]), f"Checksum mismatch {name}")
        return data

    rows = [json.loads(line) for line in read(MERGED).splitlines()]
    require(Counter(r["pl"] for r in rows) == LANGUAGES, "Language counts changed")
    public = {}
    for pl in LANGUAGES:
        for line in read(f"public/{pl}_tasks.jsonl").splitlines():
            row = json.loads(line)
            key = (pl, row["instance_id"])
            require(key not in public, f"Duplicate public task {key}")
            public[key] = row
    seen = set()
    for r in rows:
        name = r["instance_id"]
        require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name) and name.casefold() not in seen,
                f"Invalid or duplicate task {name}")
        seen.add(name.casefold())
        other = public.pop((r["pl"], name))
        require(all(other[k] == r[k] for k in PUBLIC), f"{name}: public input mismatch")
        require(read(f"groundtruths/patch/{r['pl']}/{name}.patch") == r["patch"].encode(),
                f"{name}: reference patch mismatch")
    require(not public, "Unmatched public tasks")
    evaluator = read(EVALUATOR).decode()
    funcs = [ast.get_source_segment(evaluator, f) for f in ast.parse(evaluator).body
             if isinstance(f, ast.FunctionDef) and f.name in ("run_parser", "status_to_report")]
    require(len(funcs) == 2, "Official evaluation functions missing")
    official = "import time\nfrom typing import Any\n\n" + "\n\n".join(funcs) + "\n"
    return rows, read, official.encode()


def config(r):
    size = RESOURCES["per_sandbox"]
    wd = r["working_dir"]
    check = shlex.join(["bash", "-ec", (HERE / "prepare.sh").read_text(),
                        "prepare", wd, r["base_commit"]])
    collect = (f'cd {wd} && git add -A && '
               'git diff --cached --binary --no-ext-diff "$(cat /tmp/swerpg-base-tree)" '
               '> /tmp/swerpg.patch && mkdir -p /logs/artifacts && '
               'mv /tmp/swerpg.patch /logs/artifacts/agent.patch')
    return f'''schema_version = "1.4"

[metadata]
dataset = "SWERPG-v2.1"
instance_id = {json.dumps(r["instance_id"])}
repo = {json.dumps(r["repo"])}
pl = "{r["pl"]}"
base_commit = "{r["base_commit"]}"
prompt_sha256 = "{sha(r["problem_statement"].encode())}"
attachments = {json.dumps(r["attachments"])}
attempt_timeout_seconds = {min(1800, RESOURCES["attempt_timeout_seconds"])}

[agent]
timeout_sec = {RESOURCES["agent_timeout_seconds"]}

[environment]
docker_image = "{r["docker_image"]}"
workdir = "{wd}"
network_mode = "no-network"
cpus = {size["vcpus"]}
memory_mb = {size["memory_mib"]}
storage_mb = {size["disk_budget_gib"] * 1024}

[environment.healthcheck]
command = {json.dumps(check)}
timeout_sec = 120
retries = 1

[verifier]
environment_mode = "separate"
timeout_sec = {RESOURCES["grading_timeout_seconds"]}

[[verifier.collect]]
command = {json.dumps(collect)}
'''.encode()


def files(r, read, official):
    name = r["instance_id"]
    require(re.fullmatch(r"xinzhou1997/swe_rpg_unified(?:_v2)?@sha256:[0-9a-f]{64}", r["docker_image"])
            and re.fullmatch("[0-9a-f]{40}", r["base_commit"])
            and r["working_dir"] in {"/testbed", "/testbed2", "/Java", "/OpenRefine"},
            f"{name}: invalid image or baseline")
    require(r["problem_statement"].strip(), f"{name}: empty instruction")
    for key in GROUPS:
        ids = r[key]
        require(ids and len(ids) == len(set(ids)) and all(x.strip() for x in ids), f"{name}: {key}")
    require(set(r[GROUPS[0]]).isdisjoint(r[GROUPS[1]]), f"{name}: overlapping IDs")
    require(r["print_cmds"] and r["test_cmds"] and "exit 95" in r["test_cmds"][0],
            f"{name}: missing test or cleanup command")
    spec = {k: r[k] for k in SPEC}
    solve = (f'#!/usr/bin/env bash\nset -eu\ncd {r["working_dir"]}\n'
             'git apply --whitespace=nowarn /solution/gold.patch\n')
    output = {
        "instruction.md": r["problem_statement"].encode(),
        "task.toml": config(r),
        "solution/gold.patch": r["patch"].encode(),
        "solution/solve.sh": solve.encode(),
        "tests/test.patch": r["test_patch"].encode(),
        "tests/spec.json": json.dumps(spec, ensure_ascii=False, indent=2).encode() + b"\n",
        "tests/log_parser.py": r["log_parser"].encode(),
        "tests/official.py": official,
        "tests/grade.py": (HERE / "grade.py").read_bytes(),
        "tests/test.sh": (HERE / "test.sh").read_bytes(),
    }
    for script, key in COMMANDS.items():
        commands = " ; ".join(r[key])
        output["tests/" + script] = ("#!/usr/bin/env bash\nset +e\n" +
                                    (commands if commands.strip() else ":") + "\n").encode()
    for rel in r["attachments"]:
        require(rel.startswith("assets/") and ".." not in Path(rel).parts and
                rel in r["problem_statement"], f"{name}: invalid attachment {rel}")
        output["environment/" + rel] = read("public/" + rel)
    return output


def validate(root, r, expected, runtimes):
    name = r["instance_id"]
    paths = list(root.rglob("*"))
    require(not root.is_symlink() and (root / "environment").is_dir() and
            all(not p.is_symlink() for p in paths) and
            {str(p.relative_to(root)) for p in paths if not p.is_dir()} == set(expected) | {RUNTIME},
            f"{name}: unexpected files or links")
    runtime = root / RUNTIME
    inode = (runtime.stat().st_dev, runtime.stat().st_ino)
    if inode not in runtimes:
        require(sha(runtime.read_bytes()) == PYTHON["sha256"], f"{name}: invalid verifier Python")
        runtimes.add(inode)
    changed = []
    for path, data in expected.items():
        target = root / path
        require(target.read_bytes() == data, f"{name}: {path} differs from source")
        if path.endswith(".py"):
            tree = ast.parse(data, filename=str(target))
            if path == "tests/log_parser.py":
                require(any(isinstance(f, ast.FunctionDef) and f.name == "parser"
                            and len(f.args.args) - len(f.args.defaults) == 1 for f in tree.body),
                        f"{name}: parser(log) missing")
        if path.endswith(".sh"):
            require(os.access(target, os.X_OK), f"{name}: {path} not executable")
            subprocess.run(["bash", "-n", target], check=True)
        if path.endswith(".patch"):
            # A repository subdirectory would filter out diff paths outside that subdirectory.
            changes = subprocess.check_output(["git", "apply", "--numstat", "-z", "--whitespace=nowarn", "-"], input=data,
                                              cwd=REPO)
            require(changes.strip(), f"{name}: empty {path}")
            changed.append({entry.split(b"\t", 2)[-1] for entry in changes.split(b"\0") if entry})
    require(changed[0].isdisjoint(changed[1]), f"{name}: implementation and test patches overlap")

    require(Task.is_valid_dir(root), f"{name}: invalid Harbor structure")
    task = Task(root)
    cfg = task.config
    env = cfg.environment
    verifier = resolve_verifier_environment_definition(cfg, task.paths)
    require(task.name == name and task.instruction == r["problem_statement"].replace(
            "\r\n", "\n").replace("\r", "\n") and cfg.metadata["base_commit"] == r["base_commit"]
            and env.docker_image == r["docker_image"] and env.workdir == r["working_dir"]
            and env.network_mode == "no-network" and verifier and not verifier.bundled_tests
            and verifier.config.docker_image == env.docker_image and len(cfg.verifier.collect) == 1,
            f"{name}: Harbor parsed different instructions or environment")
    for command in (env.healthcheck.command, cfg.verifier.collect[0].command):
        subprocess.run(["bash", "-n", "-c", command], check=True)
    spec = json.loads((root / "tests/spec.json").read_bytes())
    require(spec == {key: r[key] for key in SPEC}, f"{name}: test manifest differs")


def process(source, out, build):
    require(version("harbor") == "0.31.0", "Use tokenhub/requirements-harbor.txt")
    rows, read, official = inputs(source.resolve())
    if build:
        runtime = HERE.parent / "agent_dist/.work/staged-cache" / PYTHON["filename"]
        require(sha(runtime.read_bytes()) == PYTHON["sha256"], "Missing or invalid staged Python")
    subprocess.run(["bash", "-n", HERE / "prepare.sh"], check=True)
    shared = None
    runtimes = set()
    manifest = []
    for r in rows:
        root = out / r["instance_id"]
        expected = files(r, read, official)
        if build:
            (root / "environment").mkdir(parents=True)
            for path, data in expected.items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                if path.endswith(".sh"):
                    target.chmod(0o755)
            if shared is None:
                shared = root / RUNTIME
                shared.write_bytes(runtime.read_bytes())
                shared.chmod(0o444)
            else:
                os.link(shared, root / RUNTIME)
        validate(root, r, expected, runtimes)
        installs = [cmd for cmd in ("pip install", "npm install", "poetry install", "--refresh-dependencies")
                    if any(cmd in line for line in r["rebuild_cmds"])]
        manifest.append({k: r[k] for k in ("instance_id", "pl", "repo", "base_commit",
                                           "docker_image", "working_dir", "attachments")} |
                        {"dependency_commands": installs} |
                        {k: len(r[k]) for k in GROUPS} |
                        {"sha256": {p: sha(b) for p, b in expected.items()} | {RUNTIME: PYTHON["sha256"]}})
    summary = dict(tasks=len(rows), languages=dict(Counter(r["pl"] for r in rows)),
                   repos=len({r["repo"] for r in rows}),
                   attachments=sum(len(r["attachments"]) for r in rows),
                   tasks_with_dependency_commands=sum(bool(t["dependency_commands"]) for t in manifest),
                   **{k: sum(len(r[k]) for r in rows) for k in GROUPS})
    index = json.dumps(dict(static_checks=summary, sources=PINS, tasks=manifest), indent=2) + "\n"
    if build:
        (out / "manifest.json").write_text(index)
    require(not out.is_symlink() and {p.name for p in out.iterdir()} ==
            {r["instance_id"] for r in rows} | {"manifest.json"}
            and not (out / "manifest.json").is_symlink()
            and (out / "manifest.json").read_text() == index, "Dataset manifest mismatch")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--check", action="store_true", help="Check existing files without changing them")
    args = parser.parse_args()
    if args.check:
        summary = process(args.source, OUT, False)
    else:
        if OUT.exists():
            parser.error(f"{OUT} exists, use --check or move the existing dataset first")
        with TemporaryDirectory(prefix=".build-", dir=HERE) as tmp:
            target = Path(tmp) / OUT.name
            summary = process(args.source, target, True)
            target.rename(OUT)
    print("Static checks passed:", json.dumps(summary))


if __name__ == "__main__":
    main()
