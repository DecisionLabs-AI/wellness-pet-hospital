"""Storage adapters for local demo files and Google Drive zones."""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path, PurePosixPath
from threading import Lock, get_ident, local

import google.auth
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload

from .config import settings


DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
FOLDER_MIME = "application/vnd.google-apps.folder"


def _iso(epoch_seconds: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).isoformat()


def _partition_date(name):
    if not name.startswith("load_date="):
        return None
    value = name.removeprefix("load_date=")
    try:
        return value if date.fromisoformat(value).isoformat() == value else None
    except ValueError:
        return None


class LocalZoneStorage:
    def __init__(self, root: Path):
        self.root = root

    def exists(self, relative_path: str) -> bool:
        return (self.root / relative_path).exists()

    def read_text(self, relative_path: str) -> str:
        return (self.root / relative_path).read_text(encoding="utf-8-sig")

    def write_text(self, relative_path: str, text: str, mime_type: str = "text/csv") -> str:
        target = self.root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return str(target)

    def uri(self, relative_path: str) -> str:
        return str(self.root / relative_path)

    def delete(self, relative_path: str) -> None:
        target = self.root / relative_path
        if target.exists():
            target.unlink()

    def test_access(self) -> dict:
        self.root.mkdir(parents=True, exist_ok=True)
        return {"backend": "local", "root": str(self.root), "readable": True, "writable": True}

    def list_partitions(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted(value for item in self.root.iterdir()
                      if item.is_dir() and (value := _partition_date(item.name)))

    def read_many(self, paths: list[str]) -> dict[str, str]:
        return {path: self.read_text(path) for path in paths}

    def read_partition_texts(self, load_date: str, names: list[str], *, max_workers: int = 3, retry=None) -> dict:
        """Current content of selected files in one partition: {name: {"text", "uri"}}; missing/unreadable -> text None."""
        result = {}
        for name in names:
            path = f"load_date={load_date}/{name}"
            try:
                text = retry(lambda: self.read_text(path)) if retry else self.read_text(path)
            except Exception:
                text = None
            result[name] = {"text": text, "uri": self.uri(path)}
        return result

    def partition_files(self, load_date: str) -> dict[str, dict]:
        """File metadata for one partition. Arrival = filesystem creation time when the OS records it."""
        folder = self.root / f"load_date={load_date}"
        if not folder.is_dir():
            return {}
        result = {}
        for item in folder.iterdir():
            if not item.is_file():
                continue
            stat = item.stat()
            born = getattr(stat, "st_birthtime", None)  # macOS/BSD; absent on most Linux filesystems
            result[item.name] = {
                "arrival_at": _iso(born) if born else None,
                "arrival_basis": "Local file creation time" if born else None,
                "modified_at": _iso(stat.st_mtime), "size": stat.st_size, "usable": stat.st_size > 0,
            }
        return result


class GoogleDriveZoneStorage:
    """Read and overwrite files below one configured Google Drive folder."""

    def __init__(self, root_folder_id: str, credentials):
        self.service = build("drive", "v3", credentials=credentials, cache_discovery=False)
        self.root_folder_id = root_folder_id
        self._lock = Lock()
        self._credentials = credentials
        self._partition_folders = None
        self._partition_files = {}
        self._owner_thread = get_ident()
        self._thread_clients = local()

    @property
    def service(self):
        """httplib2 clients are not thread-safe: other threads get their own client."""
        state = self.__dict__
        clients = state.get("_thread_clients")
        if clients is None or get_ident() == state.get("_owner_thread"):
            return state["_service"]
        if not hasattr(clients, "service"):
            clients.service = build("drive", "v3", credentials=self._credentials, cache_discovery=False)
        return clients.service

    @service.setter
    def service(self, value):
        self.__dict__["_service"] = value

    def _children(self, service, parent_id, folders_only=False, fields="id,name,mimeType,webViewLink"):
        query = f"'{parent_id}' in parents and trashed = false"
        if folders_only:
            query += f" and mimeType = '{FOLDER_MIME}'"
        token, items = None, []
        while True:
            response = service.files().list(
                q=query, fields=f"nextPageToken,files({fields})",
                pageSize=1000, pageToken=token, supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            ).execute()
            items.extend(response.get("files", []))
            token = response.get("nextPageToken")
            if not token:
                return items

    def list_partitions(self) -> list[str]:
        folders = {}
        for item in self._children(self.service, self.root_folder_id, folders_only=True):
            value = _partition_date(item["name"])
            if value:
                if value in folders:
                    raise ValueError(f"Duplicate Drive load-date folder: {value}")
                folders[value] = item["id"]
        self._partition_folders = folders
        return sorted(folders)

    def read_many(self, paths: list[str]) -> dict[str, str]:
        """Read one run's STG snapshot with four independent HTTP clients.

        Listing metadata is cached only on this adapter instance. No writes,
        source-value logging or credential serialization occur here.
        """
        if self._partition_folders is None:
            self.list_partitions()
        groups = {}
        for path in set(paths):
            parts = PurePosixPath(path).parts
            if len(parts) != 2 or not (day := _partition_date(parts[0])):
                raise ValueError("Batch reads require load_date=YYYY-MM-DD/file.csv")
            groups.setdefault(day, []).append((path, parts[1]))
        clients = local()

        def read_partition(group):
            day, files = group
            if not hasattr(clients, "service"):
                clients.service = build("drive", "v3", credentials=self._credentials, cache_discovery=False)
            service = clients.service
            parent_id = self._partition_folders.get(day)
            if not parent_id:
                raise FileNotFoundError(f"Missing STG partition: load_date={day}")
            with self._lock:
                index = self._partition_files.get(day)
            if index is None:
                index = {}
                for item in self._children(service, parent_id):
                    if item["name"] in index:
                        raise ValueError(f"Duplicate Drive file in load_date={day}: {item['name']}")
                    index[item["name"]] = item
                with self._lock:
                    self._partition_files[day] = index
            result = {}
            for path, name in files:
                item = index.get(name)
                if not item or item["mimeType"].startswith("application/vnd.google-apps"):
                    raise FileNotFoundError(f"Missing/non-CSV STG source: {path}")
                output = io.BytesIO()
                download = MediaIoBaseDownload(output, service.files().get_media(fileId=item["id"], supportsAllDrives=True))
                done = False
                while not done:
                    _, done = download.next_chunk()
                result[path] = output.getvalue().decode("utf-8-sig")
            return result

        result = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            for partition in pool.map(read_partition, sorted(groups.items())):
                result.update(partition)
        return result

    def read_partition_texts(self, load_date: str, names: list[str], *, max_workers: int = 3, retry=None) -> dict:
        """Download the CURRENT content of selected files in one partition: {name: {"text", "uri"}}.

        One fresh listing per call (never cached), then one download per file by id, up to `max_workers`
        at a time. A missing, duplicated or non-CSV (Google-native) file, or a failed download, gives
        text None, exactly where read_text would have raised. Callers still verify every byte by checksum.
        """
        def lookup(service):
            folder = f"load_date={load_date}"
            found = service.files().list(
                q=f"'{self.root_folder_id}' in parents and name = '{folder}' and trashed = false and mimeType = '{FOLDER_MIME}'",
                fields="files(id,name)", pageSize=2, supportsAllDrives=True, includeItemsFromAllDrives=True,
            ).execute().get("files", [])
            if len(found) != 1:  # missing, or ambiguous duplicate folders: nothing is readable
                return {}
            index, duplicates = {}, set()
            for item in self._children(service, found[0]["id"]):
                if item["mimeType"] == FOLDER_MIME:
                    continue
                if item["name"] in index:
                    duplicates.add(item["name"])
                index[item["name"]] = item
            return {name: item for name, item in index.items() if name not in duplicates}

        index = (retry(lambda: lookup(self.service)) if retry else lookup(self.service))
        result = {name: {"text": None, "uri": f"gdrive://{self.root_folder_id}/load_date={load_date}/{name}"} for name in names}
        clients = local()

        def download(name):
            item = index[name]
            if not hasattr(clients, "service"):
                clients.service = build("drive", "v3", credentials=self._credentials, cache_discovery=False)

            def fetch():
                # Whole file in one request (the chunked downloader needs a second request to detect the end).
                content = clients.service.files().get_media(fileId=item["id"], supportsAllDrives=True).execute()
                return content.decode("utf-8-sig")
            try:
                text = retry(fetch) if retry else fetch()
            except Exception:
                text = None
            return name, {"text": text, "uri": f"gdrive://{item['id']}"}

        present = [name for name in names if name in index and not index[name]["mimeType"].startswith("application/vnd.google-apps")]
        for name in names:
            if name in index:
                result[name]["uri"] = f"gdrive://{index[name]['id']}"
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="drive-read") as pool:
            for name, entry in pool.map(download, present):
                result[name] = entry
        return result

    def partition_files(self, load_date: str) -> dict[str, dict]:
        """Drive metadata for one partition. Arrival = Drive createdTime (when the file object first appeared)."""
        folder = self._find_child(self.root_folder_id, f"load_date={load_date}", folder=True)
        if not folder:
            return {}
        result = {}
        for item in self._children(self.service, folder["id"], fields="id,name,mimeType,createdTime,modifiedTime,size"):
            name = item["name"]
            entry = {"arrival_at": item.get("createdTime"), "arrival_basis": "Google Drive createdTime" if item.get("createdTime") else None,
                     "modified_at": item.get("modifiedTime"), "size": int(item["size"]) if item.get("size") else None,
                     "usable": not item["mimeType"].startswith("application/vnd.google-apps") and bool(item.get("size"))}
            if name in result:  # duplicate names are ambiguous: the file is not reliably available
                entry = {**entry, "usable": False, "ambiguous": True}
            result[name] = entry
        return result

    def exists(self, relative_path: str) -> bool:
        return self._resolve_file(relative_path, create_folders=False) is not None

    def read_text(self, relative_path: str) -> str:
        return self.read_bytes(relative_path).decode("utf-8-sig")

    def read_bytes(self, relative_path: str) -> bytes:
        item = self._resolve_file(relative_path, create_folders=False)
        if not item:
            raise FileNotFoundError(f"Missing Google Drive file: {relative_path}")
        request = self.service.files().get_media(fileId=item["id"], supportsAllDrives=True)
        output = io.BytesIO()
        downloader = MediaIoBaseDownload(output, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return output.getvalue()

    def write_text(self, relative_path: str, text: str, mime_type: str = "text/csv") -> str:
        return self.write_bytes(relative_path, text.encode("utf-8"), mime_type)

    def write_bytes(self, relative_path: str, content: bytes, mime_type="application/octet-stream") -> str:
        path = PurePosixPath(relative_path)
        # Serialize only folder resolution/creation (prevents duplicate folders);
        # uploads of different files then run concurrently.
        with self._lock:
            parent_id = self._ensure_folder_path(path.parent)
        existing = self._find_child(parent_id, path.name, folder=False)
        media = MediaIoBaseUpload(io.BytesIO(content), mimetype=mime_type, resumable=False)
        if existing:
            item = (
                self.service.files()
                .update(
                    fileId=existing["id"],
                    media_body=media,
                    fields="id,name,webViewLink",
                    supportsAllDrives=True,
                )
                .execute()
            )
        else:
            item = (
                self.service.files()
                .create(
                    body={"name": path.name, "parents": [parent_id], "mimeType": mime_type},
                    media_body=media,
                    fields="id,name,webViewLink",
                    supportsAllDrives=True,
                )
                .execute()
            )
        return item.get("webViewLink") or f"gdrive://{item['id']}"

    def uri(self, relative_path: str) -> str:
        item = self._resolve_file(relative_path, create_folders=False)
        return (
            f"gdrive://{item['id']}" if item else f"gdrive://{self.root_folder_id}/{relative_path}"
        )

    def delete(self, relative_path: str) -> None:
        item = self._resolve_file(relative_path, create_folders=False)
        if item:
            self.service.files().delete(fileId=item["id"], supportsAllDrives=True).execute()

    def test_access(self) -> dict:
        metadata = (
            self.service.files()
            .get(
                fileId=self.root_folder_id,
                fields="id,name,mimeType,capabilities(canAddChildren,canEdit)",
                supportsAllDrives=True,
            )
            .execute()
        )
        capabilities = metadata.get("capabilities", {})
        return {
            "backend": "google_drive",
            "folder_id": metadata["id"],
            "folder_name": metadata["name"],
            "readable": True,
            "writable": bool(capabilities.get("canAddChildren") or capabilities.get("canEdit")),
        }

    def _resolve_file(self, relative_path: str, create_folders: bool) -> dict | None:
        path = PurePosixPath(relative_path)
        parent = self.root_folder_id
        for folder in path.parts[:-1]:
            item = self._find_child(parent, folder, folder=True)
            if not item:
                if not create_folders:
                    return None
                item = self._create_folder(parent, folder)
            parent = item["id"]
        return self._find_child(parent, path.name, folder=False)

    def _ensure_folder_path(self, path: PurePosixPath) -> str:
        parent = self.root_folder_id
        if str(path) == ".":
            return parent
        for name in path.parts:
            item = self._find_child(parent, name, folder=True) or self._create_folder(parent, name)
            parent = item["id"]
        return parent

    def _find_child(self, parent_id: str, name: str, folder: bool) -> dict | None:
        safe_name = name.replace("'", "\\'")
        mime_filter = (
            f" and mimeType = '{FOLDER_MIME}'" if folder else f" and mimeType != '{FOLDER_MIME}'"
        )
        response = (
            self.service.files()
            .list(
                q=f"'{parent_id}' in parents and name = '{safe_name}' and trashed = false{mime_filter}",
                fields="files(id,name,mimeType,webViewLink)",
                pageSize=2,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        matches = response.get("files", [])
        if len(matches) > 1:
            raise ValueError(f"Ambiguous Drive name: {name}; resolve duplicate files/folders before writing")
        return matches[0] if matches else None

    def _create_folder(self, parent_id: str, name: str) -> dict:
        return (
            self.service.files()
            .create(
                body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]},
                fields="id,name,mimeType",
                supportsAllDrives=True,
            )
            .execute()
        )


def storage_backend(zone: str):
    """Choose Drive when fully configured; otherwise keep the zero-config local demo."""
    if zone == "mart":
        destination = settings.dwh_destination.lower()
        if destination not in {"sqlite", "drive", "local", "supabase"}:
            raise ValueError("WPH_DWH_DESTINATION must be sqlite, drive, local or supabase")
        if destination != "drive":
            return LocalZoneStorage(Path(settings.data_dir) / "dwh")
        return _drive_dwh_storage()
    folder_id = {
        "raw": settings.google_drive_raw_folder_id,
        "stg": settings.google_drive_stg_folder_id,
    }[zone]
    if folder_id and settings.google_auth_mode.lower() == "adc":
        credentials, _ = google.auth.default(scopes=[DRIVE_SCOPE])
        return GoogleDriveZoneStorage(folder_id, credentials)
    if settings.google_service_account_file and folder_id:
        key_path = Path(settings.google_service_account_file).expanduser().resolve()
        if not key_path.exists():
            raise FileNotFoundError(f"Google service-account file not found: {key_path}")
        credentials = service_account.Credentials.from_service_account_file(
            str(key_path), scopes=[DRIVE_SCOPE]
        )
        return GoogleDriveZoneStorage(folder_id, credentials)
    return LocalZoneStorage(Path(settings.data_dir) / zone)


def _drive_dwh_storage():
    """Use an explicit DWH root, or the verified dwh sibling of the STG root.

    No local fallback: a Drive configuration/access error must fail visibly.
    The sibling must already exist, so status checks do not create folders.
    """
    folder_id = settings.google_drive_dwh_folder_id
    if settings.google_auth_mode.lower() == "adc":
        credentials, _ = google.auth.default(scopes=[DRIVE_SCOPE])
    elif settings.google_service_account_file:
        credentials = service_account.Credentials.from_service_account_file(
            str(Path(settings.google_service_account_file).expanduser().resolve()),
            scopes=[DRIVE_SCOPE],
        )
    else:
        raise ValueError("Drive DWH requires Google credentials; use WPH_DWH_DESTINATION=local only for an offline demo")
    if folder_id:
        return GoogleDriveZoneStorage(folder_id, credentials)
    if not settings.google_drive_stg_folder_id:
        raise ValueError("Set WPH_GOOGLE_DRIVE_DWH_FOLDER_ID or configure the Drive STG root")
    store = GoogleDriveZoneStorage(settings.google_drive_stg_folder_id, credentials)
    metadata = store.service.files().get(
        fileId=store.root_folder_id, fields="parents", supportsAllDrives=True
    ).execute()
    parents = metadata.get("parents", [])
    if len(parents) != 1:
        raise ValueError("Cannot identify the STG parent; set WPH_GOOGLE_DRIVE_DWH_FOLDER_ID")
    response = store.service.files().list(
        q=f"'{parents[0]}' in parents and name = 'dwh' and mimeType = '{FOLDER_MIME}' and trashed = false",
        fields="files(id,name)", pageSize=2, supportsAllDrives=True, includeItemsFromAllDrives=True,
    ).execute()
    matches = response.get("files", [])
    if len(matches) != 1:
        raise ValueError("Expected one dwh folder beside STG; create it or set WPH_GOOGLE_DRIVE_DWH_FOLDER_ID")
    return GoogleDriveZoneStorage(matches[0]["id"], credentials)


def storage_status() -> dict:
    return {zone: storage_backend(zone).test_access() for zone in ("raw", "stg", "mart")}
