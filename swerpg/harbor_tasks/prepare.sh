#!/usr/bin/env bash
# Solver only, inside the fresh task container. Keep offline dependencies.
set -euo pipefail
cd "$1"
df -Pk .
git config --global --add safe.directory "$1"
test "$(git rev-parse HEAD)" = "$2"
test -d .git
find . -type f \( -path '*/target/surefire-reports/*' -o -path '*/target/failsafe-reports/*' \
    -o -path '*/build/test-results/*' -o -path '*/.pytest_cache/*' \) -delete
for old in reports/pytest-results.json reports/junit.xml reports/junit-results.xml \
           pytest-results.json pytest-output.log test-output.log pytest-report.json; do
    if [[ -f $old ]]; then unlink "$old"; fi
done
# Preserve tracked files even when ignored, and include any initial image edits
# and public attachments in the baseline. Don't expose upstream refs/history.
git add -A
git ls-files -z > /tmp/swerpg-files
find .git -depth -delete
git init -q
git update-index --add -z --stdin < /tmp/swerpg-files
git -c user.name=baseline -c user.email=local@example.org commit -qm baseline
git rev-parse HEAD^{tree} > /tmp/swerpg-base-tree
