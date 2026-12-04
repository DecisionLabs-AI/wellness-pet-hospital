#!/usr/bin/env bash
# Run isolated regression checks; never connect to Drive or Supabase.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_DIR"

if [ ! -x .venv/bin/python ]; then
  echo "Run ./run.sh once to create the Python environment."
  exit 1
fi
if ! command -v node >/dev/null 2>&1; then
  echo "Node.js is needed for the UI regression checks."
  exit 1
fi

export PYTHONDONTWRITEBYTECODE=1
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
node --check app/static/app.js
node --test tests/*.test.cjs
