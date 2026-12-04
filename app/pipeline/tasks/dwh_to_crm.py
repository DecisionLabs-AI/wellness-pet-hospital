"""Manual DWH → features → frozen inference → verified CRM dashboard snapshot.

Read an immutable SQLite backup, gate every stage, preserve source keys, and
publish a new latest pointer only after reconciliation. No fitting or outreach.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

from ...config import settings
from ...db import utc_now
from ..crm.config import HIGH_RISK_THRESHOLD, HIGH_VALUE_THRESHOLD, MODEL_ARTIFACT, POLICY_VERSION

TASKS = (
    "check_dwh_snapshot", "build_pet_features", "calculate_historical_value",
    "score_nonreturn_risk", "assign_crm_priority", "build_dashboard_profile", "verify_and_publish",
)
OUTPUTS = {
    TASKS[0]: ("warehouse.db", "source_status.json"),
    TASKS[1]: ("qualifying_visits_asof.csv", "eligible_pet_features.csv", "ineligible_pets.csv"),
    TASKS[2]: ("historical_value.csv",),
    TASKS[3]: ("model_scores.csv",),
    TASKS[4]: ("crm_priority.csv",),
    TASKS[5]: ("pet_single_view.csv", "branch_exclusions.csv"),
}


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def crm_root():
    return Path(settings.data_dir).resolve() / "crm"


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


class CrmRunContext:
    """Stage checkpoints are local artifacts, never the mutable live warehouse."""

    def __init__(self, run_id, as_of_date, parent_run_id=None):
        self.as_of = date.fromisoformat(as_of_date).isoformat()
        self.root = crm_root()
        for identifier in (run_id, parent_run_id):
            if identifier and not re.fullmatch(r"[A-Za-z0-9_.-]+", identifier):
                raise ValueError("Invalid CRM run ID")
        self.path = self.root / "runs" / run_id
        self.path.mkdir(parents=True, exist_ok=False)
        self.run_id = run_id
        self.state = {"run_id": run_id, "as_of_date": self.as_of, "stages": {},
                      "source_destination": settings.dwh_destination,
                      "policy_version": POLICY_VERSION, "branch_id": settings.crm_branch_id,
                      "branch_name": settings.crm_branch_name, "model_sha256": digest(MODEL_ARTIFACT)}
        if parent_run_id:
            parent = self.root / "runs" / parent_run_id
            old = json.loads((parent / "checkpoint.json").read_text())
            for key in ("as_of_date", "policy_version", "branch_id", "branch_name", "model_sha256", "source_destination"):
                if old[key] != self.state[key]:
                    raise ValueError(f"Cannot reuse CRM stages: {key} changed. Run the full DAG.")
            for stage, hashes in old["stages"].items():
                if stage not in OUTPUTS:
                    continue
                if set(hashes) != set(OUTPUTS[stage]):
                    raise ValueError("Invalid CRM checkpoint contract")
                for name, checksum in hashes.items():
                    if digest(parent / name) != checksum:
                        raise ValueError(f"CRM retry artifact changed: {name}. Run the full DAG.")
                    shutil.copy2(parent / name, self.path / name)
                self.state["stages"][stage] = hashes
            self.state["parent_run_id"] = parent_run_id
            if "scored_at" in old:
                self.state["scored_at"] = old["scored_at"]
        atomic_json(self.path / "checkpoint.json", self.state)

    def read(self, name):
        import pandas as pd
        return pd.read_csv(self.path / name, keep_default_na=False)

    def write(self, name, frame):
        frame.to_csv(self.path / name, index=False)

    def _loader(self):
        from ..crm.warehouse_loader import WarehouseLoader
        return WarehouseLoader("sqlite:///" + str(self.path / "warehouse.db"))

    def execute(self, task_id):
        index = TASKS.index(task_id)
        for earlier in TASKS[:index]:
            hashes = self.state["stages"].get(earlier)
            if not hashes or any(digest(self.path / name) != value for name, value in hashes.items()):
                raise ValueError(f"Required CRM stage is missing or changed: {earlier}. Run upstream tasks first.")
        # Re-running a stage invalidates all its downstream checkpoints.
        for stage in TASKS[index:]:
            self.state["stages"].pop(stage, None)
        atomic_json(self.path / "checkpoint.json", self.state)
        source, loaded, rejected, detail = getattr(self, task_id)()
        if task_id in OUTPUTS:
            self.state["stages"][task_id] = {name: digest(self.path / name) for name in OUTPUTS[task_id]}
        atomic_json(self.path / "checkpoint.json", self.state)
        return {"source_rows": source, "loaded_rows": loaded, "rejected_rows": rejected,
                "status": "SUCCESS", "reconciliation_status": "PASSED",
                "source_path": str(self.path / "warehouse.db"), "target_path": str(self.path),
                "checksum": digest(self.path / "checkpoint.json"), "message": detail}

    def check_dwh_snapshot(self):
        from ..sqlite_dwh import SQLiteWarehouse, warehouse_path
        from . import stg_to_dwh as loader
        from ..crm.warehouse_loader import REQUIRED_COLUMNS

        source_database = {"engine": "SQLite"}
        if settings.dwh_destination == "postgres":
            from ..postgres_migration import export_sqlite_snapshot
            source_database = export_sqlite_snapshot(self.path / "warehouse.db")
        else:
            source = warehouse_path().resolve()
            if not source.is_file():
                raise FileNotFoundError("Build the SQLite DWH before running CRM.")
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
                with closing(sqlite3.connect(self.path / "warehouse.db")) as dst:
                    src.backup(dst)
        view = SQLiteWarehouse.__new__(SQLiteWarehouse)
        view.path = self.path / "warehouse.db"
        reports = {}
        with closing(view.connect(readonly=True)) as conn:
            if [row[0] for row in conn.execute("PRAGMA integrity_check")] != ["ok"]:
                raise ValueError("DWH integrity check failed")
            self._loader().validate_contract()
            for table in REQUIRED_COLUMNS:
                report = view.report(table)
                if not report or report.get("reconciliation_status") != "PASSED":
                    raise ValueError(f"No verified DWH load report for {table}")
                actual = view._read(conn, table)
                if len(actual) != report["actual_rows"] or loader._content_hash(table, actual) != report["verified_content_sha256"]:
                    raise ValueError(f"DWH changed after verification: {table}")
                view._verify(conn, table, {"rows": actual, "expected_totals": report["expected_totals"]})
                reports[table] = report
            first = next(iter(reports.values()))
            if any((r["as_of_date"], r["source_dates"]) != (first["as_of_date"], first["source_dates"]) for r in reports.values()):
                raise ValueError("DWH source tables have different verified coverage. Complete the DWH load first.")
            if self.as_of not in first["source_dates"] or self.as_of > first["as_of_date"]:
                raise ValueError(f"As-of date {self.as_of} has no verified source partition")
            branch = conn.execute("SELECT branch_name FROM dim_branch WHERE branch_id=?", (settings.crm_branch_id,)).fetchone()
            if not branch or branch[0] != settings.crm_branch_name:
                raise ValueError("Configured CRM branch ID/name does not match dim_branch; confirm branch configuration.")
            relationships = [
                ("fct_visits", "visit_date_key", "dim_date", "date_key"),
                ("fct_visits", "pet_key", "dim_pet", "pet_id"),
                ("fct_visits", "branch_key", "dim_branch", "branch_id"),
                ("fct_invoice_lines", "invoice_date_key", "dim_date", "date_key"),
                ("fct_invoice_lines", "pet_key", "dim_pet", "pet_id"),
                ("fct_invoice_lines", "product_key", "dim_product", "product_id"),
                ("fct_invoice_lines", "visit_id", "fct_visits", "visit_id"),
            ]
            for child, key, parent, pk in relationships:
                count = conn.execute(f'SELECT COUNT(*) FROM "{child}" c LEFT JOIN "{parent}" p ON c."{key}"=p."{pk}" WHERE c."{key}" IS NOT NULL AND p."{pk}" IS NULL').fetchone()[0]
                if count:
                    raise ValueError(f"DWH relationship error: {child}.{key} ({count} missing parents)")
        status = self._loader().source_status(self.as_of)
        status.update(source_database=source_database, snapshot_sha256=digest(view.path), verified_cutoff=first["as_of_date"],
                      source_dates=first["source_dates"], ingestion_status="Verified DWH table readback reports")
        atomic_json(self.path / "source_status.json", status)
        return len(reports), len(reports), 0, f"Verified immutable DWH snapshot: {len(reports)} source tables; as-of {self.as_of}"

    def build_pet_features(self):
        from ..crm.pet_features import build_features
        qualifying = self._loader().qualifying_visits(self.as_of)
        if any(day.isoformat() > self.as_of for day in qualifying.visit_date):
            raise ValueError("Feature inputs contain visits after the scoring cutoff")
        eligible, ineligible = build_features(qualifying, self.as_of)
        candidates = qualifying.pet_key.nunique()
        if candidates != len(eligible) + len(ineligible):
            raise ValueError("Candidate = eligible + ineligible reconciliation failed")
        self.write("qualifying_visits_asof.csv", qualifying)
        self.write("eligible_pet_features.csv", eligible)
        self.write("ineligible_pets.csv", ineligible)
        return int(candidates), int(candidates), 0, f"{candidates} candidate Pets = {len(eligible)} eligible + {len(ineligible)} ineligible; all branches before attribution"

    def calculate_historical_value(self):
        from ..crm.historical_value import calculate
        eligible = self.read("eligible_pet_features.csv")
        lines = self._loader().invoice_items(self.as_of)
        value = calculate(lines, self._loader().completed_visits(self.as_of), eligible.pet_key)
        expected = int(lines.loc[lines.pet_key.isin(eligible.pet_key), "net_amount_cents"].sum())
        if int(value.total_historical_revenue_cents.sum()) != expected:
            raise ValueError("Historical Value exact-money reconciliation failed")
        self.write("historical_value.csv", value)
        return len(eligible), len(value), 0, f"Historical Value reconciled at invoice-item grain: {expected} cents"

    def score_nonreturn_risk(self):
        from ..crm.model_inference import load_v4_model, score
        if digest(MODEL_ARTIFACT) != self.state["model_sha256"]:
            raise ValueError("Frozen model artifact changed during the run")
        frame = score(self.read("eligible_pet_features.csv"), load_v4_model(MODEL_ARTIFACT))
        if not frame.predicted_personalized_nonreturn_risk.between(0, 1).all():
            raise ValueError("Model probabilities must be finite and between 0 and 1")
        self.write("model_scores.csv", frame)
        self.state["scored_at"] = utc_now()
        return len(frame), len(frame), 0, "Frozen Random Forest inference completed; no training"

    def assign_crm_priority(self):
        from ..crm.crm_priority import assign
        frame = assign(self.read("model_scores.csv"), self.read("historical_value.csv"))
        if frame.pet_key.duplicated().any() or not frame.priority_group.isin(["P1", "P2", "P3", "P4"]).all():
            raise ValueError("Priority output failed one-row-per-Pet contract")
        self.write("crm_priority.csv", frame)
        return len(frame), len(frame), 0, "P1–P4 assigned using frozen risk × Historical Value policy"

    def build_dashboard_profile(self):
        import pandas as pd
        priority = self.read("crm_priority.csv")
        qualifying = self._loader().qualifying_visits(self.as_of)
        latest = qualifying.loc[qualifying.visit_date.eq(qualifying.groupby("pet_key").visit_date.transform("max"))]
        branches = latest.groupby("pet_key", as_index=False).agg(
            latest_visit_count=("visit_id", "nunique"), latest_branch_count=("branch_id", "nunique"),
            branch_id=("branch_id", "first"), branch_name=("branch_name", "first"))
        frame = priority.merge(branches, on="pet_key", how="left", validate="one_to_one")
        unique = frame.latest_visit_count.eq(1) & frame.latest_branch_count.eq(1)
        selected = unique & frame.branch_id.eq(settings.crm_branch_id) & frame.branch_name.eq(settings.crm_branch_name)
        excluded = frame.loc[~selected, ["pet_key", "anonymous_pet_id"]].copy()
        excluded["reason"] = ["ambiguous_latest_visit" if not item else "other_branch" for item in unique.loc[~selected]]
        frame = frame.loc[selected].copy()
        _, services = self._loader().pet_context(self.as_of)
        history = {key: "; ".join(group.product_name.tail(5).astype(str)) for key, group in services.groupby("pet_key")}
        frame["service_history_latest_5_catalog_items_asof_anchor"] = frame.pet_key.map(history).fillna("Not available")
        frame["anchor_date"] = self.as_of
        frame["model_sha256"] = self.state["model_sha256"]
        frame["policy_version"] = POLICY_VERSION
        self.write("pet_single_view.csv", frame)
        self.write("branch_exclusions.csv", excluded)
        return len(priority), len(frame), 0, f"Branch cohort: {len(frame)} Pets; {len(excluded)} excluded by explicit branch/ambiguity rule (not rejected data)"

    def verify_and_publish(self):
        import pandas as pd
        from ..crm.config import HIGH_RISK_THRESHOLD, HIGH_VALUE_THRESHOLD
        eligible, ineligible = self.read("eligible_pet_features.csv"), self.read("ineligible_pets.csv")
        priority, profile = self.read("crm_priority.csv"), self.read("pet_single_view.csv")
        exclusions = self.read("branch_exclusions.csv")
        candidates = self.read("qualifying_visits_asof.csv").pet_key.nunique()
        if candidates != len(eligible) + len(ineligible) or len(eligible) != len(priority):
            raise ValueError("CRM count reconciliation failed")
        if len(profile) + len(exclusions) != len(priority):
            raise ValueError("Branch cohort reconciliation failed")
        for frame in (priority, profile):
            if frame.pet_key.duplicated().any() or frame.anonymous_pet_id.duplicated().any():
                raise ValueError("Duplicate Pet identity in CRM output")
            if frame.anonymous_pet_id.tolist() != [f"PET_{int(key):05d}" for key in frame.pet_key]:
                raise ValueError("Stable Pet identity reconciliation failed")
            risk, value = frame.predicted_personalized_nonreturn_risk, frame.total_historical_revenue
            expected = ["P1" if r >= HIGH_RISK_THRESHOLD and v >= HIGH_VALUE_THRESHOLD else
                        "P2" if r >= HIGH_RISK_THRESHOLD else "P3" if v >= HIGH_VALUE_THRESHOLD else "P4" for r, v in zip(risk, value)]
            if not risk.between(0, 1).all() or frame.priority_group.tolist() != expected:
                raise ValueError("Frozen priority policy verification failed")
        if not set(profile.pet_key).issubset(set(priority.pet_key)):
            raise ValueError("Dashboard profile contains an unscored Pet")
        if digest(MODEL_ARTIFACT) != self.state["model_sha256"]:
            raise ValueError("Model artifact changed; publication stopped")
        summary = {"candidate_pets": int(candidates), "eligible_pets": len(eligible), "ineligible_pets": len(ineligible),
                   "scored_pets": len(priority), "dashboard_pets": len(profile), "excluded_from_branch": len(exclusions),
                   "priority_counts": {key: int(priority.priority_group.eq(key).sum()) for key in ["P1", "P2", "P3", "P4"]}}
        manifest = {key: value for key, value in self.state.items() if key != "stages"}
        manifest.update(status="VERIFIED", verified_at=utc_now(), counts=summary,
                        risk_threshold=HIGH_RISK_THRESHOLD, value_threshold=HIGH_VALUE_THRESHOLD,
                        files={name: checksum for hashes in self.state["stages"].values() for name, checksum in hashes.items()},
                        current_model_performance="Awaiting matured outcome labels; no current performance claim")
        from dashboard.data_loader import load_verified_snapshot

        if not any(name in manifest["branch_name"].casefold() for name in ("สุขุมวิท", "sukhumvit")):
            raise ValueError("Only Sukhumvit snapshots may be published")
        # The scoring month comes from the data cutoff, never from the execution clock.
        manifest.update(snapshot_id=self.run_id, score_as_of_date=self.as_of, score_month=self.as_of[:7],
                        scored_at=self.state.get("scored_at") or utc_now(), model_version="Random Forest V4")
        atomic_json(self.path / "manifest.json", manifest)
        pointer = {"run_id": self.run_id, "as_of_date": self.as_of,
                    "manifest_sha256": digest(self.path / "manifest.json")}
        load_verified_snapshot(self.root, pointer)
        latest = self.root / "latest.json"
        if latest.exists():
            old = json.loads(latest.read_text())
            if old["as_of_date"] > self.as_of:
                raise ValueError("Cannot replace a newer scoring cutoff")
            _, _, previous = load_verified_snapshot(self.root, old)
            if all(previous.get(k) == manifest.get(k) for k in
                   ("as_of_date", "model_sha256", "policy_version", "source_destination")) and (
                previous["files"]["pet_single_view.csv"] == manifest["files"]["pet_single_view.csv"]
            ):
                return len(priority), len(priority), 0, "Scores unchanged; previous verified snapshot retained"
        atomic_json(latest, pointer)
        return len(priority), len(priority), 0, f"Verified CRM snapshot published: {len(priority)} scored Pets; {len(profile)} branch Pets available in Dashboard"


def run(task_id, context, step):
    with step(task_id.upper()) as metadata:
        payload = context.execute(task_id)
        metadata.update(payload, as_of_date=context.as_of, policy_version=POLICY_VERSION,
                        model_sha256=context.state["model_sha256"])
        if task_id == "verify_and_publish":
            metadata["cohort_counts"] = json.loads((context.path / "manifest.json").read_text())["counts"]
    return payload
