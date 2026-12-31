"""Read-only database backends with live schema introspection and EXPLAIN cost checks.

Supports:
- MySQL 8.0+ via mysql-connector-python (INFORMATION_SCHEMA, MAX_EXECUTION_TIME, EXPLAIN)
- SQLite 3.x read-only URI mirror for zero-setup local execution, CI, and notebook demos
"""

from __future__ import annotations

import sqlite3
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from queryguard.config import Settings
from queryguard.models import ColumnInfo, ForeignKeyEdge, SchemaCatalog, TableInfo


class DatabaseBackend(ABC):
    dialect: str

    @abstractmethod
    def introspect(self, sample_cardinality_limit: int = 12) -> SchemaCatalog:
        """Read tables, columns, PKs, FKs, row estimates, and low-cardinality samples."""

    @abstractmethod
    def explain_row_estimate(self, sql: str) -> int | None:
        """Return planner row-scan estimate without running the full query."""

    @abstractmethod
    def execute_readonly(self, sql: str, timeout_ms: int = 5000) -> tuple[list[str], list[dict[str, Any]], float]:
        """Execute a validated read-only SELECT query and return (columns, rows, elapsed_ms)."""

    @abstractmethod
    def sample_column_values(self, table: str, column: str, limit: int = 10) -> list[str]:
        """Fetch distinct non-null sample values for repair feedback."""


class SQLiteBackend(DatabaseBackend):
    dialect = "sqlite"

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path).resolve()
        if not self.db_path.exists():
            raise FileNotFoundError(
                f"SQLite database not found at {self.db_path}. "
                "Run `python data/seed.py --backend sqlite` first."
            )

    def _connect_readonly(self) -> sqlite3.Connection:
        uri = f"file:{self.db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        return conn

    def introspect(self, sample_cardinality_limit: int = 12) -> SchemaCatalog:
        conn = self._connect_readonly()
        try:
            tables: dict[str, TableInfo] = {}
            fks: list[ForeignKeyEdge] = []

            table_rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()

            for row in table_rows:
                tname = row["name"]
                tkey = tname.lower()
                count = int(conn.execute(f'SELECT COUNT(*) FROM "{tname}"').fetchone()[0])

                col_rows = conn.execute(f'PRAGMA table_info("{tname}")').fetchall()
                columns: list[ColumnInfo] = []
                for cr in col_rows:
                    cname = cr["name"]
                    ctype = (cr["type"] or "TEXT").upper()
                    samples: list[str] = []
                    if ctype in ("TEXT", "VARCHAR") and not any(
                        tok in cname.lower() for tok in ("email", "name", "date", "sku", "created")
                    ):
                        samples = self._sample_values_on_conn(conn, tname, cname, sample_cardinality_limit)

                    columns.append(
                        ColumnInfo(
                            name=cname,
                            data_type=ctype,
                            nullable=(cr["notnull"] == 0),
                            is_primary_key=(cr["pk"] > 0),
                            sample_values=samples,
                        )
                    )

                fk_rows = conn.execute(f'PRAGMA foreign_key_list("{tname}")').fetchall()
                for fr in fk_rows:
                    fks.append(
                        ForeignKeyEdge(
                            source_table=tkey,
                            source_column=fr["from"],
                            target_table=fr["table"].lower(),
                            target_column=fr["to"],
                        )
                    )

                tables[tkey] = TableInfo(
                    name=tkey,
                    row_count_estimate=count,
                    columns=columns,
                )

            return SchemaCatalog(
                dialect="sqlite",
                database=self.db_path.name,
                tables=tables,
                foreign_keys=fks,
            )
        finally:
            conn.close()

    def _sample_values_on_conn(
        self, conn: sqlite3.Connection, table: str, column: str, limit: int
    ) -> list[str]:
        rows = conn.execute(
            f'SELECT DISTINCT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL LIMIT ?',
            (limit + 1,),
        ).fetchall()
        if len(rows) > limit:
            return []
        return [str(r[0]) for r in rows]

    def sample_column_values(self, table: str, column: str, limit: int = 10) -> list[str]:
        conn = self._connect_readonly()
        try:
            return self._sample_values_on_conn(conn, table, column, limit)
        finally:
            conn.close()

    def explain_row_estimate(self, sql: str) -> int | None:
        conn = self._connect_readonly()
        try:
            plan_rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
            # SQLite doesn't output exact row counts in EXPLAIN QUERY PLAN; estimate from
            # referenced table sizes when a full SCAN occurs without index lookup.
            total_est = 0
            table_counts: dict[str, int] = {}
            for pr in plan_rows:
                detail = str(pr["detail"])
                upper = detail.upper()
                if "SCAN " in upper:
                    tokens = detail.split()
                    idx = [t.upper() for t in tokens].index("SCAN")
                    if idx + 1 < len(tokens):
                        tbl = tokens[idx + 1].strip('"`[]').lower()
                        if tbl not in ("subquery", "constant"):
                            if tbl not in table_counts:
                                try:
                                    table_counts[tbl] = int(
                                        conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
                                    )
                                except sqlite3.Error:
                                    table_counts[tbl] = 0
                            total_est += table_counts[tbl]
                elif "SEARCH " in upper:
                    total_est += 200  # heuristic for indexed lookup
            return total_est or None
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    def execute_readonly(
        self, sql: str, timeout_ms: int = 5000
    ) -> tuple[list[str], list[dict[str, Any]], float]:
        conn = self._connect_readonly()
        deadline = time.monotonic() + (timeout_ms / 1000.0)

        def _check_timeout() -> int:
            return 1 if time.monotonic() > deadline else 0

        conn.set_progress_handler(_check_timeout, 10_000)
        start = time.perf_counter()
        try:
            cur = conn.execute(sql)
            cols = [desc[0] for desc in cur.description] if cur.description else []
            raw_rows = cur.fetchall()
            rows = [dict(zip(cols, r)) for r in raw_rows]
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return cols, rows, elapsed_ms
        finally:
            conn.close()


