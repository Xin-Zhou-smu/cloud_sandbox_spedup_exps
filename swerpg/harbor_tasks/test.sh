#!/usr/bin/env bash
# Verifier only. The Java images do not all have a Python interpreter.
set -euo pipefail
mkdir -p /logs/verifier
runtime=$(mktemp -d)
tar xzf /tests/python.tar.gz -C "$runtime"
exec "$runtime/python/bin/python3" -I -B /tests/grade.py
