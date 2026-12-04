"""Benchmark RAW → STG on real Google Drive: max_workers=1 vs 3, identical inputs, actual writes.

Safety:
- Creates a NEW, uniquely named folder in My Drive and works only inside it.
  Each run writes into its own brand-new, empty STG folder, so no existing file
  (production, demo or a previous run) is ever overwritten.
- Refuses to run if any folder it would use is a configured RAW/STG/DWH root.
- Uses a temporary audit database; data/operations.db is never touched.
- Uses a far-future isolated load date (default 2099-12-31).

Usage (from the project root):
    .venv-platform/bin/python scripts/benchmark_raw_to_stg_drive.py [--rows 5000] [--reps 2]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

import google.auth  # noqa: E402
from google.oauth2 import service_account  # noqa: E402

from app import db  # noqa: E402
from app.config import settings  # noqa: E402
from app.pipeline import runner  # noqa: E402
from app.pipeline.registry import RAW_ENTITIES  # noqa: E402
from app.pipeline.schema import entity_schema  # noqa: E402
from app.storage import DRIVE_SCOPE, FOLDER_MIME, GoogleDriveZoneStorage  # noqa: E402

RUN_METADATA = {"_batch_id", "_ingested_at"}  # legitimately differ per run


def credentials():
    if settings.google_auth_mode.lower() == "adc":
        return google.auth.default(scopes=[DRIVE_SCOPE])[0]
    if settings.google_service_account_file:
        return service_account.Credentials.from_service_account_file(
            str(Path(settings.google_service_account_file).expanduser().resolve()), scopes=[DRIVE_SCOPE])
    raise SystemExit("No Google credentials configured (WPH_GOOGLE_AUTH_MODE=adc or a service account).")


def sample_row(entity: str, index: int) -> dict:
    """Deterministic schema-valid row; primary key = index so keys are unique."""
    schema = entity_schema(entity)
    row = {}
    for name, rules in schema["columns"].items():
        kind = rules["type"]
        if rules.get("allowed_values"):
            value = str(rules["allowed_values"][0])
        elif kind == "integer":
            value = "1"
        elif kind == "decimal":
            value = "10.00"
        elif kind == "boolean":
            value = "true"
        elif kind == "date":
            value = "2026-11-08"
        elif kind == "timestamp":
            value = "2026-11-08T09:00:00+07:00"
        elif name == "country_code":
            value = "TH"
        else:
            value = "sample"
        row[name] = value
    for key in schema.get("primary_key", []):
        row[key] = str(index)
    return row


def input_csv(entity: str, rows: int) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(entity_schema(entity)["columns"]))
    writer.writeheader()
    writer.writerows(sample_row(entity, i) for i in range(1, rows + 1))
    return output.getvalue()


def canonical_digest(text: str) -> str:
    """Hash STG content without per-run metadata columns (_batch_id, _ingested_at)."""
    reader = csv.DictReader(io.StringIO(text, newline=""))
    keep = [name for name in reader.fieldnames or [] if name not in RUN_METADATA]
    digest = hashlib.sha256("|".join(keep).encode())
    for record in reader:
        digest.update(("\n" + "|".join(record[name] for name in keep)).encode())
    return digest.hexdigest()


def create_folder(service, name: str, parent: str | None = None) -> str:
    body = {"name": name, "mimeType": FOLDER_MIME, **({"parents": [parent]} if parent else {})}
    return service.files().create(body=body, fields="id", supportsAllDrives=True).execute()["id"]


def phase_stats(run_id: str, phase: str) -> dict:
    values = [r["duration_ms"] for r in db.rows(
        "select e.duration_ms from task_event e join task_run t on t.task_run_id=e.task_run_id "
        "where t.run_id=? and e.phase=? and e.status='SUCCESS'", (run_id, phase))]
    return {"files": len(values), "sum_ms": sum(values), "mean_ms": round(statistics.mean(values), 1) if values else 0,
            "max_ms": max(values, default=0)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rows", type=int, default=5000, help="rows per RAW file (18 files)")
    parser.add_argument("--reps", type=int, default=2, help="repetitions per worker count")
    parser.add_argument("--load-date", default="2099-12-31", help="isolated test load date")
    parser.add_argument("--out", default=str(PROJECT / "data" / "benchmarks"))
    args = parser.parse_args()

    creds = credentials()
    protected = {v for v in (settings.google_drive_raw_folder_id, settings.google_drive_stg_folder_id,
                             settings.google_drive_dwh_folder_id) if v}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bench_name = f"wph-raw-to-stg-benchmark-{stamp}"
    from googleapiclient.discovery import build
    service = build("drive", "v3", credentials=creds, cache_discovery=False)
    existing = service.files().list(q=f"name = '{bench_name}' and trashed = false", fields="files(id)").execute()
    if existing.get("files"):
        raise SystemExit(f"Refusing: folder {bench_name} already exists")
    bench_root = create_folder(service, bench_name)  # top level of My Drive, outside every pipeline root
    raw_id = create_folder(service, "raw", bench_root)

    def guard(folder_id):
        if folder_id in protected:
            raise SystemExit("Refusing: benchmark folder collides with a configured pipeline root")
        return folder_id

    guard(bench_root)
    guard(raw_id)
    print(f"Isolated Drive folder: {bench_name} (id {bench_root}); load_date={args.load_date}")

    # Upload identical inputs once (setup, not timed).
    raw = GoogleDriveZoneStorage(raw_id, creds)
    inputs = {e: input_csv(e, args.rows) for e in RAW_ENTITIES}
    upload_started = time.perf_counter()
    for entity, text in inputs.items():
        raw.write_text(f"load_date={args.load_date}/{entity}.csv", text)
    print(f"Uploaded 18 inputs ({sum(len(t) for t in inputs.values()):,} bytes) in "
          f"{time.perf_counter() - upload_started:.1f}s")
    input_digests = {e: hashlib.sha256(t.encode()).hexdigest() for e, t in inputs.items()}

    results = []
    order = [w for _ in range(args.reps) for w in (1, 3)]  # interleave to reduce drift
    for index, workers in enumerate(order, start=1):
        stg_id = guard(create_folder(service, f"stg_w{workers}_run{index}", bench_root))
        stg = GoogleDriveZoneStorage(stg_id, creds)
        stores = {"raw": GoogleDriveZoneStorage(raw_id, creds), "stg": stg}
        with tempfile.TemporaryDirectory(prefix="wph-bench-") as tmp, \
                patch.object(db, "DB_PATH", Path(tmp) / "operations.db"), \
                patch.object(runner, "storage_backend", side_effect=stores.__getitem__), \
                patch.object(runner, "RAW_TO_STG_MAX_WORKERS", workers), \
                patch.object(runner.EXECUTOR, "submit"):
            db.init_db()
            queued = runner.start_run("wph_raw_to_stg", args.load_date)
            started = time.perf_counter()
            runner._execute_run(queued["run_id"], "wph_raw_to_stg", args.load_date, queued["tasks"], None)
            total_s = time.perf_counter() - started
            run = db.row("select * from pipeline_run where run_id=?", (queued["run_id"],))
            batch = json.loads(run["metadata_json"])["stg_batch"]
            tasks = db.rows("select task_id,status,checksum from task_run where run_id=?", (queued["run_id"],))
            record = {
                "run": index, "workers": workers, "status": run["status"],
                "reconciliation": run["reconciliation_status"], "loaded_rows": run["loaded_rows"],
                "total_s": round(total_s, 2),
                "validate_phase_s": round(batch["validate_ms"] / 1000, 2),
                "write_phase_s": round(batch["write_ms"] / 1000, 2),
                "read_source": phase_stats(queued["run_id"], "READ_SOURCE"),
                "write_stg": phase_stats(queued["run_id"], "WRITE_STG"),
                "statuses": sorted({t["status"] for t in tasks}),
                "checksums_match_inputs": all(t["checksum"] == input_digests[t["task_id"]] for t in tasks),
            }
        # Read the actual STG output back from Drive for equivalence.
        written = stg.read_many([f"load_date={args.load_date}/{e}.csv" for e in RAW_ENTITIES])
        record["files_written"] = len(written)
        record["output_digests"] = {p.split("/")[-1]: canonical_digest(t) for p, t in sorted(written.items())}
        results.append(record)
        print(f"run {index}: workers={workers} {record['status']} total={record['total_s']}s "
              f"validate={record['validate_phase_s']}s write={record['write_phase_s']}s "
              f"files={record['files_written']}")

    reference = results[0]["output_digests"]
    equivalent = all(r["output_digests"] == reference for r in results)
    summary = {}
    for workers in (1, 3):
        runs = [r for r in results if r["workers"] == workers]
        summary[workers] = {
            "median_total_s": statistics.median(r["total_s"] for r in runs),
            "median_validate_phase_s": statistics.median(r["validate_phase_s"] for r in runs),
            "median_write_phase_s": statistics.median(r["write_phase_s"] for r in runs),
            "median_read_source_sum_s": statistics.median(r["read_source"]["sum_ms"] for r in runs) / 1000,
            "median_write_stg_sum_s": statistics.median(r["write_stg"]["sum_ms"] for r in runs) / 1000,
        }
    checks = {
        "all_runs_success": all(r["status"] == "SUCCESS" and r["reconciliation"] == "PASSED" for r in results),
        "all_18_written_each_run": all(r["files_written"] == 18 and r["statuses"] == ["SUCCESS"] for r in results),
        "output_equivalent_across_runs": equivalent,
        "inputs_identical_every_run": all(r["checksums_match_inputs"] for r in results),
    }
    speedup = summary[1]["median_total_s"] / summary[3]["median_total_s"]
    report = {"drive_folder": {"name": bench_name, "id": bench_root}, "load_date": args.load_date,
              "rows_per_file": args.rows, "runs": results, "summary": summary,
              "speedup_3_vs_1": round(speedup, 2), "checks": checks}
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"raw_to_stg_drive_{stamp}.json"
    out_file.write_text(json.dumps(report, indent=2))
    print(json.dumps({"summary": summary, "speedup_3_vs_1": round(speedup, 2), "checks": checks}, indent=2))
    print(f"Report: {out_file}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
