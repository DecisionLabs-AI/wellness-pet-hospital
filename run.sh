#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_DIR="$PROJECT_DIR/.venv-platform"
PYTHON_BIN="${PYTHON_BIN:-python3.11}"
APP_HOST="${APP_HOST:-127.0.0.1}"
APP_PORT="${APP_PORT:-8000}"

cd "$PROJECT_DIR"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "Python 3.11 is required for the frozen DS model. Install python3.11 or set PYTHON_BIN to its path."
  exit 1
fi

if [ ! -x "$VENV_DIR/bin/python" ]; then
  echo "Creating Python virtual environment..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

if ! "$VENV_DIR/bin/python" -c "import fastapi, uvicorn, streamlit, pandas, sklearn, psycopg, pglast; assert sklearn.__version__ == '1.6.1'" >/dev/null 2>&1; then
  echo "Installing project dependencies..."
  "$VENV_DIR/bin/pip" install -r requirements-postgres.txt
fi

if [ ! -f "$PROJECT_DIR/.env" ]; then
  cp "$PROJECT_DIR/.env.example" "$PROJECT_DIR/.env"
  echo "Created .env from .env.example"
fi

echo
echo "Wellness Pet Data Pipeline is starting..."
echo "UI:  http://$APP_HOST:$APP_PORT"
echo "API: http://$APP_HOST:$APP_PORT/docs"
echo "Sign in: http://$APP_HOST:$APP_PORT/login"
echo "Press Ctrl+C to stop."
echo

UVICORN_ARGS=(app.main:app --host "$APP_HOST" --port "$APP_PORT")
if [ "$APP_HOST" = "127.0.0.1" ] || [ "$APP_HOST" = "::1" ]; then
  export WPH_LOCAL_ROLE_AUTOFILL=1
  UVICORN_ARGS+=(--no-proxy-headers)
else
  export WPH_LOCAL_ROLE_AUTOFILL=0
fi
if [ "${WPH_RELOAD:-0}" = "1" ]; then
  UVICORN_ARGS+=(--reload)
fi

exec "$VENV_DIR/bin/python" -m uvicorn "${UVICORN_ARGS[@]}"

