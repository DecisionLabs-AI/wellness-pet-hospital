"""Regression coverage for the 18 source data contracts."""

import unittest

from app.pipeline.registry import RAW_ENTITIES
from app.pipeline.schema import entity_schema, registry, validate_header, validate_rows
from support import valid_row


class SchemaTests(unittest.TestCase):
    def test_every_raw_entity_has_a_contract(self):
        self.assertEqual(set(RAW_ENTITIES), set(registry()))
        for entity in RAW_ENTITIES:
            with self.subTest(entity=entity):
                contract = entity_schema(entity)
                self.assertTrue(contract["primary_key"])
                validate_header(entity, list(contract["columns"]))
                good, bad = validate_rows(entity, [valid_row(entity)])
                self.assertEqual(len(good), 1)
                self.assertEqual(bad, [])

    def test_missing_nullable_header_is_still_rejected(self):
        columns = list(entity_schema("customers")["columns"])
        columns.remove("address_line2")
        with self.assertRaisesRegex(ValueError, "missing=.*address_line2"):
            validate_header("customers", columns)

    def test_extra_column_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unexpected=.*brought_by_name"):
            validate_header(
                "visits", list(entity_schema("visits")["columns"]) + ["brought_by_name"]
            )

    def test_reordered_and_duplicate_headers_are_rejected(self):
        columns = list(entity_schema("species")["columns"])
        with self.assertRaisesRegex(ValueError, "column_order"):
            validate_header("species", list(reversed(columns)))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            validate_header("species", columns + ["name"])

    def test_required_type_length_and_duplicate_primary_key(self):
        first = valid_row("species")
        bad = {**first, "species_id": "not-an-int", "name": "", "species_code": "x" * 31}
        valid, invalid = validate_rows("species", [first, dict(first), bad])
        self.assertEqual(len(valid), 1)
        self.assertEqual(len(invalid), 2)
        self.assertIn("PRIMARY_KEY:DUPLICATE_IN_FILE", invalid[0]["_error_codes"])
        self.assertIn("species_id:INVALID_INTEGER", invalid[1]["_error_codes"])
        self.assertIn("name:REQUIRED", invalid[1]["_error_codes"])
        self.assertIn("species_code:MAX_LENGTH", invalid[1]["_error_codes"])

    def test_conservative_normalization(self):
        source = {
            **valid_row("species"),
            "species_id": " 001 ",
            "name": " Dog ",
            "is_active": "YES",
        }
        valid, invalid = validate_rows("species", [source])
        self.assertEqual(invalid, [])
        self.assertEqual(valid[0]["species_id"], "1")
        self.assertEqual(valid[0]["name"], "Dog")
        self.assertEqual(valid[0]["is_active"], "true")


if __name__ == "__main__":
    unittest.main()
