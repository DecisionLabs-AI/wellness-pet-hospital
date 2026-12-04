"""Small-demo cumulative CSV mart: rebuild from STG, latest partition wins by key.

This deliberately rebuilds the bounded history, rather than appending files.
It handles corrections/deletions inside an old partition and out-of-order reruns.
It is not database CDC, full SCD2, or a nine-table atomic transaction.
"""

import csv
import io
import json
from decimal import Decimal


class CurrentDwh:
    def __init__(self, stg_store, dwh_store, load_date):
        self.stg = stg_store
        self.dwh = dwh_store
        self.load_date = load_date
        self._available = None
        self.cache = {}

    @property
    def available(self):
        if self._available is None:
            self._available = self.stg.list_partitions()
        return self._available

    def sources(self, dates, names):
        from .tasks import stg_to_dwh as loader

        if self.load_date not in self.available:
            raise FileNotFoundError(f"Missing STG partition: load_date={self.load_date}")
        missing = [(day, name) for day in dates for name in names if (day, name) not in self.cache]
        paths = [f"load_date={day}/{name}.csv" for day, name in missing]
        texts = self.stg.read_many(paths) if paths else {}
        for day, name in missing:
            path = f"load_date={day}/{name}.csv"
            self.cache[(day, name)] = loader._read(self.stg, day, name, source_text=texts[path])
        return {day: {name: self.cache[(day, name)] for name in names} for day in dates}

    def prepare(self, task):
        """Validate the entire proposed table before writing current or daily output."""
        from .tasks import stg_to_dwh as loader

        report_path = f"current/{task}.reconciliation.json"
        previous = json.loads(self.dwh.read_text(report_path)) if self.dwh.exists(report_path) else {}
        old_dates = previous.get("source_dates", [])
        if any(day not in self.available for day in old_dates):
            raise ValueError(f"Previously included STG partition is missing for {task}; current unchanged")
        cutoff = max([self.load_date, *old_dates])
        dates = [day for day in self.available if day <= cutoff]
        sources = self.sources(dates, loader.SOURCES[task])
        columns = loader.CONFLICT_KEYS[task].split(",")
        merged, controls, identities = {}, {}, {}
        input_rows = output_rows = 0
        for day in dates:
            source = sources[day]
            _check_identities(source, day, identities)
            rows = loader._build(task, day, source)
            loader._validate_output(task, rows)
            expected = loader._source_totals(task, source)
            loader._compare_totals(expected, loader._totals(task, rows))
            primary = source[loader.SOURCES[task][0]]
            if task != "dim_date" and len(rows) != len(primary):
                raise ValueError(f"Historical row count mismatch for {task}, load_date={day}")
            input_rows += len(primary)
            output_rows += len(rows)
            for row in rows:
                key = tuple(str(row[name]) for name in columns)
                if task == "dim_pet" and key in merged:
                    row = dict(row)
                    for field, select in (("first_visit_date", min), ("last_visit_date", max)):
                        values = [v for v in (merged[key][field], row[field]) if v]
                        row[field] = select(values) if values else None
                merged[key] = row
            # Source-derived monetary controls use the same winning business key,
            # not sums of repeated daily snapshots or older versions of a row.
            if task in {"fct_invoice_lines", "fct_payments"}:
                entity = "invoice_items" if task == "fct_invoice_lines" else "payments"
                for record in source[entity]:
                    key = tuple(str(record[name]) for name in columns)
                    controls[key] = loader._source_totals(task, {entity: [record]})
        rows = [merged[key] for key in sorted(merged)]
        if task == "dim_pet":
            for row in rows:
                row["age_range"] = loader._age_range(row["birth_date"], cutoff)
        loader._validate_output(task, rows)
        expected_totals = {}
        if controls:
            if set(controls) != set(merged):
                raise ValueError(f"Source/control business keys do not match current rows for {task}")
            for field in next(iter(controls.values())):
                expected_totals[field] = str(sum((Decimal(value[field]) for value in controls.values()), Decimal("0.00")))
        loader._compare_totals(expected_totals, loader._totals(task, rows))
        return {"rows": rows, "source_dates": dates, "as_of_date": cutoff,
                "input_rows": input_rows, "observed_output_rows": output_rows,
                "replaced_key_observations": output_rows - len(rows),
                "expected_totals": expected_totals}

    def publish(self, task, proposal, run_id, step):
        from .tasks import stg_to_dwh as loader
        from contextlib import nullcontext

        rows = proposal["rows"]
        path = f"current/{task}.csv"
        with step("WRITE_CURRENT") if step else nullcontext({}) as counts:
            target = self.dwh.write_text(path, loader._to_csv(rows))
            counts.update(source_partitions=len(proposal["source_dates"]), expected_rows=len(rows))
        with step("READ_BACK_CURRENT") if step else nullcontext({}) as counts:
            reader = csv.DictReader(io.StringIO(self.dwh.read_text(path), newline=""))
            loader._check_columns(task, reader.fieldnames or [], loader._dwh_schemas()[task])
            actual = list(reader)
            counts.update(expected_rows=len(rows), actual_rows=len(actual))
        with step("RECONCILE_CURRENT") if step else nullcontext({}) as counts:
            actual_totals = loader._totals(task, actual)
            counts.update(input_rows=proposal["input_rows"], expected_rows=len(rows),
                          actual_rows=len(actual), expected_totals=proposal["expected_totals"],
                          actual_totals=actual_totals,
                          replaced_key_observations=proposal["replaced_key_observations"])
            loader._validate_output(task, actual)
            if len(actual) != len(rows):
                raise ValueError(f"Current DWH readback row count mismatch for {task}")
            loader._compare_totals(proposal["expected_totals"], actual_totals)
            if loader._content_hash(task, rows) != loader._content_hash(task, actual):
                raise ValueError(f"Current DWH readback content/business-key mismatch for {task}")
            counts["reconciliation_status"] = "PASSED"
        report = {key: value for key, value in proposal.items() if key != "rows"}
        report.update(table=task, run_id=run_id, business_key=loader.CONFLICT_KEYS[task],
                      expected_rows=len(rows), actual_rows=len(actual), actual_totals=actual_totals,
                      verified_at=loader._now(), verified_content_sha256=loader._content_hash(task, actual),
                      reconciliation_status="PASSED", load_strategy="rebuild_then_latest_partition_wins")
        with step("WRITE_CURRENT_REPORT") if step else nullcontext({}):
            self.dwh.write_text(f"current/{task}.reconciliation.json", json.dumps(report, indent=2), mime_type="application/json")
        return {"source_rows": proposal["input_rows"], "loaded_rows": len(actual),
                "target_path": target, "checksum": report["verified_content_sha256"],
                "message": f"Current DWH verified: {len(actual)} unique rows across {len(proposal['source_dates'])} STG partitions through {proposal['as_of_date']}; financial controls match"}


def _check_identities(sources, day, seen):
    # Flag reused transaction identifiers, not normal master-data attribute updates.
    rules = {"visits": ("visit_id", ("pet_id", "check_in_at")),
             "invoices": ("invoice_id", ("invoice_no",)),
             "invoice_items": ("invoice_item_id", ("invoice_id",)),
             "payments": ("payment_id", ("invoice_id",))}
    for entity, (key_column, fields) in rules.items():
        for row in sources.get(entity, []):
            key = (entity, str(row[key_column]))
            identity = tuple(str(row.get(field, ""))[:10] if field == "check_in_at"
                             else str(row.get(field, "")) for field in fields)
            if key in seen and seen[key][0] != identity:
                raise ValueError(f"Transaction key collision in {entity}.{key_column} between load_date={seen[key][1]} and {day}; fix source IDs before consolidation")
            seen[key] = (identity, day)
