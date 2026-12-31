"""Token- and clause-level SQL safety, dialect, and schema validator.

Defends against the real failure modes of naive regex-based SQL filters:
1. Conditional MySQL execution comments (/*!50000 DROP TABLE ... */)
2. Stacked multi-statement injection (SELECT 1; DROP TABLE orders)
3. DML/DDL, file I/O (INTO OUTFILE / LOAD_FILE), DoS functions (SLEEP / BENCHMARK)
4. System schema probing (INFORMATION_SCHEMA, MYSQL.*, PERFORMANCE_SCHEMA)
5. Hallucinated tables and columns — while correctly resolving CTE names,
   table aliases, and SELECT output aliases so valid queries aren't falsely rejected
6. Unbounded queries (auto-injects/caps LIMIT <= max_rows) and SELECT * on tables
7. Implicit Cartesian comma-joins and CROSS JOINs
8. Strict MySQL ONLY_FULL_GROUP_BY violations on non-aggregated projections
"""

from __future__ import annotations

import re

import sqlparse
from sqlparse.sql import Identifier, IdentifierList, Parenthesis, Token
from sqlparse.tokens import Comment, DML, Keyword

from queryguard.models import GuardResult, GuardViolation, SchemaCatalog

_CONDITIONAL_COMMENT_RE = re.compile(r"/\*!")
_DANGEROUS_KEYWORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE",
    "REPLACE", "GRANT", "REVOKE", "CALL", "EXEC", "EXECUTE", "SET",
    "HANDLER", "LOCK", "UNLOCK", "RENAME", "MERGE", "LOAD", "PREPARE",
    "DEALLOCATE", "DO", "FLUSH", "RESET", "KILL", "SHUTDOWN", "SHOW",
    "DESCRIBE", "USE",
}
_FORBIDDEN_FUNCTIONS = {
    "SLEEP", "BENCHMARK", "LOAD_FILE", "GET_LOCK", "RELEASE_LOCK",
    "SYS_EXEC", "SYS_EVAL", "PG_SLEEP", "WAITFOR", "RANDOMBLOB", "ZEROBLOB",
}
_FORBIDDEN_SCHEMAS = {
    "information_schema", "performance_schema", "mysql", "sys", "sqlite_master", "sqlite_schema",
}
_AGG_FUNCTIONS = {"COUNT", "SUM", "AVG", "MIN", "MAX", "GROUP_CONCAT"}

_QUALIFIED_COL_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)\b")
_CTE_NAME_RE = re.compile(r"(?:WITH|,)\s+([a-zA-Z_][a-zA-Z0-9_]*)\s+AS\s*\(", re.IGNORECASE)
_TABLE_REF_RE = re.compile(
    r"\b(?:FROM|JOIN)\s+([`\"a-zA-Z0-9_.]+)(?:\s+(?:AS\s+)?([a-zA-Z_][a-zA-Z0-9_]*))?",
    re.IGNORECASE,
)
_LIMIT_RE = re.compile(r"\bLIMIT\s+(\d+)(?:\s*,\s*(\d+)|\s+OFFSET\s+(\d+))?", re.IGNORECASE)
_SQL_RESERVED_ALIASES = {
    "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS",
    "ON", "GROUP", "ORDER", "HAVING", "LIMIT", "OFFSET", "UNION", "SELECT",
    "FROM", "AS", "INTO", "SET", "VALUES", "AND", "OR", "CASE", "WHEN",
}


