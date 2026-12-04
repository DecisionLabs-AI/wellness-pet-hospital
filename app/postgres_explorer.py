"""Bounded PostgreSQL Explorer: SELECT-only role + READ ONLY + AST allowlist.

Writer/admin credentials are never used for user-entered SQL.
"""
import json
import time
from datetime import date, datetime
from decimal import Decimal

from .pipeline.postgres_dwh import PostgresWarehouse, PostgresWarehouseError, connect, contracts, q, schema_name
from .pipeline.registry import MART_TASKS
from .sql_explorer import ExplorerError, MAX_ROWS, MAX_SQL_LENGTH, MAX_RESULT_BYTES, MAX_CELL_LENGTH, TIMEOUT_SECONDS

FUNCTIONS = frozenset("count sum avg min max abs round ceil ceiling floor coalesce nullif lower upper length concat concat_ws date_trunc extract date_part to_char row_number rank dense_rank lag lead first_value last_value ntile percent_rank cume_dist greatest least substring trim ltrim rtrim replace".split())


def validate_sql(text):
    from pglast import parse_sql, ast
    from pglast.visitors import Visitor
    from pglast.stream import RawStream
    if not text.strip() or len(text) > MAX_SQL_LENGTH:
        raise ExplorerError("Enter one SELECT / WITH query within the SQL length limit")
    try:
        statements = parse_sql(text)
    except Exception:
        raise ExplorerError("Invalid PostgreSQL SELECT syntax") from None
    if len(statements) != 1 or not isinstance(statements[0].stmt, ast.SelectStmt):
        raise ExplorerError("Read-only access: one SELECT / WITH query only")
    ctes = set()

    class Collect(Visitor):
        def visit_CommonTableExpr(self, ancestors, node):
            ctes.add(node.ctename)

    class Check(Visitor):
        def visit(self, ancestors, node):
            if type(node).__name__.endswith("Stmt") and not isinstance(node, (ast.SelectStmt, ast.RawStmt)):
                raise ExplorerError("Data-modifying statements and CTEs are not allowed")

        def visit_SelectStmt(self, ancestors, node):
            if node.intoClause or node.lockingClause:
                raise ExplorerError("SELECT INTO and row locking are not allowed")

        def visit_RangeVar(self, ancestors, node):
            if node.catalogname or (node.schemaname and node.schemaname != schema_name()):
                raise ExplorerError("Read only the listed warehouse Dimensions and Facts")
            if node.relname not in MART_TASKS and not (not node.schemaname and node.relname in ctes):
                raise ExplorerError("Internal tables and other schemas are not available")

        def visit_FuncCall(self, ancestors, node):
            names = [part.sval for part in node.funcname]
            if names[-1].lower() not in FUNCTIONS or (len(names) > 1 and names[:-1] != ["pg_catalog"]):
                raise ExplorerError("This SQL function is not in the read-only Explorer allowlist")

        def visit_A_Expr(self, ancestors, node):
            if node.name and len(node.name) > 1:
                raise ExplorerError("Custom qualified SQL operators are not allowed")

        def visit_TypeName(self, ancestors, node):
            names = [part.sval for part in node.names or ()]
            allowed = {"text", "varchar", "bpchar", "int2", "int4", "int8", "numeric", "float4", "float8", "bool", "date", "timestamp", "timestamptz", "interval"}
            if names and (names[-1] not in allowed or (len(names) > 1 and names[:-1] != ["pg_catalog"])):
                raise ExplorerError("Only built-in scalar SQL casts are available")

    Collect()(statements)
    Check()(statements)
    return RawStream()(statements[0].stmt)


