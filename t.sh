#!/usr/bin/env bash
# every test class at the same time
cd "$(dirname "$0")"
for c in $(grep -Ho "^class [A-Za-z]*(.*\(Base\|TestCase\))" test_hub.py test_build.py | sed 's/\.py:class /./;s/(.*//' | grep -v "test_hub\.Base"); do
  (o=$(python -W ignore -m unittest $c 2>&1); echo "== $c: $(echo "$o" | tail -1)"; echo "$o" | grep -A25 "^FAIL\|^ERROR") &
done; wait
