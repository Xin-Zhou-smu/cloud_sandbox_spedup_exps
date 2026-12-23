"""Reproduce pinned native packages or compare installed files to their archives."""
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LOCK = json.loads((ROOT / "manifest.json").read_text())


def check_archive(path, entry):
    sha, integrity = hashlib.sha256(), hashlib.sha512()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            sha.update(block)
            integrity.update(block)
    sri = "sha512-" + base64.b64encode(integrity.digest()).decode()
    if sha.hexdigest() != entry["sha256"] or sri != entry["integrity"]:
        raise ValueError(f"Archive checksum mismatch: {path}")


def package(name, entry, install):
    dest = ROOT / name / entry["version"] / LOCK["platform"]
    archive = dest / "package.tgz"
    if install and not archive.exists():
        dest.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest) as temp:
            part = Path(temp) / archive.name
            subprocess.run(["curl", "--proto", "=https", "-fsSL", "--retry", "3",
                            entry["url"], "-o", str(part)], check=True)
            check_archive(part, entry)
            part.replace(archive)
    check_archive(archive, entry)
    prefix = entry["archive_member"]
    found = set()
    with tarfile.open(archive, "r|gz") as tar:
        for item in tar:
            if item.name == prefix:
                rel = Path(entry["executable"])
            elif prefix.endswith("/") and item.name.startswith(prefix):
                rel = Path(item.name[len(prefix):])
            else:
                continue
            if not item.isfile() or rel.is_absolute() or ".." in rel.parts:
                raise ValueError(item.name)
            path = dest / rel
            if not path.resolve().is_relative_to(dest.resolve()) or path.is_symlink():
                raise ValueError(path)
            found.add(rel)
            with tar.extractfile(item) as src:
                if install:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
                        tmp = Path(temp) / "file"
                        with tmp.open("wb") as out:
                            shutil.copyfileobj(src, out)
                        tmp.chmod(0o755 if item.mode & 0o111 or rel.parts[0] == "bin" else 0o644)
                        tmp.replace(path)
                else:
                    with path.open("rb") as installed:
                        while True:
                            chunk = src.read(1024 * 1024)
                            if installed.read(1024 * 1024) != chunk:
                                raise ValueError(f"File mismatch: {path}")
                            if not chunk:
                                break
    exe = dest / entry["executable"]
    if Path(entry["executable"]) not in found or not exe.stat().st_mode & 0o111:
        raise ValueError(f"Missing executable: {exe}")
    digest = hashlib.sha256()
    with exe.open("rb") as src:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != entry["executable_sha256"]:
        raise ValueError(f"Executable checksum mismatch: {exe}")
    print(name, entry["version"], len(found), "files OK", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] not in (["install"], ["verify"]):
        raise SystemExit("Expected install or verify")
    for agent, spec in LOCK["agents"].items():
        package(agent, spec, sys.argv[1] == "install")
