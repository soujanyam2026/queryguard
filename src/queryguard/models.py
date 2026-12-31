"""Typed Pydantic domain models shared across QueryGuard stages."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ColumnInfo(BaseModel):
    name: str
    data_type: str
    nullable: bool = True
    is_primary_key: bool = False
    comment: str = ""
    sample_values: list[str] = Field(default_factory=list)


class ForeignKeyEdge(BaseModel):
    source_table: str
    source_column: str
    target_table: str
    target_column: str


class TableInfo(BaseModel):
    name: str
    comment: str = ""
    row_count_estimate: int = 0
    columns: list[ColumnInfo] = Field(default_factory=list)

    @property
    def column_names(self) -> set[str]:
        return {c.name.lower() for c in self.columns}

    def get_column(self, name: str) -> ColumnInfo | None:
        target = name.lower()
        for col in self.columns:
            if col.name.lower() == target:
                return col
        return None


class SchemaCatalog(BaseModel):
    dialect: Literal["mysql", "sqlite"]
    database: str
    tables: dict[str, TableInfo] = Field(default_factory=dict)
    foreign_keys: list[ForeignKeyEdge] = Field(default_factory=list)

    def get_table(self, name: str) -> TableInfo | None:
        return self.tables.get(name.lower())


class GuardViolation(BaseModel):
    code: str
    message: str
    severity: Literal["error", "warning"] = "error"


class GuardResult(BaseModel):
    allowed: bool
    original_sql: str
    sanitized_sql: str
    referenced_tables: list[str] = Field(default_factory=list)
    violations: list[GuardViolation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    def feedback_text(self) -> str:
        lines = [f"[{v.code}] {v.message}" for v in self.violations]
        return "\n".join(lines) if lines else "Query blocked by safety gate."


class Hypothesis(BaseModel):
    id: str
    title: str
    rationale: str
    focus_tables: list[str] = Field(default_factory=list)
    sql_goal: str


class InvestigationPlan(BaseModel):
    question: str
    intent_summary: str
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=5)


class QueryAttempt(BaseModel):
    attempt_number: int
    sql: str
    status: Literal["succeeded", "guard_blocked", "db_error", "cost_blocked", "empty_warning", "cycle_stopped"]
    error_code: str | None = None
    error_message: str | None = None
    estimated_rows: int | None = None
    row_count: int = 0
    duration_ms: float = 0.0


class QueryExecution(BaseModel):
    query_id: str
    hypothesis_id: str
    hypothesis_title: str
    final_sql: str | None = None
    succeeded: bool = False
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    estimated_rows: int | None = None
    attempts: list[QueryAttempt] = Field(default_factory=list)
    repaired: bool = False
    duration_ms: float = 0.0


class Finding(BaseModel):
    claim: str
    citations: list[str] = Field(default_factory=list)
    impact: Literal["high", "medium", "low"] = "medium"


class NumericCheckResult(BaseModel):
    total_numbers_checked: int = 0
    grounded_numbers: int = 0
    ungrounded_numbers: list[str] = Field(default_factory=list)

    @property
    def grounding_rate(self) -> float:
        if self.total_numbers_checked == 0:
            return 1.0
        return self.grounded_numbers / self.total_numbers_checked


class StageTimings(BaseModel):
    schema_retrieval_ms: float = 0.0
    planning_ms: float = 0.0
    execution_and_repair_ms: float = 0.0
    synthesis_ms: float = 0.0
    total_ms: float = 0.0


class InvestigationReport(BaseModel):
    question: str
    backend: str
    llm_provider: str
    selected_tables: list[str]
    join_paths: list[str]
    plan: InvestigationPlan
    executions: list[QueryExecution]
    executive_summary: str
    root_cause: str
    findings: list[Finding]
    recommendations: list[str]
    limitations: list[str]
    numeric_check: NumericCheckResult
    timings: StageTimings
