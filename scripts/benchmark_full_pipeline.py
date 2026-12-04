"""Benchmark wph_full_pipeline: two code versions, identical inputs and processing modes, isolated stack.

Safety (nothing real is written):
- Google Drive: a NEW folder "wph-full-pipeline-bench-<ts>" in My Drive with raw/ and stg/; the real RAW files of
  one load date are COPIED into it (the real RAW folder is only read). Production STG is never touched.
- PostgreSQL: a LOCAL disposable server. Its base database is a read-only copy of the current Supabase warehouse
  (`connect(readonly=True)`); every measured run starts from a fresh `CREATE DATABASE ... TEMPLATE` of it, reached
  through a local TCP proxy that adds the measured Supabase round-trip latency (labelled "emulated").
- Audit DB and CRM files: copies in the bench folder; data/operations.db and data/crm are never written.

Usage (project root):
  .venv-platform/bin/python scripts/benchmark_full_pipeline.py setup --bench DIR --load-date 2026-11-26 --pg-port 55439
  .venv-platform/bin/python scripts/benchmark_full_pipeline.py run --bench DIR --code <dir containing app/> \
      --mode FORCE_REPROCESS|INCREMENTAL --label before
  .venv-platform/bin/python scripts/benchmark_full_pipeline.py report --bench DIR
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
PROXY_PORT = 55440
STG_RUN_COLUMNS = {"_batch_id", "_ingested_at"}


# --------------------------------------------------------------------------------------------- latency proxy
def start_latency_proxy(target_port, listen_port, one_way_ms):
    """Forward 127.0.0.1:listen_port -> 127.0.0.1:target_port, delaying every chunk by one_way_ms per direction."""
    delay = one_way_ms / 1000

    async def pump(reader, writer):
        queue = asyncio.Queue()

        async def sender():
            while True:
                due, data = await queue.get()
                if data is None:
                    break
                wait = due - asyncio.get_running_loop().time()
                if wait > 0:
                    await asyncio.sleep(wait)
                writer.write(data)
                await writer.drain()
            writer.close()

        task = asyncio.create_task(sender())
        try:
            while data := await reader.read(65536):
                await queue.put((asyncio.get_running_loop().time() + delay, data))
        finally:
            await queue.put((0, None))
            await task

    async def handle(client_reader, client_writer):
        server_reader, server_writer = await asyncio.open_connection("127.0.0.1", target_port)
        await asyncio.gather(pump(client_reader, server_writer), pump(server_reader, client_writer), return_exceptions=True)

    def serve():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        server = loop.run_until_complete(asyncio.start_server(handle, "127.0.0.1", listen_port))
        ready.set()
        loop.run_until_complete(server.serve_forever())

    ready = threading.Event()
    threading.Thread(target=serve, daemon=True).start()
    ready.wait(5)


# --------------------------------------------------------------------------------------------- helpers
def psql(port, sql, db="postgres"):
    subprocess.run(["psql", "-h", "127.0.0.1", "-p", str(port), "-U", "wph_e2e", "-d", db, "-v", "ON_ERROR_STOP=1",
                    "-qAtc", sql], check=True, capture_output=True)


def drive_credentials():
    import google.auth
    from app.storage import DRIVE_SCOPE
    return google.auth.default(scopes=[DRIVE_SCOPE])[0]


def normalized_json(value):
    if isinstance(value, dict):
        return {k: normalized_json(v) for k, v in sorted(value.items()) if not (k.endswith("_at") or k == "snapshot_id")}
    if isinstance(value, list):
        return [normalized_json(v) for v in value]
    return value


def stg_digest(text):
    import csv
    import io
    rows = list(csv.DictReader(io.StringIO(text.replace("\r\n", "\n"), newline="")))
    body = sorted(json.dumps({k: v for k, v in r.items() if k not in STG_RUN_COLUMNS}, sort_keys=True) for r in rows)
    return len(rows), hashlib.sha256("\n".join(body).encode()).hexdigest()[:16]


# --------------------------------------------------------------------------------------------- setup
def setup(args):
    sys.path.insert(0, str(PROJECT))
    from googleapiclient.discovery import build

    from app.config import settings
    from app.pipeline.postgres_dwh import MART_TASKS, connect, contracts, schema_ddl
    from app.pipeline.registry import RAW_ENTITIES
    from app.storage import FOLDER_MIME, GoogleDriveZoneStorage

    bench = Path(args.bench).resolve()
    bench.mkdir(parents=True, exist_ok=True)
    state = {"load_date": args.load_date, "pg_port": args.pg_port}
    creds = drive_credentials()
    service = build("drive", "v3", credentials=creds, cache_discovery=False)

    def folder(name, parent):
        return service.files().create(body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent]},
                                      fields="id", supportsAllDrives=True).execute()["id"]
    root = folder(f"wph-full-pipeline-bench-{datetime.now():%Y%m%dT%H%M%S}", "root")
    state["drive"] = {"root": root, "raw": folder("raw", root), "stg": folder("stg", root)}
    configured = {settings.google_drive_raw_folder_id, settings.google_drive_stg_folder_id, settings.google_drive_dwh_folder_id}
    assert not configured & set(state["drive"].values()), "bench folder collides with a configured root"

    # Copy the real RAW files of the load date (read-only on the real folder).
    real_raw = GoogleDriveZoneStorage(settings.google_drive_raw_folder_id, creds)
    names = [f"{e}.csv" for e in RAW_ENTITIES]
    texts = real_raw.read_partition_texts(args.load_date, names)
    missing = [n for n, v in texts.items() if v["text"] is None]
    assert not missing, f"real RAW files missing: {missing}"
    bench_raw = GoogleDriveZoneStorage(state["drive"]["raw"], creds)
    for name in names:
        bench_raw.write_text(f"load_date={args.load_date}/{name}", texts[name]["text"])
    print("copied", len(names), "RAW files into the bench folder")

    # Base warehouse: read-only copy of Supabase into the local server.
    psql(args.pg_port, "DROP DATABASE IF EXISTS bench_base")
    psql(args.pg_port, "CREATE DATABASE bench_base")
    local = f"postgresql://wph_e2e@127.0.0.1:{args.pg_port}/bench_base"
    schema = settings.postgres_schema
    with connect(readonly=True) as source, connect(dsn=local) as target:
        target.execute(schema_ddl(schema))
        target.execute("SET CONSTRAINTS ALL DEFERRED")
        counts = {}
        for table in [*MART_TASKS, "_warehouse_state"]:
            columns = [r["column_name"] for r in target.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
                (schema, table)).fetchall()]
            cols = ",".join(f'"{c}"' for c in columns)
            with source.cursor() as read, target.cursor() as write:
                with read.copy(f'COPY (SELECT {cols} FROM "{schema}"."{table}") TO STDOUT') as out, \
                        write.copy(f'COPY "{schema}"."{table}" ({cols}) FROM STDIN') as into:
                    for chunk in out:
                        into.write(chunk)
            counts[table] = target.execute(f'SELECT count(*) n FROM "{schema}"."{table}"').fetchone()["n"]
    state["warehouse_rows"] = counts
    print("copied warehouse:", counts)

    # Supabase round-trip latency (read-only), median of 15.
    samples = []
    with connect(readonly=True) as conn:
        for _ in range(15):
            t = time.perf_counter()
            conn.execute("SELECT 1").fetchone()
            samples.append((time.perf_counter() - t) * 1000)
    state["supabase_rtt_ms"] = round(sorted(samples)[len(samples) // 2], 1)

    # CRM files: active snapshot + queue (copies).
    crm = bench / "crm_base"
    if crm.exists():
        shutil.rmtree(crm)
    real = Path(settings.data_dir) / "crm"
    latest = json.loads((real / "latest.json").read_text())
    (crm / "runs").mkdir(parents=True)
    for name in ("latest.json", "queue.json"):
        shutil.copy2(real / name, crm / name)
    shutil.copytree(real / "runs" / latest["run_id"], crm / "runs" / latest["run_id"])
    if (real / "queue_history").exists():
        shutil.copytree(real / "queue_history", crm / "queue_history")
    (bench / "state.json").write_text(json.dumps(state, indent=2))

    # Warm-up: RAW -> STG into the empty bench STG (creates the files) with a fresh audit DB.
    env = child_env(bench, state, PROJECT, proxy=False, data=bench / "warmup")
    subprocess.run([sys.executable, __file__, "_warmup", "--bench", str(bench)], env=env, cwd=PROJECT, check=True)
    print("setup complete:", bench)


def child_env(bench, state, code, proxy, data, db="bench_base"):
    port = PROXY_PORT if proxy else state["pg_port"]
    dsn = f"postgresql://wph_e2e@127.0.0.1:{port}/{db}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("WPH_")}
    env.update(PYTHONPATH=f"{code}:{PROJECT}:{PROJECT}/tests", WPH_DATA_DIR=str(data), WPH_POSTGRES_DSN=dsn, WPH_POSTGRES_READER_DSN=dsn,
               WPH_GOOGLE_AUTH_MODE="adc", WPH_GOOGLE_DRIVE_RAW_FOLDER_ID=state["drive"]["raw"],
               WPH_GOOGLE_DRIVE_STG_FOLDER_ID=state["drive"]["stg"], WPH_GOOGLE_DRIVE_DWH_FOLDER_ID="",
               WPH_DWH_DESTINATION="postgres", WPH_SUPABASE_URL="", WPH_SUPABASE_SERVICE_ROLE_KEY="", WPH_ENV="demo")
    return env


def guard():
    from app.config import settings
    from urllib.parse import urlparse
    assert urlparse(settings.postgres_dsn.get_secret_value()).hostname == "127.0.0.1", "PostgreSQL must be local"
    assert "bench" in str(settings.data_dir), "data dir must be the bench copy"


def warmup(args):
    guard()
    from unittest.mock import patch
    from app import db
    from app.pipeline import runner
    from app.pipeline.registry import RAW_ENTITIES
    from app.storage import storage_backend
    bench = Path(args.bench)
    state = json.loads((bench / "state.json").read_text())
    db.init_db()
    with patch.object(runner.EXECUTOR, "submit"):
        run = runner.start_run(runner.RAW_DAG_ID, state["load_date"])
    runner._execute_run(run["run_id"], runner.RAW_DAG_ID, state["load_date"], list(RAW_ENTITIES), None)
    status = db.row("select status from pipeline_run where run_id=?", (run["run_id"],))["status"]
    assert status == "SUCCESS", status
    texts = storage_backend("stg").read_partition_texts(state["load_date"], [f"{e}.csv" for e in RAW_ENTITIES])
    (bench / "warmup_stg.json").write_text(json.dumps({n: v["text"] for n, v in texts.items()}))
    print("warm-up RAW -> STG", status)


# --------------------------------------------------------------------------------------------- measured run
def run(args):
    bench = Path(args.bench).resolve()
    state = json.loads((bench / "state.json").read_text())
    data = bench / f"run-{args.label}-{args.mode}-{args.rep}"
    if data.exists():
        shutil.rmtree(data)
    data.mkdir()
    shutil.copy2(bench / "warmup" / "operations.db", data / "operations.db")
    shutil.copytree(bench / "crm_base", data / "crm")
    psql(state["pg_port"], "DROP DATABASE IF EXISTS bench_run")
    psql(state["pg_port"], "CREATE DATABASE bench_run TEMPLATE bench_base")
    start_latency_proxy(state["pg_port"], PROXY_PORT, state["supabase_rtt_ms"] / 2)
    env = child_env(bench, state, Path(args.code).resolve(), proxy=True, data=data, db="bench_run")
    env["BENCH_DIRECT_DSN"] = f"postgresql://wph_e2e@127.0.0.1:{state['pg_port']}/bench_run"
    subprocess.run([sys.executable, __file__, "_child", "--bench", str(bench), "--mode", args.mode, "--label", args.label,
                    "--rep", str(args.rep), "--out", str(data / "result.json")], env=env, cwd=PROJECT, check=True)
    print(json.dumps(json.loads((data / "result.json").read_text())["summary"], indent=2))


def child(args):
    guard()
    calls, lock = [], threading.Lock()

    def record(kind):
        with lock:
            calls.append((time.time(), kind))

    import psycopg
    from googleapiclient import http as ghttp
    for name in ("execute", "executemany"):
        original = getattr(psycopg.Cursor, name)
        def wrapped(self, *a, _o=original, _n=name, **k):
            record("db_" + _n)
            return _o(self, *a, **k)
        setattr(psycopg.Cursor, name, wrapped)
    original_copy = psycopg.Cursor.copy
    def copy(self, *a, **k):
        record("db_copy")
        return original_copy(self, *a, **k)
    psycopg.Cursor.copy = copy
    original_connect = psycopg.connect
    def connect(*a, **k):
        record("db_connect")
        return original_connect(*a, **k)
    psycopg.connect = connect
    original_execute = ghttp.HttpRequest.execute
    def http_execute(self, *a, **k):
        kind = "upload" if "/upload/" in self.uri else ("download" if "alt=media" in self.uri else ("list" if self.method == "GET" and "/files?" in self.uri else "other"))
        record("drive_" + kind)
        return original_execute(self, *a, **k)
    ghttp.HttpRequest.execute = http_execute
    original_chunk = ghttp.MediaIoBaseDownload.next_chunk
    def next_chunk(self, *a, **k):
        record("drive_download")
        return original_chunk(self, *a, **k)
    ghttp.MediaIoBaseDownload.next_chunk = next_chunk

    from unittest.mock import patch
    from app import db
    from app.pipeline import runner
    from app.pipeline.processing_mode import AFFECTED_DAGS, set_processing_mode
    from app.pipeline.registry import RAW_ENTITIES
    from app.storage import storage_backend

    bench = Path(args.bench)
    state = json.loads((bench / "state.json").read_text())
    day = state["load_date"]
    # Restore the warm-up STG bytes so the audit DB copy and Drive agree (untimed, not counted).
    stg = storage_backend("stg")
    for name, text in json.loads((bench / "warmup_stg.json").read_text()).items():
        stg.write_text(f"load_date={day}/{name}", text)
    set_processing_mode(args.mode, "benchmark", list(AFFECTED_DAGS))
    calls.clear()

    began = time.perf_counter()
    with patch.object(runner.EXECUTOR, "submit"):
        queued = runner.start_run(runner.FULL_PIPELINE_ID, day)
    runner._execute_run(queued["run_id"], runner.FULL_PIPELINE_ID, day, list(runner.FULL_PIPELINE_STEPS), None)
    total = time.perf_counter() - began
    measured = list(calls)

    full = db.row("select * from pipeline_run where run_id=?", (queued["run_id"],))
    steps = {t["task_id"]: dict(t) for t in db.rows("select * from task_run where run_id=?", (queued["run_id"],))}
    ts = lambda v: datetime.fromisoformat(v).timestamp() if v else None  # noqa: E731

    stages = {}
    for step in runner.FULL_PIPELINE_STEPS:
        t = steps[step]
        child_run = db.row("select * from pipeline_run where run_id=?", (t["target_path"],)) if t["target_path"] else None
        entry = {"status": t["status"], "seconds": round((t["duration_ms"] or 0) / 1000, 1)}
        window = (ts(t["started_at"]), ts(t["finished_at"]))
        kinds = {}
        for at, kind in measured:
            if window[0] and window[0] <= at <= window[1]:
                kinds[kind] = kinds.get(kind, 0) + 1
        entry["calls"] = dict(sorted(kinds.items()))
        if child_run:
            events = db.rows("""select e.phase,e.status,e.occurred_at,e.duration_ms from task_event e join task_run r
                                on r.task_run_id=e.task_run_id where r.run_id=? order by e.occurred_at""", (child_run["run_id"],))
            first = ts(events[0]["occurred_at"]) if events else None
            entry["queue_gate_s"] = round(ts(child_run["started_at"]) - window[0], 1)
            entry["child_s"] = round(ts(child_run["finished_at"]) - ts(child_run["started_at"]), 1)
            if step != runner.RAW_DAG_ID and first:
                entry["exec_gate_and_init_s"] = round(first - ts(child_run["started_at"]), 1)
            if step == "wph_stg_to_postgres":
                builds = [e for e in events if e["phase"] == "BUILD_CURRENT"]
                commit = [e for e in events if e["phase"] == "COMMIT_POSTGRES_BATCH" and e["status"] == "SUCCESS"]
                if builds and commit:
                    entry["prepare_s"] = round(ts(commit[0]["occurred_at"]) - commit[0]["duration_ms"] / 1000 - ts(builds[0]["occurred_at"]), 1)
                    entry["commit_s"] = round(commit[0]["duration_ms"] / 1000, 1)
            if step == runner.RAW_DAG_ID:
                meta = json.loads(child_run["metadata_json"] or "{}").get("stg_batch", {})
                entry["validate_s"] = round(meta.get("validate_ms", 0) / 1000, 1)
                entry["write_s"] = round(meta.get("write_ms", 0) / 1000, 1)
                entry["end_verify_s"] = round(entry["child_s"] - entry["validate_s"] - entry["write_s"], 1)
            if step == runner.OPS_ID:
                entry["crm_publication"] = json.loads(child_run["metadata_json"] or "{}").get("crm_publication", {}).get("status")
        stages[step] = entry

    totals = {}
    for _, kind in measured:
        totals[kind] = totals.get(kind, 0) + 1

    # Output reconciliation (untimed): warehouse content, STG content, CRM queue.
    from app.pipeline.postgres_dwh import MART_TASKS, PostgresWarehouse, connect as pg_connect, content_hash
    warehouse = PostgresWarehouse()
    tables = {}
    with pg_connect(dsn=os.environ["BENCH_DIRECT_DSN"], readonly=True) as conn:
        reports = warehouse.reports(conn)
        for table in MART_TASKS:
            records = warehouse.read(conn, table)
            stable = [{k: v for k, v in r.items() if k != "loaded_at"} for r in records]
            body = sorted(json.dumps(r, sort_keys=True, default=str) for r in stable)
            tables[table] = {"rows": len(records), "content_sha_excl_loaded_at": hashlib.sha256("\n".join(body).encode()).hexdigest()[:16],
                             "reconciliation_status": reports[table].get("reconciliation_status"),
                             "daily_upserted_rows": reports[table].get("daily_upserted_rows"),
                             "verified_content_matches_report": content_hash(table, records) == reports[table].get("verified_content_sha256")}
    stg_out = {f"{e}.csv": stg_digest(stg.read_text(f"load_date={day}/{e}.csv")) for e in sorted(RAW_ENTITIES)}
    queue = json.loads((Path(os.environ["WPH_DATA_DIR"]) / "crm" / "queue.json").read_text())
    result = {
        "summary": {"label": args.label, "mode": args.mode, "rep": args.rep, "status": full["status"], "total_s": round(total, 1),
                    "stages": {k: v["seconds"] for k, v in stages.items()}},
        "stages": stages, "calls_total": dict(sorted(totals.items())),
        "outputs": {"warehouse": tables, "stg": stg_out,
                    "crm_queue_sha": hashlib.sha256(json.dumps(normalized_json(queue), sort_keys=True).encode()).hexdigest()[:16],
                    "crm_queue_as_of": queue.get("queue_as_of_date")},
        "stg_source": json.loads(db.row("select metadata_json from pipeline_run where run_id=?", (steps["wph_stg_to_postgres"]["target_path"],))["metadata_json"] or "{}").get("stg_source"),
        "supabase_rtt_ms_emulated": state["supabase_rtt_ms"],
    }
    Path(args.out).write_text(json.dumps(result, indent=2, default=str))


def report(args):
    bench = Path(args.bench)
    results = [json.loads(p.read_text()) for p in sorted(bench.glob("run-*/result.json"))]
    for r in results:
        s = r["summary"]
        print(f"{s['label']:7} {s['mode']:16} rep{s['rep']} {s['status']:8} total {s['total_s']:6.1f}s  stages {s['stages']}")
        print("        calls", r["calls_total"])
    print(json.dumps(results, indent=1, default=str)[:200])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["setup", "run", "report", "_child", "_warmup"])
    parser.add_argument("--bench", required=True)
    parser.add_argument("--load-date", default="2026-11-26")
    parser.add_argument("--pg-port", type=int, default=55439)
    parser.add_argument("--code", default=str(PROJECT))
    parser.add_argument("--mode", default="FORCE_REPROCESS")
    parser.add_argument("--label", default="after")
    parser.add_argument("--rep", type=int, default=1)
    parser.add_argument("--out")
    args = parser.parse_args()
    {"setup": setup, "run": run, "report": report, "_child": child, "_warmup": warmup}[args.command](args)
