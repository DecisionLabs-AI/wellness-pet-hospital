#!/usr/bin/env bash
set -e

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"

open "http://127.0.0.1:${APP_PORT:-8000}" >/dev/null 2>&1 &
exec "$PROJECT_DIR/run.sh"

