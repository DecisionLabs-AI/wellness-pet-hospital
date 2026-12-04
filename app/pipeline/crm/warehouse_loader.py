"""Verified SQLite read-only warehouse connector and integration interface."""
from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any, Union
from urllib.parse import quote

import pandas as pd


class WarehouseIntegrationError(RuntimeError):
    """Raised when a warehouse does not satisfy the documented contract."""


REQUIRED_COLUMNS = {
    "fct_visits": {"visit_id", "visit_date_key", "pet_key", "visit_status", "branch_key"},
    "fct_invoice_lines": {"invoice_item_id", "visit_id", "invoice_date_key", "pet_key", "product_key", "net_amount_cents"},
    "dim_product": {"product_id", "product_type", "product_name"},
    "dim_date": {"date_key", "full_date"},
    "dim_pet": {"pet_id", "birth_date", "age_range", "species_name", "breed_name"},
    "dim_branch": {"branch_id", "branch_name"},
}


class WarehouseLoader:
    """Read-only source adapter.

    SQLite is the only adapter verified in this project. The URL is supplied by
    configuration and is never a credential-bearing hardcoded connection.
    Other engines intentionally fail clearly until Tech Team supplies an
    adapter that implements this same interface and contract.
    """

    def __init__(self, warehouse_url: str):
        self.warehouse_url = warehouse_url

    def _sqlite_path(self) -> Path:
        prefix = "sqlite:///"
        if not self.warehouse_url.startswith(prefix):
            raise WarehouseIntegrationError(
                "BLOCKED: only SQLite has been verified locally. Provide a "
                "warehouse adapter implementing WarehouseLoader's methods for this engine."
            )
        raw = self.warehouse_url[len(prefix):]
        if not raw:
            raise WarehouseIntegrationError("SQLite URL has no database path.")
        return Path(raw).expanduser().resolve()

    def connect(self) -> sqlite3.Connection:
        path = self._sqlite_path()
        if not path.is_file():
            raise WarehouseIntegrationError(f"Warehouse snapshot does not exist: {path}")
        connection = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only = ON")
        return connection

    def validate_contract(self) -> dict[str, Any]:
        connection = self.connect()
        try:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            missing_tables = sorted(set(REQUIRED_COLUMNS).difference(tables))
            missing_columns: dict[str, list[str]] = {}
            for table, expected in REQUIRED_COLUMNS.items():
                if table in tables:
                    found = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                    absent = sorted(expected.difference(found))
                    if absent:
                        missing_columns[table] = absent
            if missing_tables or missing_columns:
                raise WarehouseIntegrationError(
                    f"Warehouse contract mismatch. Missing tables={missing_tables}; missing columns={missing_columns}"
                )
            return {"status": "VERIFIED", "engine": "SQLite", "tables": sorted(REQUIRED_COLUMNS), "mode": "read-only"}
        finally:
            connection.close()

    @staticmethod
    def _date(value: Union[str, dt.date]) -> str:
        return dt.date.fromisoformat(str(value)).isoformat()

    def source_status(self, as_of_date: Union[str, dt.date]) -> dict[str, Any]:
        as_of = self._date(as_of_date)
        connection = self.connect()
        try:
            visits = int(connection.execute("""
                SELECT COUNT(*) FROM fct_visits v JOIN dim_date d ON d.date_key=v.visit_date_key
                WHERE d.full_date <= ?
            """, (as_of,)).fetchone()[0])
            invoice_lines = int(connection.execute("""
                SELECT COUNT(*) FROM fct_invoice_lines i JOIN dim_date d ON d.date_key=i.invoice_date_key
                WHERE d.full_date <= ?
            """, (as_of,)).fetchone()[0])
            maximum_visit = connection.execute("""
                SELECT MAX(d.full_date) FROM fct_visits v JOIN dim_date d ON d.date_key=v.visit_date_key
                WHERE d.full_date <= ?
            """, (as_of,)).fetchone()[0]
            maximum_invoice = connection.execute("""
                SELECT MAX(d.full_date) FROM fct_invoice_lines i JOIN dim_date d ON d.date_key=i.invoice_date_key
                WHERE d.full_date <= ?
            """, (as_of,)).fetchone()[0]
            qualifying = int(connection.execute("""
                SELECT COUNT(DISTINCT v.visit_id)
                FROM fct_visits v
                JOIN dim_date d ON d.date_key=v.visit_date_key
                JOIN fct_invoice_lines i ON i.visit_id=v.visit_id
                JOIN dim_date bill_date ON bill_date.date_key=i.invoice_date_key
                JOIN dim_product p ON p.product_id=i.product_key
                WHERE d.full_date <= ? AND bill_date.full_date <= ?
                AND v.visit_status='COMPLETED' AND p.product_type='SERVICE' AND v.pet_key IS NOT NULL
            """, (as_of, as_of)).fetchone()[0])
            return {
                "status": "VERIFIED", "connector": "SQLite read-only", "as_of_date": as_of,
                "source_visit_records_through_as_of": visits,
                "source_invoice_item_records_through_as_of": invoice_lines,
                "qualifying_visit_records_through_as_of": qualifying,
                "latest_visit_date_in_selected_snapshot": maximum_visit,
                "latest_invoice_date_in_selected_snapshot": maximum_invoice,
                "ingestion_status": "NOT AVAILABLE — no ingestion log was supplied to this package",
            }
        finally:
            connection.close()

    def qualifying_visits(self, as_of_date: Union[str, dt.date]) -> pd.DataFrame:
        """One row per qualifying visit; the invoice join is deduplicated by visit_id."""
        as_of = self._date(as_of_date)
        connection = self.connect()
        try:
            data = pd.read_sql_query("""
                SELECT DISTINCT v.visit_id, v.pet_key, d.full_date AS visit_date,
                       v.branch_key AS branch_id, b.branch_name
                FROM fct_visits v
                JOIN dim_date d ON d.date_key=v.visit_date_key
                JOIN fct_invoice_lines i ON i.visit_id=v.visit_id
                JOIN dim_date bill_date ON bill_date.date_key=i.invoice_date_key
                JOIN dim_product p ON p.product_id=i.product_key
                JOIN dim_branch b ON b.branch_id=v.branch_key
                WHERE d.full_date <= ? AND bill_date.full_date <= ?
                AND v.visit_status='COMPLETED' AND p.product_type='SERVICE' AND v.pet_key IS NOT NULL
                ORDER BY v.pet_key, d.full_date, v.visit_id
            """, connection, params=(as_of, as_of))
        finally:
            connection.close()
        data["visit_date"] = pd.to_datetime(data["visit_date"]).dt.date
        return data

    def completed_visits(self, as_of_date: Union[str, dt.date]) -> pd.DataFrame:
        as_of = self._date(as_of_date)
        connection = self.connect()
        try:
            data = pd.read_sql_query("""
                SELECT v.visit_id, v.pet_key, d.full_date AS visit_date
                FROM fct_visits v JOIN dim_date d ON d.date_key=v.visit_date_key
                WHERE d.full_date <= ? AND v.visit_status='COMPLETED' AND v.pet_key IS NOT NULL
            """, connection, params=(as_of,))
        finally:
            connection.close()
        data["visit_date"] = pd.to_datetime(data["visit_date"]).dt.date
        return data

    def invoice_items(self, as_of_date: Union[str, dt.date]) -> pd.DataFrame:
        """Pet-attributed invoice-item grain only; no visit join means no multiplication."""
        as_of = self._date(as_of_date)
        connection = self.connect()
        try:
            data = pd.read_sql_query("""
                SELECT i.invoice_item_id, i.pet_key, d.full_date AS invoice_date, i.net_amount_cents
                FROM fct_invoice_lines i JOIN dim_date d ON d.date_key=i.invoice_date_key
                WHERE d.full_date <= ? AND i.pet_key IS NOT NULL
                ORDER BY i.pet_key, d.full_date, i.invoice_item_id
            """, connection, params=(as_of,))
        finally:
            connection.close()
        data["invoice_date"] = pd.to_datetime(data["invoice_date"]).dt.date
        return data

    def pet_context(self, as_of_date: Union[str, dt.date]) -> pd.DataFrame:
        """Current dimension attributes plus SERVICE catalog history through as-of date."""
        as_of = self._date(as_of_date)
        connection = self.connect()
        try:
            pets = pd.read_sql_query("SELECT pet_id AS pet_key, birth_date, age_range, species_name, breed_name FROM dim_pet", connection)
            services = pd.read_sql_query("""
                SELECT i.pet_key, d.full_date AS invoice_date, p.product_name
                FROM fct_invoice_lines i
                JOIN dim_date d ON d.date_key=i.invoice_date_key
                JOIN dim_product p ON p.product_id=i.product_key
                WHERE d.full_date <= ? AND i.pet_key IS NOT NULL AND p.product_type='SERVICE'
                ORDER BY i.pet_key, d.full_date, i.invoice_item_id
            """, connection, params=(as_of,))
        finally:
            connection.close()
        services["invoice_date"] = pd.to_datetime(services["invoice_date"]).dt.date
        return pets, services
