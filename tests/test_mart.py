"""Pure analytical transformations and mocked Supabase calls; no network writes."""

import unittest
import csv
import io
import json
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from app.pipeline.tasks import stg_to_dwh as mart
from app.pipeline.schema import entity_schema
from app.storage import LocalZoneStorage
from support import valid_row


class MartTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wph-mart-tests-")
        self.addCleanup(temporary.cleanup)
        self.stg = LocalZoneStorage(Path(temporary.name) / "stg")
        self.dwh = LocalZoneStorage(Path(temporary.name) / "dwh")
        context = patch.object(mart.settings, "dwh_destination", "local")
        context.start()
        self.addCleanup(context.stop)

    def stg_source(self, entity, records=None, metadata=None):
        records = [valid_row(entity)] if records is None else records
        fields = list(entity_schema(entity)["columns"])
        meta = {"_batch_id": "test", "_load_date": "2026-11-08",
                "_source_file": f"{entity}.csv", "_ingested_at": "2026-11-08T00:00:00Z",
                "_schema_version": "v1", "_row_hash": "a" * 64}
        meta.update(metadata or {})
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=fields + list(meta))
        writer.writeheader()
        writer.writerows({**r, **meta} for r in records)
        self.stg.write_text(f"load_date=2026-11-08/{entity}.csv", output.getvalue())

    def run_mart(self, task="dim_branch"):
        return mart.run(task, "2026-11-08", self.stg, self.dwh)

    def test_invoice_line_grain_and_margin(self):
        source = {
            "invoices": [
                {
                    "invoice_id": "1",
                    "customer_id": "3",
                    "pet_id": "4",
                    "branch_id": "2",
                    "visit_id": "5",
                    "invoice_date": "2026-11-08",
                }
            ],
            "invoice_items": [
                {
                    "invoice_item_id": "7",
                    "invoice_id": "1",
                    "product_id": "6",
                    "quantity": "2",
                    "unit_price": "100",
                    "unit_cost": "30",
                    "discount_amount": "10",
                    "total_amount": "190",
                }
            ],
        }
        output = mart._build("fct_invoice_lines", "2026-11-08", source)
        self.assertEqual(len(output), 1)
        self.assertEqual(output[0]["invoice_date_key"], 20261108)
        self.assertEqual(output[0]["gross_amount"], 200)
        self.assertEqual(output[0]["cost_amount"], 60)
        self.assertEqual(output[0]["margin_amount"], 130)

    def test_missing_invoice_fails_instead_of_silently_dropping_line(self):
        with self.assertRaisesRegex(ValueError, "missing from invoices"):
            mart._build(
                "fct_invoice_lines",
                "2026-11-08",
                {"invoices": [], "invoice_items": [{"invoice_id": "404"}]},
            )

    def test_payment_uses_invoice_business_key_and_inline_method(self):
        rows = mart._build(
            "fct_payments",
            "2026-11-08",
            {
                "invoices": [{"invoice_id": "1", "customer_id": "3", "branch_id": "2"}],
                "payments": [
                    {
                        "invoice_id": "1",
                        "paid_at": "2026-11-08T10:00:00+07:00",
                        "payment_method": "cash",
                        "status": "paid",
                        "amount": "190",
                    }
                ],
            },
        )
        self.assertEqual(rows[0]["invoice_id"], 1)
        self.assertEqual(rows[0]["payment_method"], "CASH")
        self.assertEqual(mart.CONFLICT_KEYS["fct_payments"], "invoice_id")
        self.assertNotIn("dim_payment_method", mart.SOURCES)

    def test_upsert_sends_conflict_key_without_real_request(self):
        response = Mock(status_code=201)
        with (
            patch.object(mart.settings, "supabase_url", "https://example.supabase.co"),
            patch.object(mart.settings, "supabase_service_role_key", "test-only-not-a-real-key"),
            patch.object(mart.requests, "post", return_value=response) as post,
        ):
            mart._upsert("fct_payments", [{"invoice_id": 1}])
        self.assertEqual(post.call_args.kwargs["params"]["on_conflict"], "invoice_id")
        self.assertEqual(post.call_args.kwargs["timeout"], 30)

    def test_valid_stg_is_written_read_back_and_audited(self):
        self.stg_source("branches")
        result = self.run_mart()
        self.assertEqual(result["reconciliation_status"], "PASSED")
        self.assertEqual(result["loaded_rows"], 1)
        report = json.loads(self.dwh.read_text("load_date=2026-11-08/dim_branch.reconciliation.json"))
        self.assertEqual(report["expected_rows"], report["actual_rows"])
        self.assertEqual(report["destination"], "local")

    def test_wrong_header_is_rejected_before_any_dwh_write(self):
        self.stg.write_text("load_date=2026-11-08/branches.csv", "wrong\n1\n")
        with self.assertRaisesRegex(ValueError, "Schema mismatch"):
            self.run_mart()
        self.assertFalse(self.dwh.exists("load_date=2026-11-08/dim_branch.csv"))

    def test_wrong_type_required_length_and_duplicate_pk_are_rejected(self):
        for change in ({"branch_id": "1.5"}, {"name": ""}, {"name": "x" * 151}):
            self.stg_source("branches", [{**valid_row("branches"), **change}])
            with self.assertRaisesRegex(ValueError, "Schema validation failed"):
                self.run_mart()
        self.stg_source("branches", [valid_row("branches"), valid_row("branches")])
        with self.assertRaisesRegex(ValueError, "PRIMARY_KEY:DUPLICATE"):
            self.run_mart()

    def test_partition_metadata_must_match_requested_date(self):
        self.stg_source("branches", metadata={"_load_date": "2026-11-07"})
        with self.assertRaisesRegex(ValueError, "metadata mismatch"):
            self.run_mart()

    def test_empty_stg_fails_before_write(self):
        self.stg_source("branches", [])
        with self.assertRaisesRegex(ValueError, "contains no data"):
            self.run_mart()

    def test_readback_missing_rows_fails(self):
        self.stg_source("branches")
        original = self.dwh.read_text
        with patch.object(self.dwh, "read_text", side_effect=lambda path: original(path).splitlines()[0] + "\n"):
            with self.assertRaisesRegex(ValueError, "row count mismatch"):
                self.run_mart()

    def test_same_count_different_content_fails_without_pii_in_error(self):
        self.stg_source("branches")
        original = self.dwh.read_text
        with patch.object(self.dwh, "read_text", side_effect=lambda path: original(path).replace("sample", "other")):
            with self.assertRaisesRegex(ValueError, "content/business-key mismatch") as error:
                self.run_mart()
        self.assertNotIn("sample", str(error.exception))
        self.assertNotIn("other", str(error.exception))

    def test_payments_readback_compares_exact_financial_control_total(self):
        self.stg_source("invoices")
        self.stg_source("payments", [{**valid_row("payments"), "amount": "0.10"}])
        result = self.run_mart("fct_payments")
        self.assertEqual(result["loaded_rows"], 1)
        report = json.loads(self.dwh.read_text("load_date=2026-11-08/fct_payments.reconciliation.json"))
        self.assertEqual(report["expected_totals"], {"paid_amount": "0.10"})
        self.assertEqual(report["expected_totals"], report["actual_totals"])
        with patch.object(mart, "_totals", return_value={"paid_amount": "0.11"}):
            with self.assertRaisesRegex(ValueError, "Financial reconciliation failed"):
                self.run_mart("fct_payments")

    def test_persisted_payment_money_change_fails_readback_not_just_transform(self):
        self.stg_source("invoices")
        self.stg_source("payments", [{**valid_row("payments"), "amount": "12.34"}])
        original = self.dwh.read_text
        with patch.object(self.dwh, "read_text", side_effect=lambda path: original(path).replace("12.34", "12.35")):
            with self.assertRaisesRegex(ValueError, "Financial reconciliation failed"):
                self.run_mart("fct_payments")

    def test_supabase_accepted_write_but_missing_readback_is_failed(self):
        self.stg_source("branches")
        with patch.object(mart.settings, "dwh_destination", "supabase"), patch.object(mart.settings, "supabase_url", "https://example.supabase.co"), patch.object(mart.settings, "supabase_service_role_key", "test-only"), patch.object(mart, "_upsert"), patch.object(mart, "_read_supabase", return_value=[]):
            with self.assertRaisesRegex(ValueError, "row count mismatch"):
                self.run_mart()

    def test_negative_visit_duration_fails_output_contract(self):
        self.stg_source("pets")
        self.stg_source("visits", [{**valid_row("visits"), "triaged_at":"2026-11-08T08:00:00+07:00"}])
        with self.assertRaisesRegex(ValueError, "wait_triage_minutes:BELOW_MIN"):
            self.run_mart("fct_visits")

    def test_invoice_detail_formula_mismatch_is_rejected(self):
        self.stg_source("invoices")
        self.stg_source("invoice_items")  # 10 × 10 − 10 != 10
        with self.assertRaisesRegex(ValueError, "quantity × unit_price"):
            self.run_mart("fct_invoice_lines")
        self.assertFalse(self.dwh.exists("load_date=2026-11-08/fct_invoice_lines.csv"))

    def test_duplicate_payments_per_invoice_fail_output_grain(self):
        self.stg_source("invoices")
        self.stg_source("payments", [valid_row("payments"), {**valid_row("payments"), "payment_id": "2"}])
        with self.assertRaisesRegex(ValueError, "PRIMARY_KEY:DUPLICATE"):
            self.run_mart("fct_payments")

    def test_drive_destination_never_posts_even_with_supabase_credentials(self):
        self.stg_source("branches")
        with patch.object(mart.settings, "dwh_destination", "drive"), patch.object(mart.requests, "post") as post:
            self.run_mart()
        post.assert_not_called()

    def test_supabase_missing_credentials_is_not_a_local_success(self):
        self.stg_source("branches")
        with patch.object(mart.settings, "dwh_destination", "supabase"), patch.object(mart.settings, "supabase_url", ""):
            with self.assertRaisesRegex(ValueError, "credentials are not configured"):
                self.run_mart()

    def test_output_schema_rejects_invalid_foreign_key_and_negative_duration(self):
        self.stg_source("pets")
        self.stg_source("visits", [{**valid_row("visits"), "pet_id": "404"}])
        with self.assertRaisesRegex(ValueError, "owner_customer_key:REQUIRED"):
            self.run_mart("fct_visits")

    def test_numeric_readback_normalizes_decimal_serialization(self):
        one = mart._build("fct_payments", "2026-11-08", {"invoices": [{"invoice_id":"1","customer_id":"1","branch_id":"1"}],
                          "payments": [{"invoice_id":"1","paid_at":"2026-11-08","amount":"10","payment_method":"cash","status":"paid"}]})
        other = [{**one[0], "paid_amount": "10.00"}]
        self.assertEqual(mart._content_hash("fct_payments", one), mart._content_hash("fct_payments", other))

    def test_supabase_readback_is_scoped_to_business_keys(self):
        response = Mock(status_code=200)
        response.json.return_value = [{"invoice_id": 1, "paid_amount": 10}]
        with patch.object(mart.requests, "get", return_value=response) as get:
            result = mart._read_supabase("fct_payments", [{"invoice_id": 1}])
        self.assertEqual(len(result), 1)
        self.assertEqual(get.call_args.kwargs["params"]["or"], "(and(invoice_id.eq.1))")
        self.assertEqual(get.call_args.kwargs["timeout"], 30)

    def test_repeated_date_overwrites_file_instead_of_appending(self):
        self.stg_source("branches")
        self.run_mart()
        self.stg_source("branches", [{**valid_row("branches"), "name": "Updated"}])
        result = self.run_mart()
        self.assertEqual(result["loaded_rows"], 1)
        actual = list(csv.DictReader(io.StringIO(self.dwh.read_text("load_date=2026-11-08/dim_branch.csv"))))
        self.assertEqual(len(actual), 1)
        self.assertEqual(actual[0]["branch_name"], "Updated")


if __name__ == "__main__":
    unittest.main()
