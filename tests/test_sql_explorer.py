"""Use a disposable warehouse only; never query Drive or mutate the real DWH."""

import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app import main, sql_explorer as explorer
from app.pipeline.registry import MART_TASKS
from fastapi import HTTPException
from pydantic import ValidationError


class SQLExplorerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="wph-sql-tests-")
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "warehouse.db"
        with closing(sqlite3.connect(self.path)) as conn, conn:
            for name in MART_TASKS:
                conn.execute(f'CREATE TABLE "{name}" (id INTEGER PRIMARY KEY, value TEXT)')
                conn.executemany(f'INSERT INTO "{name}" VALUES (?,?)', [(1, "A"), (2, None), (3, "<script>alert(1)</script>")])
            conn.execute("CREATE TABLE _warehouse_state(secret TEXT)")
            conn.execute("INSERT INTO _warehouse_state VALUES ('internal-only')")
        context = patch.object(explorer, "warehouse_path", return_value=self.path)
        context.start()
        self.addCleanup(context.stop)

    def test_catalog_lists_only_the_nine_public_tables_with_columns(self):
        data = explorer.catalog()
        self.assertEqual([table["name"] for table in data["tables"]], list(MART_TASKS))
        self.assertTrue(data["read_only"])
        self.assertEqual(data["tables"][0]["row_count"], 3)
        self.assertEqual(data["tables"][0]["columns"][0], {"name":"id","type":"INTEGER","nullable":False,"primary_key":True})
        self.assertEqual(data["max_rows"], 500)

    def test_select_joins_ctes_aggregates_comments_and_duplicate_aliases(self):
        data = explorer.query("-- demo\nWITH t AS (SELECT * FROM fct_visits) SELECT COUNT(*) AS n FROM t")
        self.assertEqual(data["rows"], [[3]])
        self.assertFalse(data["truncated"])
        data = explorer.query("SELECT v.id AS x, b.id AS x FROM fct_visits v JOIN dim_branch b ON b.id=v.id ORDER BY v.id")
        self.assertEqual(data["columns"], ["x", "x"])
        self.assertEqual(data["rows"], [[1,1],[2,2],[3,3]])
        self.assertEqual(explorer.query("SELECT value FROM fct_visits WHERE id=2")["rows"], [[None]])
        self.assertEqual(explorer.query("SELECT ROUND(SUM(id)/100.0,2) FROM fct_visits")["rows"], [[0.06]])

    def test_output_is_capped_without_rewriting_query_semantics(self):
        data = explorer.query("SELECT * FROM fct_visits ORDER BY id", max_rows=2)
        self.assertEqual(data["returned_rows"], 2)
        self.assertTrue(data["truncated"])
        self.assertFalse(explorer.query("SELECT * FROM fct_visits LIMIT 2", max_rows=2)["truncated"])
        self.assertEqual(explorer.query("SELECT 1e999")["rows"], [["inf"]])
        data = explorer.query("SELECT printf('%03000d',1)")
        self.assertTrue(data["cells_truncated"])
        self.assertLess(len(data["rows"][0][0]), 2100)

    def test_writes_internal_tables_files_and_multi_statements_are_blocked(self):
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        statements = [
            "DELETE FROM fct_visits", "UPDATE fct_visits SET value='bad'", 
            "INSERT INTO fct_visits VALUES(4,'bad')", "DROP TABLE fct_visits",
            "CREATE TABLE bad(id)", "ALTER TABLE fct_visits ADD COLUMN bad TEXT",
            "WITH x AS (SELECT 1) DELETE FROM fct_visits", "EXPLAIN DELETE FROM fct_visits",
            "PRAGMA journal_mode=WAL", "PRAGMA table_info(fct_visits)", "BEGIN",
            "ATTACH DATABASE ':memory:' AS other", "VACUUM INTO 'should-not-exist.db'",
            "SELECT load_extension('missing')", "SELECT readfile('anything')",
            "SELECT * FROM _warehouse_state", "SELECT * FROM sqlite_master",
            "SELECT * FROM pragma_table_info('fct_visits')", "SELECT 1; SELECT 2;",
        ]
        for sql in statements:
            with self.subTest(sql=sql), self.assertRaises(explorer.ExplorerError):
                explorer.query(sql)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)
        with explorer._connection() as conn, self.assertRaises(sqlite3.OperationalError):
            conn.execute("DELETE FROM fct_visits")  # mode=ro even without authorizer

    def test_expensive_query_is_interrupted(self):
        with patch.object(explorer, "TIMEOUT_SECONDS", .02):
            with self.assertRaises(explorer.ExplorerError) as caught:
                explorer.query("WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM t WHERE n<100000000) SELECT SUM(n) FROM t")
        self.assertEqual(caught.exception.status_code, 408)
        self.assertEqual(explorer.query("SELECT COUNT(*) FROM fct_visits")["rows"], [[3]])

    def test_missing_db_is_not_created_and_api_surfaces_errors(self):
        missing = self.path.parent / "not-created.db"
        with patch.object(explorer, "warehouse_path", return_value=missing):
            with self.assertRaises(HTTPException) as caught:
                main.sql_catalog()
            self.assertEqual(caught.exception.status_code, 404)
            self.assertFalse(missing.exists())
        with self.assertRaises(HTTPException) as caught:
            main.sql_query(main.SQLQueryRequest(sql="SELECT unknown FROM fct_visits"))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(main.sql_query(main.SQLQueryRequest(sql="SELECT 1"))["rows"], [[1]])

    def test_input_and_result_size_limits(self):
        for sql, limit in (("",100), (" "*20001,100), ("SELECT 1",0), ("SELECT 1",501)):
            with self.assertRaises(explorer.ExplorerError):
                explorer.query(sql,limit)
        for kwargs in ({"sql":"SELECT 1","max_rows":501}, {"sql":"x"*20001}):
            with self.assertRaises(ValidationError):
                main.SQLQueryRequest(**kwargs)
        with patch.object(explorer,"MAX_RESULT_BYTES",1):
            data=explorer.query("SELECT * FROM fct_visits")
        self.assertTrue(data["truncated"])


if __name__ == "__main__":
    unittest.main()