class SQLGuard:
    def __init__(
        self,
        catalog: SchemaCatalog,
        max_rows: int = 200,
        block_select_star: bool = True,
        check_only_full_group_by: bool = True,
    ):
        self.catalog = catalog
        self.max_rows = max_rows
        self.block_select_star = block_select_star
        self.check_only_full_group_by = check_only_full_group_by

    def validate(self, raw_sql: str) -> GuardResult:
        violations: list[GuardViolation] = []
        warnings: list[str] = []

        if not raw_sql or not raw_sql.strip():
            return GuardResult(
                allowed=False,
                original_sql=raw_sql or "",
                sanitized_sql="",
                violations=[GuardViolation(code="EMPTY_SQL", message="SQL statement is empty.")],
            )

        # 1. Block MySQL conditional execution comments (/*!50000 ... */) before stripping
        if _CONDITIONAL_COMMENT_RE.search(raw_sql):
            violations.append(
                GuardViolation(
                    code="CONDITIONAL_COMMENT",
                    message="MySQL conditional comments (/*!...*/) are forbidden.",
                )
            )
            return GuardResult(
                allowed=False, original_sql=raw_sql, sanitized_sql="", violations=violations
            )

        # 2. Strip normal comments and parse statements
        cleaned = sqlparse.format(raw_sql, strip_comments=True).strip()
        # Strip trailing single semicolon for clean single-statement inspection
        cleaned_no_trailing = cleaned[:-1].strip() if cleaned.endswith(";") else cleaned

        statements = [s for s in sqlparse.parse(cleaned) if s.value.strip() and s.value.strip() != ";"]
        if len(statements) != 1:
            violations.append(
                GuardViolation(
                    code="MULTI_STATEMENT",
                    message=f"Expected exactly 1 SQL statement, found {len(statements)}.",
                )
            )
            return GuardResult(
                allowed=False, original_sql=raw_sql, sanitized_sql=cleaned_no_trailing, violations=violations
            )

        stmt = statements[0]
        stmt_type = stmt.get_type()
        first_token = next((t for t in stmt.flatten() if not t.is_whitespace and t.ttype not in Comment), None)
        first_kw = first_token.normalized.upper() if first_token else ""

        if stmt_type != "SELECT" and first_kw not in ("SELECT", "WITH"):
            violations.append(
                GuardViolation(
                    code="READ_ONLY_VIOLATION",
                    message=f"Only SELECT / WITH ... SELECT statements are permitted (got {stmt_type or first_kw}).",
                )
            )

        # 3. Walk all flattened tokens to catch DML/DDL, file ops, and dangerous functions
        flat_tokens = [t for t in stmt.flatten() if not t.is_whitespace]
        upper_no_strings = self._mask_string_literals(cleaned_no_trailing)

        for idx, tok in enumerate(flat_tokens):
            val = tok.value.upper()
            if tok.ttype in (DML, Keyword) and val in _DANGEROUS_KEYWORDS:
                violations.append(
                    GuardViolation(
                        code="FORBIDDEN_KEYWORD",
                        message=f"Forbidden SQL keyword '{val}' detected.",
                    )
                )
            if tok.ttype is Keyword and val == "INTO":
                next_val = flat_tokens[idx + 1].value.upper() if idx + 1 < len(flat_tokens) else ""
                if next_val in ("OUTFILE", "DUMPFILE"):
                    violations.append(
                        GuardViolation(
                            code="FILE_EXPORT_BLOCKED",
                            message=f"'INTO {next_val}' is forbidden.",
                        )
                    )
                else:
                    violations.append(
                        GuardViolation(
                            code="SELECT_INTO_BLOCKED",
                            message="'SELECT ... INTO' is forbidden.",
                        )
                    )

        for fn in _FORBIDDEN_FUNCTIONS:
            if re.search(rf"\b{fn}\s*\(", upper_no_strings, re.IGNORECASE):
                violations.append(
                    GuardViolation(
                        code="FORBIDDEN_FUNCTION",
                        message=f"Forbidden function '{fn}()' is blocked for safety/DoS protection.",
                    )
                )

        # Check system schema probing
        lower_masked = upper_no_strings.lower()
        for sys_schema in _FORBIDDEN_SCHEMAS:
            if re.search(rf"\b{re.escape(sys_schema)}\b", lower_masked):
                violations.append(
                    GuardViolation(
                        code="SYSTEM_SCHEMA_BLOCKED",
                        message=f"Access to system schema/table '{sys_schema}' is forbidden.",
                    )
                )

        # Check UNION / CROSS JOIN patterns
        if re.search(r"\bCROSS\s+JOIN\b", upper_no_strings, re.IGNORECASE):
            violations.append(
                GuardViolation(
                    code="CROSS_JOIN_BLOCKED",
                    message="CROSS JOIN is blocked to prevent Cartesian row explosion.",
                )
            )

        if self._has_comma_join(upper_no_strings):
            violations.append(
                GuardViolation(
                    code="IMPLICIT_CROSS_JOIN",
                    message="Implicit comma-join in FROM clause detected; use explicit JOIN ... ON.",
                )
            )

        # 4. Extract CTE definitions so CTE names are treated as valid virtual tables
        cte_names = {m.group(1).lower() for m in _CTE_NAME_RE.finditer(upper_no_strings)}

        # 5. Extract table references and build alias -> real table map
        alias_to_table: dict[str, str] = {}
        referenced_tables: list[str] = []
        table_refs = list(_TABLE_REF_RE.finditer(upper_no_strings))
        for m in table_refs:
            raw_tbl = m.group(1).strip("`\"")
            raw_alias = m.group(2)

            if "." in raw_tbl:
                schema_part, tbl_part = raw_tbl.split(".", 1)
                if schema_part.lower() != self.catalog.database.lower():
                    violations.append(
                        GuardViolation(
                            code="INVALID_SCHEMA",
                            message=f"Cross-schema reference '{raw_tbl}' is not allowed.",
                        )
                    )
                    continue
                tbl_key = tbl_part.lower()
            else:
                tbl_key = raw_tbl.lower()

            alias = raw_alias.lower() if (raw_alias and raw_alias.upper() not in _SQL_RESERVED_ALIASES) else None

            if tbl_key in cte_names:
                alias_to_table[tbl_key] = f"__cte__:{tbl_key}"
                if alias:
                    alias_to_table[alias] = f"__cte__:{tbl_key}"
                continue

            if tbl_key not in self.catalog.tables:
                valid = ", ".join(sorted(self.catalog.tables.keys()))
                violations.append(
                    GuardViolation(
                        code="UNKNOWN_TABLE",
                        message=f"Table '{tbl_key}' does not exist. Valid tables: {valid}.",
                    )
                )
                continue

            if tbl_key not in referenced_tables:
                referenced_tables.append(tbl_key)
            alias_to_table[tbl_key] = tbl_key
            if alias:
                alias_to_table[alias] = tbl_key

        # 6. Validate qualified column references (e.g. o.total_amount) against real schema
        for m in _QUALIFIED_COL_RE.finditer(upper_no_strings):
            prefix, col = m.group(1).lower(), m.group(2).lower()
            if prefix not in alias_to_table:
                continue
            target_tbl = alias_to_table[prefix]
            if target_tbl.startswith("__cte__:"):
                # CTE column projections are validated by DB engine to avoid false positives
                continue
            tinfo = self.catalog.tables[target_tbl]
            if col not in tinfo.column_names:
                valid_cols = ", ".join(c.name for c in tinfo.columns)
                violations.append(
                    GuardViolation(
                        code="UNKNOWN_COLUMN",
                        message=(
                            f"Column '{prefix}.{col}' does not exist on table '{target_tbl}'. "
                            f"Valid columns: {valid_cols}."
                        ),
                    )
                )

        # 7. Block SELECT * / SELECT t.* (ignores COUNT(*))
        if self.block_select_star and self._has_select_star(upper_no_strings):
            violations.append(
                GuardViolation(
                    code="SELECT_STAR_BLOCKED",
                    message="SELECT * is blocked; specify explicit column names.",
                )
            )

        # 8. Heuristic ONLY_FULL_GROUP_BY check on simple top-level aggregated queries
        if self.check_only_full_group_by and "GROUP BY" in upper_no_strings.upper():
            gby_issue = self._check_group_by(upper_no_strings)
            if gby_issue:
                violations.append(
                    GuardViolation(
                        code="ONLY_FULL_GROUP_BY",
                        message=gby_issue,
                    )
                )

        # 9. Enforce LIMIT cap (auto-inject if missing, clamp if too large)
        sanitized, limit_warning = self._enforce_limit(cleaned_no_trailing)
        if limit_warning:
            warnings.append(limit_warning)

        # Deduplicate violations preserving order
        seen: set[tuple[str, str]] = set()
        unique_violations: list[GuardViolation] = []
        for v in violations:
            key = (v.code, v.message)
            if key not in seen:
                seen.add(key)
                unique_violations.append(v)

        return GuardResult(
            allowed=(len(unique_violations) == 0),
            original_sql=raw_sql,
            sanitized_sql=sanitized,
            referenced_tables=referenced_tables,
            violations=unique_violations,
            warnings=warnings,
        )

    @staticmethod
    def _mask_string_literals(sql: str) -> str:
        """Replace single-quoted string literals with empty '' so keyword checks don't false-fire."""
        return re.sub(r"'(?:''|\\'|[^'])*'", "''", sql)

    @staticmethod
    def _has_select_star(masked_sql: str) -> bool:
        # Match SELECT ... * (or t.*) that is NOT inside COUNT(*)
        no_count_star = re.sub(r"\bCOUNT\s*\(\s*\*\s*\)", "COUNT(1)", masked_sql, flags=re.IGNORECASE)
        return bool(re.search(r"\bSELECT\s+(?:DISTINCT\s+)?(?:[a-zA-Z_][a-zA-Z0-9_]*\.)?\*", no_count_star, re.IGNORECASE))

    @staticmethod
    def _has_comma_join(masked_sql: str) -> bool:
        # Look for FROM tbl1, tbl2 at top level (ignoring commas inside parentheses)
        m = re.search(r"\bFROM\b(.+?)(?:\bWHERE\b|\bGROUP\b|\bORDER\b|\bHAVING\b|\bLIMIT\b|\bUNION\b|$)", masked_sql, re.IGNORECASE | re.DOTALL)
        if not m:
            return False
        from_clause = m.group(1)
        depth = 0
        for ch in from_clause:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif ch == "," and depth == 0:
                return True
        return False

    def _enforce_limit(self, sql: str) -> tuple[str, str | None]:
        match = _LIMIT_RE.search(sql)
        if match:
            # Handle both MySQL `LIMIT offset, count` and standard `LIMIT count [OFFSET offset]`
            if match.group(2) is not None:
                offset, count = int(match.group(1)), int(match.group(2))
                if count > self.max_rows:
                    new_limit = f"LIMIT {offset}, {self.max_rows}"
                    return sql[: match.start()] + new_limit + sql[match.end() :], (
                        f"Clamped LIMIT from {count} to {self.max_rows}."
                    )
                return sql, None
            count = int(match.group(1))
            if count > self.max_rows:
                offset_part = f" OFFSET {match.group(3)}" if match.group(3) else ""
                new_limit = f"LIMIT {self.max_rows}{offset_part}"
                return sql[: match.start()] + new_limit + sql[match.end() :], (
                    f"Clamped LIMIT from {count} to {self.max_rows}."
                )
            return sql, None
        return f"{sql}\nLIMIT {self.max_rows}", f"Auto-injected LIMIT {self.max_rows}."

    @staticmethod
    def _split_top_level_commas(expr: str) -> list[str]:
        parts: list[str] = []
        buf: list[str] = []
        depth = 0
        for ch in expr:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif ch == "," and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
                continue
            buf.append(ch)
        if buf:
            parts.append("".join(buf).strip())
        return parts

    def _check_group_by(self, masked_sql: str) -> str | None:
        """Lightweight MySQL ONLY_FULL_GROUP_BY check on non-CTE top-level SELECT."""
        if masked_sql.lstrip().upper().startswith("WITH "):
            return None  # skip nested CTE projection analysis to avoid false positives

        sel_match = re.search(r"^\s*SELECT\s+(?:DISTINCT\s+)?(.+?)\s+FROM\s+", masked_sql, re.IGNORECASE | re.DOTALL)
        gby_match = re.search(
            r"\bGROUP\s+BY\s+(.+?)(?:\bHAVING\b|\bORDER\s+BY\b|\bLIMIT\b|$)",
            masked_sql,
            re.IGNORECASE | re.DOTALL,
        )
        if not sel_match or not gby_match:
            return None

        select_exprs = self._split_top_level_commas(sel_match.group(1))
        gby_items = [g.strip().lower() for g in self._split_top_level_commas(gby_match.group(1))]
        gby_set = set(gby_items)

        # Also accept SELECT aliases listed inside GROUP BY (MySQL extension!)
        alias_map: dict[str, str] = {}
        missing: list[str] = []
        for idx, item in enumerate(select_exprs, start=1):
            alias_m = re.search(r"\s+(?:AS\s+)?([a-zA-Z_][a-zA-Z0-9_]*)\s*$", item, re.IGNORECASE)
            expr_part = item
            alias = None
            if alias_m and alias_m.group(1).upper() not in ("END",):
                # ensure we aren't mistaking a column with no alias
                before = item[: alias_m.start()].strip()
                if before and not before.endswith((".", ",")) and re.search(r"\bAS\b", item[alias_m.start():], re.IGNORECASE):
                    expr_part = before
                    alias = alias_m.group(1).lower()
                    alias_map[alias] = expr_part.lower()

            upper_expr = expr_part.upper()
            if any(re.search(rf"\b{fn}\s*\(", upper_expr) for fn in _AGG_FUNCTIONS):
                continue
            if expr_part.strip().isdigit() or expr_part.strip() == "''":
                continue

            norm_expr = expr_part.strip().lower()
            bare_col = norm_expr.split(".")[-1]
            positional = str(idx)
            # Check if every qualified/column identifier inside a scalar wrapper
            # (e.g. COALESCE(p.error_code, ''), DATE(o.order_date)) is functionally covered by GROUP BY.
            inner_refs = [
                m.group(0).lower()
                for m in re.finditer(r"\b[a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*\b", norm_expr)
            ]
            covered_by_wrapper = bool(inner_refs) and all(
                (ref in gby_set or ref.split(".")[-1] in gby_set) for ref in inner_refs
            )
            if (
                norm_expr in gby_set
                or bare_col in gby_set
                or positional in gby_set
                or (alias and alias in gby_set)
                or covered_by_wrapper
            ):
                continue
            missing.append(expr_part.strip())

        if missing:
            return (
                "Non-aggregated column(s) missing from GROUP BY (violates MySQL ONLY_FULL_GROUP_BY): "
                + ", ".join(missing)
            )
        return None
