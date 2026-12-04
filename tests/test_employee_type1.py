"""Type 1 employees: synthetic files/temporary databases only, no cloud access."""

import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.pipeline.schema import entity_schema
from app.pipeline.sqlite_dwh import SQLiteCurrentDwh, SQLiteWarehouse
from app.pipeline.tasks import raw_to_stg, stg_to_dwh as loader
from app.storage import LocalZoneStorage
from support import csv_text, valid_row


class EmployeeType1Tests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-employee-type1-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "warehouse.db"
        self.raw = LocalZoneStorage(self.root / "raw")
        self.stg = LocalZoneStorage(self.root / "stg")

    def proposal(self, role="DOCTOR", branch=1, dates=None):
        dates = dates or ["2026-09-01", "2026-09-02"]
        employee = {**valid_row("employees"), "role": role, "branch_id": str(branch)}
        return {"rows": loader._build("dim_employee", dates[-1], {"employees": [employee]}),
                "source_dates": dates, "as_of_date": dates[-1], "input_rows": len(dates), "expected_totals": {}}

    def old_database(self):
        columns = copy.deepcopy(loader._dwh_schemas()["dim_employee"]["columns"])
        columns.update(effective_from={"type": "date", "required": True},
                       effective_to={"type": "date"}, is_current={"type": "boolean", "required": True})
        definitions = []
        for name, rule in columns.items():
            sql_type = "INTEGER" if rule["type"] in {"integer", "boolean"} else "TEXT"
            definitions.append(f'"{name}" {sql_type}' + (" NOT NULL" if rule.get("required") else ""))
        definitions.append('PRIMARY KEY (employee_id,effective_from)')
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("CREATE TABLE dim_employee (" + ",".join(definitions) + ")")
            conn.execute("CREATE TABLE _warehouse_state (table_name text primary key, report_json text not null)")
            names = list(columns)
            for day, role in (("2026-09-01", "NURSE"), ("2026-09-02", "DOCTOR")):
                row = {**self.proposal(role)["rows"][0], "effective_from": day, "effective_to": None, "is_current": 1}
                row["is_active"] = 1
                conn.execute(f"INSERT INTO dim_employee ({','.join(names)}) VALUES ({','.join('?' for _ in names)})",
                             [row[name] for name in names])
            report = {"source_dates": ["2026-09-01", "2026-09-02"], "as_of_date": "2026-09-02",
                      "business_key": "employee_id,effective_from", "actual_rows": 2, "reconciliation_status": "PASSED"}
            conn.execute("INSERT INTO _warehouse_state VALUES ('dim_employee',?)", (json.dumps(report),))

    def read(self, table="dim_employee"):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(f'SELECT * FROM "{table}"')]

    def schema(self):
        with closing(sqlite3.connect(self.path)) as conn:
            return list(conn.execute("PRAGMA table_info(dim_employee)"))

    def assert_no_archive(self):
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE '_dim_employee_%'").fetchone()[0], 0)

    def test_contract_and_transform_are_type1_without_changing_source_fields(self):
        self.assertEqual(loader.CONFLICT_KEYS["dim_employee"], "employee_id")
        self.assertEqual(loader._dwh_schemas()["dim_employee"]["primary_key"], ["employee_id"])
        row = self.proposal()["rows"][0]
        self.assertFalse({"effective_from", "effective_to", "is_current"} & set(row))
        self.assertIn("created_at", entity_schema("employees")["columns"])
        self.assertIn("role", entity_schema("employees")["columns"])

    def test_latest_partition_wins_and_old_rerun_cannot_revert_employee(self):
        for day, role in (("2026-09-01", "NURSE"), ("2026-09-02", "DOCTOR")):
            employee = {**valid_row("employees"), "role": role, "created_at": day + "T09:00:00+07:00"}
            self.raw.write_text(f"load_date={day}/employees.csv", csv_text("employees", [employee]))
            self.assertEqual(raw_to_stg.run("employees", day, "fixture", self.raw, self.stg)["status"], "SUCCESS")
        for day in ("2026-09-02", "2026-09-01", "2026-09-02"):
            context = SQLiteCurrentDwh(self.stg, day, self.path)
            with patch.object(loader.settings, "dwh_destination", "sqlite"):
                result = loader.run("dim_employee", day, self.stg, None, run_id="test", current_context=context)
            self.assertEqual(result["reconciliation_status"], "PASSED")
        self.assertEqual(len(self.read()), 1)
        self.assertEqual(self.read()[0]["employee_role"], "DOCTOR")

    def test_keyed_upsert_changes_attributes_without_duplicate_or_fact_rekey(self):
        store = SQLiteWarehouse(self.path)
        store.publish("dim_employee", self.proposal("NURSE"), "before")
        source = {name: [valid_row(name)] for name in loader.SOURCES["fct_visits"]}
        facts = loader._build("fct_visits", "2026-09-02", source)
        store.publish("fct_visits", {"rows": facts, "source_dates": ["2026-09-02"], "as_of_date": "2026-09-02",
                                     "input_rows": 1, "expected_totals": {}}, "fact")
        before = self.read("fct_visits")
        store.publish("dim_employee", self.proposal("DOCTOR", branch=2), "after")
        store.publish("dim_employee", self.proposal("DOCTOR", branch=2), "again")
        self.assertEqual(len(self.read()), 1)
        self.assertEqual(self.read()[0]["home_branch_id"], 2)
        self.assertEqual(self.read("fct_visits"), before)
        self.assertEqual(store.report("dim_employee")["dimension_strategy"], "SCD_TYPE_1")

    def test_opening_legacy_database_does_not_migrate_it(self):
        self.old_database()
        before, schema = self.read(), self.schema()
        SQLiteWarehouse(self.path)
        self.assertEqual(self.read(), before)
        self.assertEqual(self.schema(), schema)
        self.assert_no_archive()

    def test_migration_uses_full_source_proposal_and_archives_original_rows(self):
        self.old_database()
        before = self.read()
        store = SQLiteWarehouse(self.path)
        store.publish("dim_employee", self.proposal("RECEPTION", branch=2), "migration")
        self.assertEqual(len(self.read()), 1)
        self.assertEqual(self.read()[0]["employee_role"], "RECEPTION")
        self.assertEqual([row[1] for row in self.schema() if row[5]], ["employee_id"])
        self.assertEqual(self.read("_dim_employee_before_type1"), before)
        self.assertEqual(store.report("dim_employee")["legacy_archive_table"], "_dim_employee_before_type1")
        store.publish("dim_employee", self.proposal("DOCTOR"), "retry")
        self.assertEqual(self.read("_dim_employee_before_type1"), before)
        self.assertEqual(len(self.read()), 1)

    def test_failed_verification_rolls_back_schema_rows_archive_and_report(self):
        self.old_database()
        store = SQLiteWarehouse(self.path)
        before, schema, report = self.read(), self.schema(), store.report("dim_employee")
        with patch.object(store, "_verify", side_effect=ValueError("injected readback failure")):
            with self.assertRaisesRegex(ValueError, "injected"):
                store.publish("dim_employee", self.proposal(), "failed")
        self.assertEqual(self.read(), before)
        self.assertEqual(self.schema(), schema)
        self.assertEqual(store.report("dim_employee"), report)
        self.assert_no_archive()

    def test_invalid_proposal_cannot_migrate_legacy_data(self):
        self.old_database()
        store = SQLiteWarehouse(self.path)
        bad = self.proposal()
        bad["rows"][0]["employee_id"] = None
        with self.assertRaisesRegex(ValueError, "Schema validation"):
            store.publish("dim_employee", bad, "invalid")
        self.assertEqual(len(self.read()), 2)
        self.assert_no_archive()

    def test_incomplete_history_cannot_migrate_legacy_data(self):
        self.old_database()
        store = SQLiteWarehouse(self.path)
        with self.assertRaisesRegex(ValueError, "previously loaded STG dates"):
            store.publish("dim_employee", self.proposal(dates=["2026-09-02"]), "incomplete")
        self.assertEqual(len(self.read()), 2)
        self.assert_no_archive()

    def test_older_cutoff_cannot_migrate_legacy_data(self):
        self.old_database()
        store = SQLiteWarehouse(self.path)
        proposal = self.proposal()
        proposal["as_of_date"] = "2026-09-01"
        with self.assertRaisesRegex(ValueError, "accepted cutoff"):
            store.publish("dim_employee", proposal, "old")
        self.assertEqual(len(self.read()), 2)
        self.assert_no_archive()

    def test_unknown_schema_is_not_automatically_migrated(self):
        self.old_database()
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("ALTER TABLE dim_employee ADD COLUMN unexpected TEXT")
        with self.assertRaisesRegex(ValueError, "SQLite schema mismatch"):
            SQLiteWarehouse(self.path)
        self.assertEqual(len(self.read()), 2)
        self.assert_no_archive()

    def test_existing_archive_is_not_overwritten(self):
        self.old_database()
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("CREATE TABLE _dim_employee_before_type1 (keep_me TEXT)")
            conn.execute("INSERT INTO _dim_employee_before_type1 VALUES ('preserve')")
        with self.assertRaisesRegex(ValueError, "archive/candidate already exists"):
            SQLiteWarehouse(self.path).publish("dim_employee", self.proposal(), "conflict")
        self.assertEqual(self.read("_dim_employee_before_type1"), [{"keep_me": "preserve"}])
        self.assertEqual(len(self.read()), 2)

    def test_physical_fk_dependencies_require_review_before_migration(self):
        self.old_database()
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("CREATE TABLE custom_fact (employee_id INTEGER REFERENCES dim_employee(employee_id))")
        with self.assertRaisesRegex(ValueError, "physical FK dependencies"):
            SQLiteWarehouse(self.path).publish("dim_employee", self.proposal(), "fk")
        self.assertEqual(len(self.read()), 2)
        self.assert_no_archive()


if __name__ == "__main__":
    unittest.main()
