"""Structured hypothesis planning stage."""

from __future__ import annotations

from queryguard.llm_client import LLMClient
from queryguard.models import InvestigationPlan


class HypothesisPlanner:
    def __init__(self, llm: LLMClient):
        self.llm = llm

    def build_plan(self, question: str, schema_context: str) -> InvestigationPlan:
        raw = self.llm.plan_investigation(question=question, schema_context=schema_context)
        return InvestigationPlan.model_validate(raw)
