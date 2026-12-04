#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
CLIENT_FILE="${1:-$PROJECT_DIR/.secrets/oauth_client.json}"

cd "$PROJECT_DIR"

if [ ! -f "$CLIENT_FILE" ]; then
  echo "OAuth Desktop Client JSON not found: $CLIENT_FILE"
  echo "Download it from Google Cloud Console and save it as .secrets/oauth_client.json"
  exit 1
fi

gcloud auth application-default login \
  --client-id-file="$CLIENT_FILE" \
  --scopes="https://www.googleapis.com/auth/drive,https://www.googleapis.com/auth/cloud-platform"

if grep -q '^WPH_GOOGLE_AUTH_MODE=' .env; then
  sed -i '' 's/^WPH_GOOGLE_AUTH_MODE=.*/WPH_GOOGLE_AUTH_MODE=adc/' .env
else
  printf '\nWPH_GOOGLE_AUTH_MODE=adc\n' >> .env
fi

"$PROJECT_DIR/.venv/bin/python" - <<'PY'
import google.auth
from googleapiclient.discovery import build
from app.config import settings

credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/drive"])
service = build("drive", "v3", credentials=credentials, cache_discovery=False)
for zone, folder_id in (
    ("RAW", settings.google_drive_raw_folder_id),
    ("STG", settings.google_drive_stg_folder_id),
):
    folder = service.files().get(
        fileId=folder_id,
        fields="id,name,capabilities(canAddChildren,canEdit)",
        supportsAllDrives=True,
    ).execute()
    writable = folder.get("capabilities", {}).get("canAddChildren", False)
    print(f"{zone}: {folder['name']} — read OK, write {'OK' if writable else 'DENIED'}")
PY

echo "Google Drive connection is ready. Restart ./run.sh"
