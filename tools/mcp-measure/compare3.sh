#!/bin/bash
# usage: compare3.sh <run.sh|run2.sh> <its arguments...>
# Runs the script 3 times (connector lists vary between runs), prints each
# run and whether the three outputs agree; differences are shown as diffs.
here="$(cd "$(dirname "$0")" && pwd)"
script="$1"; shift
[ -x "$here/$script" ] || { echo "usage: compare3.sh run.sh|run2.sh ARGS..." >&2; exit 2; }
out="$here/wd/compare3"
mkdir -p "$out" || exit 1
for i in 1 2 3; do
  "$here/$script" "$@" > "$out/run$i.txt" 2>&1
  echo "== run $i"; cat "$out/run$i.txt"
done
if cmp -s "$out/run1.txt" "$out/run2.txt" && cmp -s "$out/run1.txt" "$out/run3.txt"; then
  echo "== the 3 runs agree"
else
  echo "== the runs differ:"
  diff "$out/run1.txt" "$out/run2.txt" | sed 's/^/  1-2 /'
  diff "$out/run1.txt" "$out/run3.txt" | sed 's/^/  1-3 /'
fi
