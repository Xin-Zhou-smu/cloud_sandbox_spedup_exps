#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/packages.py verify
docker run --rm --pull=never --network none --read-only --cap-drop=ALL \
  --security-opt=no-new-privileges --user 65534:65534 --tmpfs /home/verify:rw,uid=65534,gid=65534,mode=0700 --tmpfs /tmp:rw,mode=1777 \
  -v "$PWD:/dist:ro" -w /home/verify -e HOME=/home/verify -e CODEX_HOME=/home/verify/codex \
  "${VERIFY_IMAGE:-python:3.11-slim-bookworm}" python -c '
import json, os, pathlib, re, subprocess
pathlib.Path(os.environ["CODEX_HOME"]).mkdir(mode=0o700, exist_ok=True)
root = pathlib.Path("/dist")
m = json.loads((root / "manifest.json").read_text())
for name, e in m["agents"].items():
    cli = root / name / e["version"] / m["platform"] / e["executable"]
    out = subprocess.check_output([cli, "--version"], text=True, timeout=40,
                                  env={**os.environ, **e["auto_update_env"]}).strip()
    print(name, out, flush=True)
    if not re.search(r"(?<![\w.])v?" + re.escape(e["version"]) + r"(?![\w.+-])", out):
        raise SystemExit("Unexpected version: " + name)
'
