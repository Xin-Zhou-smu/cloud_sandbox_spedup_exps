"""Fetch pinned inputs and assemble the two offline Linux CLI packages."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.parse import unquote

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LOCK = json.loads((HERE / "manifest.json").read_text())
CACHE = ROOT / ".work/staged-cache"


def check(path, expected):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch: {path}")


def fetch(url, digest, offline):
    path = CACHE / unquote(url.rsplit("/", 1)[1])
    if not path.exists() and not offline:
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
            part = Path(tmp) / path.name
            subprocess.run(["curl", "--proto", "=https", "-fsSL", "--retry", "2",
                            "--max-time", "180", url, "-o", part], check=True)
            check(part, digest)
            part.rename(path)
    check(path, digest)
    return path


def build_mini(dest, offline):
    runtime = LOCK["python"]
    archive = fetch(runtime["url"], runtime["sha256"], offline)
    wheels = []
    for line in (HERE / "wheels.lock").read_text().splitlines():
        url, digest = line.split(" --hash=sha256:")
        wheels.append("/inputs/" + fetch(url, digest, offline).name)
    subprocess.run(["tar", "--no-same-owner", "-xzf", archive, "-C", dest], check=True)
    subprocess.run([
        "docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--tmpfs", "/tmp:rw,mode=1777",
        "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{CACHE}:/inputs:ro",
        "-v", f"{dest}:/tool:rw", "python:3.11-slim-bookworm",
        "/tool/python/bin/python3", "-I", "-B", "-m", "pip", "--isolated", "install",
        "--no-index", "--no-cache-dir", "--no-compile", "--no-deps", "--no-warn-script-location",
        "--disable-pip-version-check", "--root-user-action=ignore", "--quiet", *wheels,
    ], check=True)
    (dest / "bin").mkdir()
    shutil.copyfile(HERE / "mini", dest / "bin/mini").chmod(0o755)
    subprocess.run(["tar", "--sort=name", "--mtime=@0", "--owner=0", "--group=0",
                    "--numeric-owner", "-czf", "package.tgz", "bin", "python"], cwd=dest, check=True)


def prepare(offline):
    CACHE.mkdir(parents=True, exist_ok=True)
    for name, spec in LOCK["agents"].items():
        original = fetch(spec["url"], spec["sha256"], offline)
        target = ROOT / name / spec["version"] / LOCK["platform"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            with tempfile.TemporaryDirectory(dir=target.parent) as work:
                dest = Path(work) / LOCK["platform"]
                dest.mkdir()
                if name == "pi":
                    shutil.copyfile(original, dest / "package.tgz")
                    subprocess.run(["tar", "--no-same-owner", "-xzf", original, "-C", dest], check=True)
                else:
                    build_mini(dest, offline)
                check(dest / "package.tgz", spec["package_sha256"])
                check(dest / spec["executable"], spec["executable_sha256"])
                dest.rename(target)
        for key, path in (("package_sha256", "package.tgz"), ("executable_sha256", spec["executable"])):
            check(target / path, spec[key])
        print(name, spec["version"], target, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    prepare(parser.parse_args().offline)
