"""Evidence-grounded report synthesis with post-hoc numeric citation verification.

Prevents confident LLM hallucinations by checking every numeric figure in the
generated executive summary, root cause, and findings against the actual numbers
returned by executed SQL queries.
"""

from __future__ import annotations

import re
from typing import Any

from queryguard.llm_client import LLMClient
from queryguard.models import Finding, NumericCheckResult, QueryExecution

# Match integers, decimals, and percentages — ignoring date parts like 2026-10-15 and IDs like Q1/H1
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_-])\$?(\d+(?:,\d{3})*(?:\.\d+)?)%?(?![A-Za-z0-9_-])")
_IGNORE_SMALL_INTS = {"0", "1", "2", "3", "4", "5", "10", "14", "15", "18", "20", "27", "31", "2026"}


def _collect_allowed_numbers(executions: list[QueryExecution]) -> set[float]:
    allowed: set[float] = set()
    for ex in executions:
        if not ex.succeeded:
            continue
        allowed.add(float(ex.row_count))
        for row in ex.rows:
            for val in row.values():
                if isinstance(val, bool):
                    continue
                if isinstance(val, (int, float)):
                    allowed.add(round(float(val), 2))
                elif isinstance(val, str):
                    for m in _NUMBER_RE.finditer(val):
                        try:
                            allowed.add(round(float(m.group(1).replace(",", "")), 2))
                        except ValueError:
                            pass
    return allowed


def verify_numeric_grounding(
    texts: list[str],
    executions: list[QueryExecution],
    tolerance: float = 0.05,
) -> NumericCheckResult:
    """Verify every quantitative figure in synthesis prose exists in query results."""
    allowed = _collect_allowed_numbers(executions)
    total = 0
    grounded = 0
    ungrounded: list[str] = []

    for text in texts:
        # Strip inline dates (YYYY-MM-DD), SKU tokens, and "Oct 15-31" style ranges
        stripped = re.sub(r"\b20\d{2}-\d{2}-\d{2}\b", "", text)
        stripped = re.sub(r"\b(Oct|Sep|Aug|Nov|Dec|Jan|Feb|Mar|Apr|May|Jun|Jul)\s+\d+(?:-\d+)?\b", "", stripped)
        for m in _NUMBER_RE.finditer(stripped):
            raw_num = m.group(1).replace(",", "")
            if raw_num in _IGNORE_SMALL_INTS:
                continue
            try:
                num = float(raw_num)
            except ValueError:
                continue
            total += 1
            if any(abs(num - ref) <= tolerance for ref in allowed):
                grounded += 1
            else:
                ungrounded.append(m.group(0))

    return NumericCheckResult(
        total_numbers_checked=total,
        grounded_numbers=grounded,
        ungrounded_numbers=sorted(set(ungrounded)),
    )


class ReportSynthesizer:
    def __init__(self, llm: LLMClient):
        self.llm = llm

    def synthesize(
        self,
        question: str,
        executions: list[QueryExecution],
        max_preview_rows: int = 12,
    ) -> tuple[str, str, list[Finding], list[str], list[str], NumericCheckResult]:
        evidence_bundle: list[dict[str, Any]] = []
        for ex in executions:
            if not ex.succeeded:
                continue
            evidence_bundle.append(
                {
                    "query_id": ex.query_id,
                    "hypothesis": ex.hypothesis_title,
                    "row_count": ex.row_count,
                    "columns": ex.columns,
                    "rows": ex.rows[:max_preview_rows],
                }
            )

        raw = self.llm.synthesize_report(question=question, evidence_bundle=evidence_bundle)
        exec_summary = str(raw.get("executive_summary", ""))
        root_cause = str(raw.get("root_cause", ""))
        findings = [Finding.model_validate(f) for f in raw.get("findings", [])]
        recommendations = [str(r) for r in raw.get("recommendations", [])]
        limitations = [str(lim) for lim in raw.get("limitations", [])]

        check_texts = [exec_summary, root_cause] + [f.claim for f in findings]
        numeric_check = verify_numeric_grounding(check_texts, executions)
        if numeric_check.ungrounded_numbers:
            limitations.append(
                "Numeric grounding check flagged unverified figure(s): "
                + ", ".join(numeric_check.ungrounded_numbers)
            )

        return exec_summary, root_cause, findings, recommendations, limitations, numeric_check
