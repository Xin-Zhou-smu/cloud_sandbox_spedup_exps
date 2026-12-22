#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export TH_PLATFORM=$1 TH_AGENT=$2 TH_MODEL=$3 PY=${PY:-python3}
export TH_HOME=$here
case "$1" in daytona|docker|e2b) ;; *) exit 2;; esac
[[ "$2" =~ ^[a-z-]+$ && "$3" =~ ^[a-z0-9-]+$ ]] || exit 2
results=/root/SWERPG-Bench-self-check/results
mode=-x
unset TH_PARALLEL_PLATFORMS TH_HARBOR
if [[ $# == 4 && $4 == --harbor ]]; then
    [[ "$2/$3" == pi/deepseek-v4-1-flash-1214-standard && -n ${TH_SERIES:-} ]] || exit 2
    export TH_HARBOR=1
    export PY="$here/../.venv/bin/python"
elif [[ $# == 4 && $4 == --parallel-platforms ]]; then
    [[ -n ${TH_SERIES:-} && -z ${RETRY_OF:-} ]] || exit 2
    case "$2/$3" in
        opencode/kimi-k2-7-code-standard) ;;
        mini-swe-agent/deepseek-v4-1-flash-1214-standard|mini-swe-agent/kimi-k2-7-code-standard) ;;
        pi/deepseek-v4-1-flash-1214-standard|pi/kimi-k2-7-code-standard) ;;
        *) exit 2 ;;
    esac
    [[ $(cat "$results/tokenhub-current") == "$TH_SERIES" ]] || exit 2
    export TH_PARALLEL_PLATFORMS=1
    mode=-s
elif [[ $# != 3 ]]; then
    exit 2
fi
exec 6>"$results/.th-global.lock"
flock -n "$mode" 6 || exit 2
exec 7>"$results/.th-$2-$3.lock"
flock -n "$mode" 7 || exit 2
exec 8>"$results/.th-$1.lock"
flock -n 8 || exit 2
"$PY" "$here/job.py" preflight "${@:4}"
cd "$(mktemp -d /root/SWERPG-Bench-self-check/th-work-XXXXXXXX)"
exec "$PY" "$here/../run_attempt.py" tokenhub <<'SCRIPT'
"$PY" -u "$TH_HOME/job.py" setup 2>&1 | tee "$ATTEMPT_DIR/setup.log"
"$PY" -u "$TH_HOME/job.py" solve 2>&1 | tee "$ATTEMPT_DIR/solve.log"
"$PY" -u "$TH_HOME/job.py" grade 2>&1 | tee "$ATTEMPT_DIR/test-stage.log"
SCRIPT
