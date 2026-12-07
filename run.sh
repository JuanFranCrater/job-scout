#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

export PYTHONIOENCODING=utf-8
[ -f run.log ] && mv -f run.log run.prev.log

if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
else
  PY="python"
fi

"$PY" -u job_scout.py 2>&1 | tee run.log
"$PY" -u apply_fit.py 2>&1 | tee -a run.log

if command -v open >/dev/null 2>&1; then
  open "index.html"
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "index.html" >/dev/null 2>&1 &
fi
