"""Main QueryGuard investigation engine coordinating all 5 stages.

Pipeline:
  1. Schema introspection & FK graph retrieval
  2. Structured hypothesis planning
  3. Token/clause-level SQL safety & schema gating
  4. Bounded self-healing execution loop with cycle detection & EXPLAIN cost guard
  5. Citation-grounded synthesis & post-hoc numeric verification
"""

from __future__ import annotations

import hashlib
import re
import time

from queryguard.config import Settings
from queryguard.database import DatabaseBackend, create_backend
from queryguard.llm_client import LLMClient, create_llm_client
from queryguard.models import (
    Hypothesis,
    InvestigationReport,
    QueryAttempt,
    QueryExecution,
    SchemaCatalog,
    StageTimings,
)
from queryguard.planner import HypothesisPlanner
from queryguard.schema_graph import SchemaGraphRetriever
from queryguard.sql_guard import SQLGuard
from queryguard.synthesizer import ReportSynthesizer


def _normalize_sql_hash(sql: str) -> str:
    collapsed = re.sub(r"\s+", " ", sql.strip().lower()).rstrip(";")
    return hashlib.sha256(collapsed.encode("utf-8")).hexdigest()[:16]


class QueryGuardEngine:
    def __init__(
        self,
        settings: Settings | None = None,
        db: DatabaseBackend | None = None,
        llm: LLMClient | None = None,
        simulate_repairs: bool = True,
    ):
        self.settings = settings or Settings.from_env()
        self.db = db or create_backend(self.settings)
        self.llm = llm or create_llm_client(
            self.settings, dialect=self.db.dialect, simulate_repairs=simulate_repairs
        )
        self.catalog: SchemaCatalog = self.db.introspect()
        self.retriever = SchemaGraphRetriever(self.catalog)
        self.guard = SQLGuard(
            catalog=self.catalog,
            max_rows=self.settings.max_rows,
            block_select_star=self.settings.block_select_star,
        )
        self.planner = HypothesisPlanner(self.llm)
        self.synthesizer = ReportSynthesizer(self.llm)

    def _build_enum_hints(self, tables: list[str]) -> str:
        lines: list[str] = []
        for tname in tables:
            tinfo = self.catalog.get_table(tname)
            if not tinfo:
                continue
            for col in tinfo.columns:
                if col.sample_values:
                    lines.append(f"  {tname}.{col.name} valid values (case-sensitive): {col.sample_values}")
        return "\n".join(lines)

    def _run_hypothesis_with_repair(
        self,
        query_id: str,
        hyp: Hypothesis,
        schema_context: str,
        selected_tables: list[str],
    ) -> QueryExecution:
        attempts: list[QueryAttempt] = []
        seen_hashes: set[str] = set()
        previous_sql: str | None = None
        error_feedback: str | None = None
        t_start = time.perf_counter()

        for attempt_num in range(1, self.settings.max_retries + 1):
            candidate_sql = self.llm.generate_sql(
                hypothesis_id=hyp.id,
                hypothesis_title=hyp.title,
                sql_goal=hyp.sql_goal,
                schema_context=schema_context,
                dialect=self.db.dialect,
                attempt=attempt_num,
                previous_sql=previous_sql,
                error_feedback=error_feedback,
            )

            # Cycle detection: stop immediately if the LLM oscillates back to an identical failed query
            sql_hash = _normalize_sql_hash(candidate_sql)
            if sql_hash in seen_hashes:
                attempts.append(
                    QueryAttempt(
                        attempt_number=attempt_num,
                        sql=candidate_sql,
                        status="cycle_stopped",
                        error_code="REPAIR_CYCLE",
                        error_message="Model repeated an already-failed SQL query; halting repair loop.",
                    )
                )
                break
            seen_hashes.add(sql_hash)

            # Stage 3: AST/token safety, dialect, and schema catalog gate
            guard_res = self.guard.validate(candidate_sql)
            if not guard_res.allowed:
                attempts.append(
                    QueryAttempt(
                        attempt_number=attempt_num,
                        sql=candidate_sql,
                        status="guard_blocked",
                        error_code=guard_res.violations[0].code,
                        error_message=guard_res.feedback_text(),
                    )
                )
                previous_sql = candidate_sql
                error_feedback = guard_res.feedback_text()
                continue

            safe_sql = guard_res.sanitized_sql

            # EXPLAIN cost guard before actually running query
            est_rows = self.db.explain_row_estimate(safe_sql)
            if est_rows is not None and est_rows > self.settings.max_explain_rows:
                msg = (
                    f"EXPLAIN estimated {est_rows:,} scanned rows, exceeding limit "
                    f"{self.settings.max_explain_rows:,}. Add tighter WHERE date filters or indexed joins."
                )
                attempts.append(
                    QueryAttempt(
                        attempt_number=attempt_num,
                        sql=safe_sql,
                        status="cost_blocked",
                        error_code="COST_LIMIT_EXCEEDED",
                        error_message=msg,
                        estimated_rows=est_rows,
                    )
                )
                previous_sql = safe_sql
                error_feedback = msg
                continue

            # Stage 4: Read-only execution
            try:
                cols, rows, exec_ms = self.db.execute_readonly(
                    safe_sql, timeout_ms=self.settings.query_timeout_ms
                )
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                attempts.append(
                    QueryAttempt(
                        attempt_number=attempt_num,
                        sql=safe_sql,
                        status="db_error",
                        error_code=type(exc).__name__,
                        error_message=err_msg,
                        estimated_rows=est_rows,
                    )
                )
                previous_sql = safe_sql
                error_feedback = err_msg
                continue

            # Suspicious empty result check -> give LLM exact enum casing hints and allow 1 retry
            if len(rows) == 0 and attempt_num < self.settings.max_retries:
                enum_hints = self._build_enum_hints(guard_res.referenced_tables or selected_tables)
                hint_msg = (
                    "Query executed cleanly but returned 0 rows. Verify filter value casing and date ranges.\n"
                    f"Actual low-cardinality column values:\n{enum_hints}"
                )
                attempts.append(
                    QueryAttempt(
                        attempt_number=attempt_num,
                        sql=safe_sql,
                        status="empty_warning",
                        error_code="EMPTY_RESULT",
                        error_message=hint_msg,
                        estimated_rows=est_rows,
                        row_count=0,
                        duration_ms=round(exec_ms, 2),
                    )
                )
                previous_sql = safe_sql
                error_feedback = hint_msg
                continue

            attempts.append(
                QueryAttempt(
                    attempt_number=attempt_num,
                    sql=safe_sql,
                    status="succeeded",
                    estimated_rows=est_rows,
                    row_count=len(rows),
                    duration_ms=round(exec_ms, 2),
                )
            )
            return QueryExecution(
                query_id=query_id,
                hypothesis_id=hyp.id,
                hypothesis_title=hyp.title,
                final_sql=safe_sql,
                succeeded=True,
                columns=cols,
                rows=rows,
                row_count=len(rows),
                estimated_rows=est_rows,
                attempts=attempts,
                repaired=(attempt_num > 1),
                duration_ms=round((time.perf_counter() - t_start) * 1000.0, 2),
            )

        return QueryExecution(
            query_id=query_id,
            hypothesis_id=hyp.id,
            hypothesis_title=hyp.title,
            succeeded=False,
            attempts=attempts,
            repaired=False,
            duration_ms=round((time.perf_counter() - t_start) * 1000.0, 2),
        )

    def investigate(self, question: str) -> InvestigationReport:
        total_start = time.perf_counter()

        # Stage 1: Schema graph retrieval
        t0 = time.perf_counter()
        selected_tables, join_paths = self.retriever.retrieve_subgraph(question)
        schema_context = self.retriever.format_schema_context(selected_tables, join_paths)
        retrieval_ms = (time.perf_counter() - t0) * 1000.0

        # Stage 2: Structured hypothesis planning
        t1 = time.perf_counter()
        plan = self.planner.build_plan(question, schema_context)
        planning_ms = (time.perf_counter() - t1) * 1000.0

        # Stages 3 & 4: Safety-gated execution + bounded self-healing repair
        t2 = time.perf_counter()
        executions: list[QueryExecution] = []
        for idx, hyp in enumerate(plan.hypotheses, start=1):
            ex = self._run_hypothesis_with_repair(
                query_id=f"Q{idx}",
                hyp=hyp,
                schema_context=schema_context,
                selected_tables=selected_tables,
            )
            executions.append(ex)
        exec_ms = (time.perf_counter() - t2) * 1000.0

        # Stage 5: Citation-grounded synthesis & numeric verification
        t3 = time.perf_counter()
        exec_summary, root_cause, findings, recs, lims, num_check = self.synthesizer.synthesize(
            question, executions
        )
        synth_ms = (time.perf_counter() - t3) * 1000.0

        total_ms = (time.perf_counter() - total_start) * 1000.0

        return InvestigationReport(
            question=question,
            backend=f"{self.db.dialect}:{self.catalog.database}",
            llm_provider=self.llm.provider_name,
            selected_tables=selected_tables,
            join_paths=join_paths,
            plan=plan,
            executions=executions,
            executive_summary=exec_summary,
            root_cause=root_cause,
            findings=findings,
            recommendations=recs,
            limitations=lims,
            numeric_check=num_check,
            timings=StageTimings(
                schema_retrieval_ms=round(retrieval_ms, 2),
                planning_ms=round(planning_ms, 2),
                execution_and_repair_ms=round(exec_ms, 2),
                synthesis_ms=round(synth_ms, 2),
                total_ms=round(total_ms, 2),
            ),
        )
