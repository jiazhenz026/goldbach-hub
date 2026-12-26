#!/usr/bin/env bash
# Every test class at the same time. Fails if any of them fails.
cd "$(dirname "$0")/../tests" || exit 1
out="$(mktemp -d)"
ls test_*.py > /dev/null || exit 1
for c in $(grep -Ho "^class [A-Za-z]*(.*\(Base\|TestCase\))" test_*.py | sed 's/\.py:class /./;s/(.*//' | grep -v "test_hub\.Base"); do
  (o=$(python -W ignore -m unittest "$c" 2>&1) || touch "$out/failed"
   echo "== $c: $(echo "$o" | tail -1)"; echo "$o" | grep -A25 "^FAIL\|^ERROR") &
done; wait
[ ! -e "$out/failed" ]; rc=$?; rm -rf "$out"; exit $rc
