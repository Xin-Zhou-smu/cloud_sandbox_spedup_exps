#!/usr/bin/env bash
set -euo pipefail
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$(cd "$PROJECT/.." && pwd)"
cd "$(dirname "$0")/.."
mount=()
if [[ ${1:-} == --harbor ]]; then
    dir=$(mktemp -d)
    trap 'rm -f "$dir/guard"; rmdir "$dir"' EXIT
    "$REPO/.venv/bin/python" -c 'from pathlib import Path; from tokenhub.harbor_solver import build_guard; import sys; build_guard(Path(sys.argv[1]))' "$dir/guard"
    mount=(-v "$dir/guard:/tmp/solver-guard:ro")
    shift
    if [[ $# == 0 ]]; then set -- pi mini-swe-agent; fi
fi
if [[ $# == 0 ]]; then set -- pi mini-swe-agent; fi
for agent in "$@"; do
    [[ $agent == pi || $agent == mini-swe-agent ]] || exit 2
    version=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[2]))["versions"][sys.argv[1]])' "$agent" "$PROJECT/experiment_matrix.json")
    docker run --rm --pull=never --network none --read-only --cap-drop=ALL --security-opt=no-new-privileges \
      --user 65534:65534 --tmpfs /tmp:rw,exec,mode=1777,size=1300m --tmpfs /testbed:rw,uid=65534,gid=65534 \
      -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
      "${mount[@]}" \
      -v "$PROJECT/agent_dist/$agent/$version/linux-x64/package.tgz:/tmp/cli.tgz:ro" \
      -v "$PROJECT/tokenhub:/code/tokenhub:ro" -v "$PROJECT/agent_dist/staged:/code/agent_dist/staged:ro" \
      -v "$REPO/sandbox_resources.json:/resources.json:ro" \
      -v "$PROJECT/experiment_matrix.json:/matrix.json:ro" python:3.11-slim-bookworm \
      python -u /code/tokenhub/offline_clients.py "$agent"
done
