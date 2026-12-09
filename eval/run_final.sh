#!/bin/sh
# Score the locked question file with the full system and both baselines.
# Usage: eval/run_final.sh <locked_csv> eval/fundqa_test.sha256
set -eu
if [ "$#" -ne 2 ]; then
  echo "usage: eval/run_final.sh <locked_csv> <sha256>" >&2
  exit 1
fi
csv=$1
checksum=$2
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
python="$root/backend/.venv/bin/python"
"$python" "$root/eval/run_dev.py" --system full --questions "$csv" --final --checksum "$checksum"
"$python" "$root/eval/run_dev.py" --system llm_only --questions "$csv" --final --checksum "$checksum"
"$python" "$root/eval/run_dev.py" --system naive_rag --questions "$csv" --final --checksum "$checksum"
"$python" "$root/eval/compare_runs.py" \
  "$root/reports/final_full.csv" \
  "$root/reports/final_llm_only.csv" \
  "$root/reports/final_naive_rag.csv" \
  --out "$root/reports/compare_final.md"