def check_reader(conn, warehouse):
    flags = conn.execute("SELECT rolsuper,rolcreaterole,rolcreatedb,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
    if any(flags.values()):
        raise ExplorerError("SQL Explorer requires a dedicated non-admin, SELECT-only PostgreSQL login", 503)
    inherited = conn.execute("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls) AND pg_has_role(current_user,oid,'MEMBER')) AS elevated").fetchone()["elevated"]
    if inherited:
        raise ExplorerError("SQL Explorer login must not belong to an administrative role", 503)
    for table in MART_TASKS:
        writable = conn.execute("SELECT has_table_privilege(current_user,%s,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') AS writable", (warehouse.table(table),)).fetchone()["writable"]
        if writable:
            raise ExplorerError("SQL Explorer login has write privileges; configure a separate SELECT-only login", 503)


def catalog():
    warehouse = PostgresWarehouse()
    try:
        with connect(readonly=True, reader=True) as conn:
            check_reader(conn, warehouse)
            tables = []
            for table in MART_TASKS:
                info = conn.execute("SELECT column_name,udt_name,is_nullable FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position", (warehouse.schema, table)).fetchall()
                primary = set(contracts()[table]["primary_key"])
                columns = [{"name": r["column_name"], "type": r["udt_name"], "nullable": r["is_nullable"] == "YES", "primary_key": r["column_name"] in primary} for r in info]
                count = conn.execute(f"SELECT count(*) AS n FROM {warehouse.table(table)}").fetchone()["n"]
                tables.append({"name": table, "kind": "Dimension" if table.startswith("dim_") else "Fact", "columns": columns, "row_count": count})
        return {"database": "PostgreSQL · " + warehouse.schema, "read_only": True, "tables": tables, "max_rows": MAX_ROWS, "timeout_seconds": TIMEOUT_SECONDS}
    except PostgresWarehouseError as exc:
        raise ExplorerError(str(exc), 503) from None


def query(text, max_rows=100):
    if not 1 <= max_rows <= MAX_ROWS:
        raise ExplorerError("Row limit must be between 1 and 500")
    statement = validate_sql(text)
    warehouse = PostgresWarehouse()
    start = time.perf_counter()
    try:
        with connect(readonly=True, reader=True) as conn:
            check_reader(conn, warehouse)
            conn.execute(f"SET LOCAL search_path TO pg_catalog,{q(warehouse.schema)}")
            conn.execute("SET LOCAL statement_timeout = '3s'")
            conn.execute("SET LOCAL lock_timeout = '500ms'")
            from psycopg.rows import tuple_row
            cursor = conn.cursor(row_factory=tuple_row)
            cursor.execute(f"SELECT * FROM ({statement}) AS wph_result LIMIT %s", (max_rows + 1,))
            columns = [field.name for field in cursor.description]
            records = cursor.fetchmany(max_rows + 1)
            truncated = len(records) > max_rows
            output, size, cells_truncated = [], 0, False
            for record in records[:max_rows]:
                values = []
                for value in record:
                    if isinstance(value, (date, datetime)):
                        value = value.isoformat()
                    if isinstance(value, Decimal):
                        value = format(value, "f")
                    if isinstance(value, bytes):
                        value = f"[BLOB: {len(value)} bytes]"
                    if isinstance(value, str) and len(value) > MAX_CELL_LENGTH:
                        value, cells_truncated = value[:MAX_CELL_LENGTH] + "…", True
                    values.append(value)
                size += len(json.dumps(values, ensure_ascii=False).encode())
                if size > MAX_RESULT_BYTES:
                    truncated = True
                    break
                output.append(values)
            return {"columns": columns, "rows": output, "returned_rows": len(output), "truncated": truncated,
                    "cells_truncated": cells_truncated, "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
                    "max_rows": max_rows, "read_only": True}
    except PostgresWarehouseError as exc:
        raise ExplorerError(str(exc), 408 if "57014" in str(exc) else 400) from None


def reader_grants_sql(role):
    import re
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise ValueError("Invalid reader role name")
    warehouse = PostgresWarehouse()
    return f"GRANT USAGE ON SCHEMA {q(warehouse.schema)} TO {q(role)};\nGRANT SELECT ON " + ",".join(warehouse.table(t) for t in MART_TASKS) + f" TO {q(role)};\n"
