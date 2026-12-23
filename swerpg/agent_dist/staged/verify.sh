#!/usr/bin/env bash
set -euo pipefail
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$(dirname "$0")/.."
docker run --rm --pull=never --network none --read-only --cap-drop=ALL \
  --security-opt=no-new-privileges --user 65534:65534 \
  --tmpfs /tmp:rw,mode=1777 --tmpfs /home/verify:rw,uid=65534,gid=65534,mode=0700 \
  -v "$PWD/staged:/config:ro" -v "$PWD/pi:/dist/pi:ro" -v "$PWD/mini-swe-agent:/dist/mini-swe-agent:ro" \
  -v "$PROJECT/../experiment_matrix.json:/matrix.json:ro" -w /home/verify -e HOME=/home/verify \
  -e PI_OFFLINE=1 -e PI_TELEMETRY=0 -e PI_CODING_AGENT_DIR=/home/verify/.pi/agent \
  -e LOCAL_PROXY_TOKEN=local-only -e MSWEA_CONFIGURED=1 -e LITELLM_LOCAL_MODEL_COST_MAP=True \
  -e NO_COLOR=1 python:3.11-slim-bookworm python -I -B /config/verify.py
