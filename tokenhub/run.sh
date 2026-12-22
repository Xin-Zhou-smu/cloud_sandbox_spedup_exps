#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export TH_PLATFORM=$1 TH_AGENT=$2 TH_MODEL=$3 PY=${PY:-python3}
export TH_HOME=$here
case "$1" in daytona|docker|e2b) ;; *) exit 2;; esac
[[ "$2" =~ ^[a-z-]+$ && "$3" =~ ^[a-z0-9-]+$ ]] || exit 2
exec 6>"/root/SWERPG-Bench-self-check/results/.th-global.lock"
flock -n 6 || exit 2
exec 7>"/root/SWERPG-Bench-self-check/results/.th-$2-$3.lock"
flock -n 7 || exit 2
exec 8>"/root/SWERPG-Bench-self-check/results/.th-$1.lock"
flock -n 8 || exit 2
"$PY" "$here/job.py" preflight
cd "$(mktemp -d /root/SWERPG-Bench-self-check/th-work-XXXXXXXX)"
exec "$PY" "$here/../run_attempt.py" tokenhub <<'SCRIPT'
"$PY" -u "$TH_HOME/job.py" setup 2>&1 | tee "$ATTEMPT_DIR/setup.log"
"$PY" -u "$TH_HOME/job.py" solve 2>&1 | tee "$ATTEMPT_DIR/solve.log"
"$PY" -u "$TH_HOME/job.py" grade 2>&1 | tee "$ATTEMPT_DIR/test-stage.log"
SCRIPT