class MySQLBackend(DatabaseBackend):
    dialect = "mysql"

    def __init__(self, settings: Settings):
        self.settings = settings

    def _connect(self):
        import mysql.connector

        return mysql.connector.connect(
            host=self.settings.mysql_host,
            port=self.settings.mysql_port,
            user=self.settings.mysql_user,
            password=self.settings.mysql_password,
            database=self.settings.mysql_database,
            connection_timeout=5,
        )

    def introspect(self, sample_cardinality_limit: int = 12) -> SchemaCatalog:
        conn = self._connect()
        cur = conn.cursor(dictionary=True)
        try:
            db = self.settings.mysql_database
            cur.execute(
                """
                SELECT TABLE_NAME, TABLE_COMMENT, TABLE_ROWS
                FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE'
                ORDER BY TABLE_NAME
                """,
                (db,),
            )
            table_meta = cur.fetchall()

            cur.execute(
                """
                SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY, COLUMN_COMMENT
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = %s
                ORDER BY TABLE_NAME, ORDINAL_POSITION
                """,
                (db,),
            )
            col_meta = cur.fetchall()

            cur.execute(
                """
                SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
                FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE
                WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL
                """,
                (db,),
            )
            fk_meta = cur.fetchall()

            cols_by_table: dict[str, list[ColumnInfo]] = {}
            for row in col_meta:
                tkey = row["TABLE_NAME"].lower()
                col_type = row["COLUMN_TYPE"] or row["DATA_TYPE"]
                samples: list[str] = []
                if col_type.lower().startswith("enum("):
                    inner = col_type[5:-1]
                    samples = [v.strip().strip("'") for v in inner.split(",")]
                cols_by_table.setdefault(tkey, []).append(
                    ColumnInfo(
                        name=row["COLUMN_NAME"],
                        data_type=row["DATA_TYPE"].upper(),
                        nullable=(row["IS_NULLABLE"] == "YES"),
                        is_primary_key=(row["COLUMN_KEY"] == "PRI"),
                        comment=row["COLUMN_COMMENT"] or "",
                        sample_values=samples[:sample_cardinality_limit],
                    )
                )

            tables = {
                row["TABLE_NAME"].lower(): TableInfo(
                    name=row["TABLE_NAME"].lower(),
                    comment=row["TABLE_COMMENT"] or "",
                    row_count_estimate=int(row["TABLE_ROWS"] or 0),
                    columns=cols_by_table.get(row["TABLE_NAME"].lower(), []),
                )
                for row in table_meta
            }

            fks = [
                ForeignKeyEdge(
                    source_table=row["TABLE_NAME"].lower(),
                    source_column=row["COLUMN_NAME"],
                    target_table=row["REFERENCED_TABLE_NAME"].lower(),
                    target_column=row["REFERENCED_COLUMN_NAME"],
                )
                for row in fk_meta
            ]

            return SchemaCatalog(
                dialect="mysql",
                database=db,
                tables=tables,
                foreign_keys=fks,
            )
        finally:
            cur.close()
            conn.close()

    def sample_column_values(self, table: str, column: str, limit: int = 10) -> list[str]:
        conn = self._connect()
        cur = conn.cursor()
        try:
            cur.execute(
                f"SELECT DISTINCT `{column}` FROM `{table}` WHERE `{column}` IS NOT NULL LIMIT %s",
                (limit,),
            )
            return [str(r[0]) for r in cur.fetchall()]
        finally:
            cur.close()
            conn.close()

    def explain_row_estimate(self, sql: str) -> int | None:
        conn = self._connect()
        cur = conn.cursor(dictionary=True)
        try:
            cur.execute(f"EXPLAIN {sql}")
            rows = cur.fetchall()
            # Product of join estimates gives worst-case scan amplification heuristic
            total = 0
            for r in rows:
                est = int(r.get("rows") or 0)
                if str(r.get("type", "")).upper() == "ALL":
                    total += est
                else:
                    total += min(est, 500)
            return total or None
        except Exception:
            return None
        finally:
            cur.close()
            conn.close()

    def execute_readonly(
        self, sql: str, timeout_ms: int = 5000
    ) -> tuple[list[str], list[dict[str, Any]], float]:
        conn = self._connect()
        cur = conn.cursor(dictionary=True)
        start = time.perf_counter()
        try:
            cur.execute(f"SET SESSION MAX_EXECUTION_TIME = {int(timeout_ms)}")
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(sql)
            raw_rows = cur.fetchall()
            cols = [desc[0] for desc in cur.description] if cur.description else []
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return cols, raw_rows, elapsed_ms
        finally:
            cur.close()
            conn.close()


def create_backend(settings: Settings) -> DatabaseBackend:
    if settings.db_backend == "mysql":
        return MySQLBackend(settings)
    return SQLiteBackend(settings.sqlite_path)
