#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"
PYTHON="$PROJECT_DIR/.venv-platform/bin/python"
if [ ! -x "$PYTHON" ]; then
  echo "Run ./run.sh once to install the Python 3.11 dashboard environment."
  exit 1
fi
exec "$PYTHON" -m streamlit run dashboard/app.py --server.address 127.0.0.1 --server.port "${DASHBOARD_PORT:-8501}" --server.headless true --browser.gatherUsageStats false
