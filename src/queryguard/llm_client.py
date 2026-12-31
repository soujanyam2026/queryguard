"""Pluggable LLM client supporting any OpenAI-compatible API plus deterministic mock mode.

Set QG_LLM_PROVIDER=openai with QG_LLM_BASE_URL / QG_LLM_MODEL to use OpenAI,
Google Gemini (OpenAI endpoint), Groq, or local Ollama. Use QG_LLM_PROVIDER=mock
for reproducible offline demos, tests, and CI without API keys.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Any

from queryguard.config import Settings


class LLMClient(ABC):
    provider_name: str

    @abstractmethod
    def plan_investigation(self, question: str, schema_context: str) -> dict[str, Any]:
        """Return JSON dict matching InvestigationPlan."""

    @abstractmethod
    def generate_sql(
        self,
        hypothesis_id: str,
        hypothesis_title: str,
        sql_goal: str,
        schema_context: str,
        dialect: str,
        attempt: int = 1,
        previous_sql: str | None = None,
        error_feedback: str | None = None,
    ) -> str:
        """Return a single SQL SELECT query string."""

    @abstractmethod
    def synthesize_report(
        self,
        question: str,
        evidence_bundle: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Return JSON dict with executive_summary, root_cause, findings, recommendations, limitations."""


class OpenAICompatibleLLMClient(LLMClient):
    provider_name = "openai-compatible"

    def __init__(self, settings: Settings):
        from openai import OpenAI

        if not settings.llm_api_key:
            raise ValueError(
                "QG_LLM_API_KEY is required when QG_LLM_PROVIDER=openai. "
                "Set QG_LLM_PROVIDER=mock for offline demo mode."
            )
        self.model = settings.llm_model
        self.provider_name = f"openai:{settings.llm_model}"
        self.client = OpenAI(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
        )

    def _chat_json(self, system: str, user: str) -> dict[str, Any]:
        resp = self.client.chat.completions.create(
            model=self.model,
            temperature=0.0,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        content = resp.choices[0].message.content or "{}"
        return json.loads(content)

    def _chat_text(self, system: str, user: str) -> str:
        resp = self.client.chat.completions.create(
            model=self.model,
            temperature=0.0,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        return (resp.choices[0].message.content or "").strip()

    @staticmethod
    def _strip_code_fences(text: str) -> str:
        text = text.strip()
        m = re.match(r"^```(?:sql)?\s*(.*?)\s*```$", text, re.DOTALL | re.IGNORECASE)
        return m.group(1).strip() if m else text

    def plan_investigation(self, question: str, schema_context: str) -> dict[str, Any]:
        system = (
            "You are a senior analytics engineer. Decompose an operational incident question "
            "into 3 to 4 concrete, falsifiable SQL sub-hypotheses. "
            "Return STRICT JSON with keys: question, intent_summary, hypotheses "
            "(list of objects: id, title, rationale, focus_tables, sql_goal). "
            "Use only tables present in the provided schema."
        )
        user = f"Question: {question}\n\n{schema_context}"
        return self._chat_json(system, user)

    def generate_sql(
        self,
        hypothesis_id: str,
        hypothesis_title: str,
        sql_goal: str,
        schema_context: str,
        dialect: str,
        attempt: int = 1,
        previous_sql: str | None = None,
        error_feedback: str | None = None,
    ) -> str:
        system = (
            f"Write exactly ONE read-only {dialect.upper()} SELECT query (no markdown fences, no commentary). "
            "Never use SELECT *. Never use DML/DDL or system tables. Always include explicit column names, "
            "proper GROUP BY for ONLY_FULL_GROUP_BY compliance, explicit JOIN ... ON clauses, and a LIMIT <= 100. "
            "Filter out is_deleted = 1 when querying orders or customers."
        )
        parts = [
            f"Hypothesis {hypothesis_id}: {hypothesis_title}",
            f"SQL Goal: {sql_goal}",
            schema_context,
        ]
        if previous_sql and error_feedback:
            parts.append(f"\nPrevious attempt (FAILED):\n{previous_sql}")
            parts.append(f"\nDiagnostic feedback (fix every issue):\n{error_feedback}")
        raw = self._chat_text(system, "\n\n".join(parts))
        return self._strip_code_fences(raw)

    def synthesize_report(
        self,
        question: str,
        evidence_bundle: list[dict[str, Any]],
    ) -> dict[str, Any]:
        system = (
            "You are an incident analyst writing a concise, executive root-cause brief. "
            "Cite ONLY numbers directly present in the provided query outputs and reference "
            "supporting query IDs like 'Q1', 'Q2'. Never fabricate statistics. "
            "Return STRICT JSON with keys: executive_summary (str), root_cause (str), "
            "findings (list of {claim, citations, impact}), recommendations (list[str]), limitations (list[str])."
        )
        user = f"Question: {question}\n\nQuery Evidence:\n{json.dumps(evidence_bundle, indent=2, default=str)}"
        return self._chat_json(system, user)


class MockLLMClient(LLMClient):
    """Deterministic offline LLM simulator for reproducible demos, CI, and evaluation.

    Intentionally simulates realistic first-attempt LLM mistakes (schema column
    hallucination and enum casing mismatch) on selected hypotheses when
    `simulate_repairs=True` so the AST safety gate and bounded repair loop are
    exercised end-to-end.
    """

    provider_name = "mock-deterministic"

    def __init__(self, dialect: str = "sqlite", simulate_repairs: bool = True):
        self.dialect = dialect
        self.simulate_repairs = simulate_repairs

    def _detect_scenario(self, question: str) -> str:
        q = question.lower()
        if any(k in q for k in ("payment", "payfast", "gateway", "checkout", "timeout")):
            return "payments"
        if any(k in q for k in ("ticket", "support", "escalat")):
            return "tickets"
        return "refunds"

    def plan_investigation(self, question: str, schema_context: str) -> dict[str, Any]:
        scenario = self._detect_scenario(question)
        if scenario == "payments":
            return {
                "question": question,
                "intent_summary": "Diagnose payment failures across gateways, payment methods, error codes, and order value bands.",
                "hypotheses": [
                    {
                        "id": "H1",
                        "title": "Failure rate by payment gateway and method",
                        "rationale": "Isolate whether failures are platform-wide or concentrated on a specific gateway/method pair.",
                        "focus_tables": ["payments"],
                        "sql_goal": "Compare total, failed, and failure_pct by gateway and method in October 2026.",
                    },
                    {
                        "id": "H2",
                        "title": "Dominant error codes on failed transactions",
                        "rationale": "Distinguish customer declines from gateway infrastructure timeouts.",
                        "focus_tables": ["payments"],
                        "sql_goal": "Break down failed payments by gateway and error_code.",
                    },
                    {
                        "id": "H3",
                        "title": "High-value vs standard order failure split",
                        "rationale": "Check whether failures correlate with transaction amount thresholds.",
                        "focus_tables": ["payments", "orders"],
                        "sql_goal": "Compare failure rate for orders >= $250 vs < $250 on PayFast card payments.",
                    },
                ],
            }
        if scenario == "tickets":
            return {
                "question": question,
                "intent_summary": "Identify drivers behind high-priority support ticket volume and unresolved backlog.",
                "hypotheses": [
                    {
                        "id": "H1",
                        "title": "Ticket volume by category and priority",
                        "rationale": "Determine which operational issue accounts for urgent/high ticket spikes.",
                        "focus_tables": ["support_tickets"],
                        "sql_goal": "Count tickets by category and priority for October 2026.",
                    },
                    {
                        "id": "H2",
                        "title": "Regional and customer tier concentration",
                        "rationale": "Check whether pro/enterprise customers in one region are disproportionately affected.",
                        "focus_tables": ["support_tickets", "customers"],
                        "sql_goal": "Join support_tickets and customers to count open/escalated tickets by region and tier.",
                    },
                    {
                        "id": "H3",
                        "title": "Carrier link to escalated shipping tickets",
                        "rationale": "Verify if delayed carrier shipments drive the ticket escalation backlog.",
                        "focus_tables": ["support_tickets", "orders", "shipments"],
                        "sql_goal": "Group shipping_delay and refund_request tickets by carrier.",
                    },
                ],
            }
        return {
            "question": question,
            "intent_summary": "Investigate October 2026 refund spike across time, region, carrier SLA, reason codes, and SKUs.",
            "hypotheses": [
                {
                    "id": "H1",
                    "title": "Refund trend by carrier and region",
                    "rationale": "Test whether refunds spiked uniformly or clustered on a specific carrier/region pair.",
                    "focus_tables": ["refunds", "orders", "customers", "shipments"],
                    "sql_goal": "Compute refund count, refund amount, and avg delivery days by region and carrier.",
                },
                {
                    "id": "H2",
                    "title": "Refund reason code breakdown",
                    "rationale": "Separate fulfillment failures (late/damaged) from buyer remorse.",
                    "focus_tables": ["refunds", "orders", "shipments"],
                    "sql_goal": "Count refunds and total refunded amount by reason code for SwiftShip vs other carriers.",
                },
                {
                    "id": "H3",
                    "title": "SKU-level concentration in refunded orders",
                    "rationale": "Determine whether specific products dominate West region refunds.",
                    "focus_tables": ["refunds", "orders", "order_items", "products", "customers"],
                    "sql_goal": "Rank SKUs by refund order count and total refunded value in late October 2026.",
                },
                {
                    "id": "H4",
                    "title": "Before vs during anomaly window comparison",
                    "rationale": "Quantify the shift relative to the pre-incident baseline.",
                    "focus_tables": ["refunds", "orders"],
                    "sql_goal": "Compare refund counts and dollar totals in Oct 1-14 vs Oct 15-31 2026.",
                },
            ],
        }

    def generate_sql(
        self,
        hypothesis_id: str,
        hypothesis_title: str,
        sql_goal: str,
        schema_context: str,
        dialect: str,
        attempt: int = 1,
        previous_sql: str | None = None,
        error_feedback: str | None = None,
    ) -> str:
        goal = sql_goal.lower()

        # Simulate realistic first-attempt hallucinations so repair loop proves itself
        if self.simulate_repairs and attempt == 1:
            if "by region and carrier" in goal:
                # Hallucinated column name `c.territory` (caught by SQLGuard UNKNOWN_COLUMN!)
                return (
                    "SELECT c.territory, s.carrier, COUNT(r.refund_id) AS refund_count, "
                    "ROUND(SUM(r.amount), 2) AS refunded_amount "
                    "FROM refunds r "
                    "JOIN orders o ON r.order_id = o.order_id "
                    "JOIN customers c ON o.customer_id = c.customer_id "
                    "JOIN shipments s ON o.order_id = s.order_id "
                    "WHERE r.refund_date >= '2026-10-15' "
                    "GROUP BY c.territory, s.carrier "
                    "ORDER BY refund_count DESC"
                )
            if "rank skus" in goal:
                # Lowercase enum mismatch 'west' returns 0 rows (caught by empty-result diagnostic!)
                return (
                    "SELECT p.sku, p.product_name, COUNT(DISTINCT r.refund_id) AS refund_orders, "
                    "ROUND(SUM(r.amount), 2) AS refunded_usd "
                    "FROM refunds r "
                    "JOIN orders o ON r.order_id = o.order_id "
                    "JOIN customers c ON o.customer_id = c.customer_id "
                    "JOIN order_items oi ON o.order_id = oi.order_id "
                    "JOIN products p ON oi.product_id = p.product_id "
                    "WHERE c.region = 'west' AND r.refund_date >= '2026-10-15' "
                    "GROUP BY p.sku, p.product_name "
                    "ORDER BY refund_orders DESC LIMIT 8"
                )
            if "error_code" in goal:
                # SELECT * violation caught by SQLGuard!
                return "SELECT * FROM payments WHERE status = 'failed'"

        # --- Refund scenario valid queries ---
        if "by region and carrier" in goal:
            return (
                "SELECT c.region, s.carrier, COUNT(r.refund_id) AS refund_count, "
                "ROUND(SUM(r.amount), 2) AS refunded_usd, "
                "ROUND(AVG(s.delivery_days), 2) AS avg_delivery_days "
                "FROM refunds r "
                "JOIN orders o ON r.order_id = o.order_id "
                "JOIN customers c ON o.customer_id = c.customer_id "
                "JOIN shipments s ON o.order_id = s.order_id "
                "WHERE r.refund_date >= '2026-10-15' AND o.is_deleted = 0 "
                "GROUP BY c.region, s.carrier "
                "ORDER BY refund_count DESC LIMIT 10"
            )
        if "reason code" in goal:
            return (
                "SELECT r.reason, "
                "CASE WHEN s.carrier = 'SwiftShip' THEN 'SwiftShip' ELSE 'Other_Carriers' END AS carrier_group, "
                "COUNT(r.refund_id) AS refund_count, "
                "ROUND(SUM(r.amount), 2) AS refunded_usd "
                "FROM refunds r "
                "JOIN orders o ON r.order_id = o.order_id "
                "JOIN shipments s ON o.order_id = s.order_id "
                "WHERE r.refund_date >= '2026-10-15' AND o.is_deleted = 0 "
                "GROUP BY r.reason, carrier_group "
                "ORDER BY refund_count DESC LIMIT 12"
            )
        if "rank skus" in goal:
            return (
                "SELECT p.sku, p.product_name, COUNT(DISTINCT r.refund_id) AS refund_orders, "
                "ROUND(SUM(r.amount), 2) AS refunded_usd "
                "FROM refunds r "
                "JOIN orders o ON r.order_id = o.order_id "
                "JOIN customers c ON o.customer_id = c.customer_id "
                "JOIN order_items oi ON o.order_id = oi.order_id "
                "JOIN products p ON oi.product_id = p.product_id "
                "WHERE c.region = 'West' AND r.refund_date >= '2026-10-15' AND o.is_deleted = 0 "
                "GROUP BY p.sku, p.product_name "
                "ORDER BY refund_orders DESC LIMIT 8"
            )
        if "oct 1-14 vs oct 15-31" in goal:
            return (
                "SELECT CASE WHEN r.refund_date < '2026-10-15' THEN 'baseline_oct_01_14' ELSE 'incident_oct_15_31' END AS period, "
                "COUNT(r.refund_id) AS refund_count, "
                "ROUND(SUM(r.amount), 2) AS refunded_usd "
                "FROM refunds r "
                "JOIN orders o ON r.order_id = o.order_id "
                "WHERE r.refund_date >= '2026-10-01' AND r.refund_date <= '2026-11-06' AND o.is_deleted = 0 "
                "GROUP BY period "
                "ORDER BY period LIMIT 5"
            )

        # --- Payment scenario valid queries ---
        if "gateway and method" in goal:
            return (
                "SELECT p.gateway, p.method, COUNT(p.payment_id) AS total_tx, "
                "SUM(CASE WHEN p.status = 'failed' THEN 1 ELSE 0 END) AS failed_tx, "
                "ROUND(100.0 * SUM(CASE WHEN p.status = 'failed' THEN 1 ELSE 0 END) / COUNT(p.payment_id), 2) AS failure_pct "
                "FROM payments p "
                "WHERE p.payment_date >= '2026-10-20' AND p.payment_date <= '2026-10-27' "
                "GROUP BY p.gateway, p.method "
                "ORDER BY failed_tx DESC LIMIT 12"
            )
        if "error_code" in goal:
            return (
                "SELECT p.gateway, COALESCE(p.error_code, 'unknown') AS error_code, "
                "COUNT(p.payment_id) AS failed_tx, ROUND(SUM(p.amount), 2) AS blocked_usd "
                "FROM payments p "
                "WHERE p.status = 'failed' AND p.payment_date >= '2026-10-20' AND p.payment_date <= '2026-10-27' "
                "GROUP BY p.gateway, p.error_code "
                "ORDER BY failed_tx DESC LIMIT 10"
            )
        if "$250" in goal:
            return (
                "SELECT CASE WHEN p.amount >= 250 THEN 'high_value_250_plus' ELSE 'under_250' END AS value_band, "
                "COUNT(p.payment_id) AS total_tx, "
                "SUM(CASE WHEN p.status = 'failed' THEN 1 ELSE 0 END) AS failed_tx, "
                "ROUND(100.0 * SUM(CASE WHEN p.status = 'failed' THEN 1 ELSE 0 END) / COUNT(p.payment_id), 2) AS failure_pct "
                "FROM payments p "
                "JOIN orders o ON p.order_id = o.order_id "
                "WHERE p.gateway = 'PayFast' AND p.method = 'card' "
                "AND p.payment_date >= '2026-10-20' AND p.payment_date <= '2026-10-27' "
                "GROUP BY value_band "
                "ORDER BY failure_pct DESC LIMIT 5"
            )

        # --- Support ticket scenario valid queries ---
        if "category and priority" in goal:
            return (
                "SELECT t.category, t.priority, COUNT(t.ticket_id) AS ticket_count "
                "FROM support_tickets t "
                "WHERE t.created_date >= '2026-10-18' "
                "GROUP BY t.category, t.priority "
                "ORDER BY ticket_count DESC LIMIT 12"
            )
        if "region and tier" in goal:
            return (
                "SELECT c.region, c.tier, COUNT(t.ticket_id) AS open_or_escalated "
                "FROM support_tickets t "
                "JOIN customers c ON t.customer_id = c.customer_id "
                "WHERE t.created_date >= '2026-10-18' AND t.status IN ('open', 'escalated') "
                "GROUP BY c.region, c.tier "
                "ORDER BY open_or_escalated DESC LIMIT 12"
            )
        return (
            "SELECT s.carrier, COUNT(t.ticket_id) AS ticket_count "
            "FROM support_tickets t "
            "JOIN orders o ON t.order_id = o.order_id "
            "JOIN shipments s ON o.order_id = s.order_id "
            "WHERE t.created_date >= '2026-10-18' AND t.category IN ('shipping_delay', 'refund_request') "
            "GROUP BY s.carrier "
            "ORDER BY ticket_count DESC LIMIT 8"
        )

    def synthesize_report(
        self,
        question: str,
        evidence_bundle: list[dict[str, Any]],
    ) -> dict[str, Any]:
        scenario = self._detect_scenario(question)
        by_id = {item["query_id"]: item.get("rows", []) for item in evidence_bundle}

        if scenario == "payments":
            q1 = by_id.get("Q1", [])
            q2 = by_id.get("Q2", [])
            q3 = by_id.get("Q3", [])
            top_gw = q1[0] if q1 else {}
            top_err = q2[0] if q2 else {}
            hi = next((r for r in q3 if r.get("value_band") == "high_value_250_plus"), {})
            return {
                "executive_summary": (
                    f"Payment failures during Oct 20-27 were concentrated on {top_gw.get('gateway', 'PayFast')} "
                    f"{top_gw.get('method', 'card')} transactions ({top_gw.get('failed_tx', 0)} failed out of "
                    f"{top_gw.get('total_tx', 0)}, {top_gw.get('failure_pct', 0)}%)."
                ),
                "root_cause": (
                    f"The dominant failure mode is {top_err.get('error_code', 'gateway_timeout')} on "
                    f"{top_err.get('gateway', 'PayFast')}, blocking ${top_err.get('blocked_usd', 0)} "
                    f"across {top_err.get('failed_tx', 0)} transactions — heavily skewed toward orders >= $250 "
                    f"({hi.get('failure_pct', 0)}% failure rate)."
                ),
                "findings": [
                    {
                        "claim": (
                            f"{top_gw.get('gateway', 'PayFast')} ({top_gw.get('method', 'card')}) recorded "
                            f"{top_gw.get('failed_tx', 0)} failures ({top_gw.get('failure_pct', 0)}% failure rate)."
                        ),
                        "citations": ["Q1"],
                        "impact": "high",
                    },
                    {
                        "claim": (
                            f"Error '{top_err.get('error_code', 'gateway_timeout')}' accounted for "
                            f"{top_err.get('failed_tx', 0)} failures (${top_err.get('blocked_usd', 0)} blocked)."
                        ),
                        "citations": ["Q2"],
                        "impact": "high",
                    },
                    {
                        "claim": (
                            f"On PayFast card orders >= $250, {hi.get('failed_tx', 0)} of {hi.get('total_tx', 0)} "
                            f"attempts failed ({hi.get('failure_pct', 0)}%)."
                        ),
                        "citations": ["Q3"],
                        "impact": "high",
                    },
                ],
                "recommendations": [
                    "Fail over PayFast card transactions >= $250 to Stripe until PayFast latency resolves.",
                    "Add circuit-breaker alerts on gateway_timeout rate > 5% over rolling 10-minute windows.",
                ],
                "limitations": [
                    "Correlation is based on date-window aggregates; confirm against gateway webhook latency logs."
                ],
            }

        if scenario == "tickets":
            q1 = by_id.get("Q1", [])
            q2 = by_id.get("Q2", [])
            q3 = by_id.get("Q3", [])
            top_cat = q1[0] if q1 else {}
            top_seg = q2[0] if q2 else {}
            top_car = q3[0] if q3 else {}
            return {
                "executive_summary": (
                    f"Elevated support tickets since Oct 18 are led by {top_cat.get('category', 'shipping_delay')} "
                    f"({top_cat.get('priority', 'high')} priority, {top_cat.get('ticket_count', 0)} tickets)."
                ),
                "root_cause": (
                    f"Unresolved/escalated backlog is concentrated in {top_seg.get('region', 'West')} "
                    f"{top_seg.get('tier', 'pro')} customers ({top_seg.get('open_or_escalated', 0)} tickets), "
                    f"strongly linked to carrier {top_car.get('carrier', 'SwiftShip')} "
                    f"({top_car.get('ticket_count', 0)} shipping/refund tickets)."
                ),
                "findings": [
                    {
                        "claim": (
                            f"Top category/priority pair: {top_cat.get('category')} / {top_cat.get('priority')} "
                            f"with {top_cat.get('ticket_count', 0)} tickets."
                        ),
                        "citations": ["Q1"],
                        "impact": "high",
                    },
                    {
                        "claim": (
                            f"{top_seg.get('region')} {top_seg.get('tier')} accounts hold "
                            f"{top_seg.get('open_or_escalated', 0)} open or escalated tickets."
                        ),
                        "citations": ["Q2"],
                        "impact": "high",
                    },
                    {
                        "claim": (
                            f"Carrier {top_car.get('carrier')} is tied to {top_car.get('ticket_count', 0)} "
                            "shipping_delay/refund_request tickets."
                        ),
                        "citations": ["Q3"],
                        "impact": "medium",
                    },
                ],
                "recommendations": [
                    "Route West pro/enterprise shipping_delay tickets to a dedicated SLA recovery queue.",
                    "Proactively notify affected SwiftShip West orders before customers open tickets.",
                ],
                "limitations": [
                    "Tickets without an order_id are excluded from the carrier join in Q3."
                ],
            }

        # Default: refunds scenario
        q1 = by_id.get("Q1", [])
        q2 = by_id.get("Q2", [])
        q3 = by_id.get("Q3", [])
        q4 = by_id.get("Q4", [])
        top_pair = q1[0] if q1 else {}
        top_reason = q2[0] if q2 else {}
        top_sku = q3[0] if q3 else {}
        base = next((r for r in q4 if r.get("period") == "baseline_oct_01_14"), {})
        inc = next((r for r in q4 if r.get("period") == "incident_oct_15_31"), {})
        return {
            "executive_summary": (
                f"Refunds surged from {base.get('refund_count', 0)} (${base.get('refunded_usd', 0)}) in Oct 1-14 "
                f"to {inc.get('refund_count', 0)} (${inc.get('refunded_usd', 0)}) in Oct 15-31, driven overwhelmingly "
                f"by carrier {top_pair.get('carrier', 'SwiftShip')} in the {top_pair.get('region', 'West')} region."
            ),
            "root_cause": (
                f"{top_pair.get('region', 'West')} orders shipped via {top_pair.get('carrier', 'SwiftShip')} "
                f"averaged {top_pair.get('avg_delivery_days', 0)} delivery days and generated "
                f"{top_pair.get('refund_count', 0)} refunds (${top_pair.get('refunded_usd', 0)}), primarily for "
                f"'{top_reason.get('reason', 'late_delivery')}'. SKU {top_sku.get('sku', 'EL-401')} "
                f"({top_sku.get('product_name', 'AeroSound Wireless Headset')}) represents the largest single product exposure."
            ),
            "findings": [
                {
                    "claim": (
                        f"{top_pair.get('region')} + {top_pair.get('carrier')} accounted for "
                        f"{top_pair.get('refund_count', 0)} refunds (${top_pair.get('refunded_usd', 0)}) "
                        f"with {top_pair.get('avg_delivery_days', 0)} average delivery days."
                    ),
                    "citations": ["Q1"],
                    "impact": "high",
                },
                {
                    "claim": (
                        f"Top refund driver: '{top_reason.get('reason')}' on {top_reason.get('carrier_group')} "
                        f"({top_reason.get('refund_count', 0)} refunds, ${top_reason.get('refunded_usd', 0)})."
                    ),
                    "citations": ["Q2"],
                    "impact": "high",
                },
                {
                    "claim": (
                        f"SKU {top_sku.get('sku')} ({top_sku.get('product_name')}) had "
                        f"{top_sku.get('refund_orders', 0)} refunded orders totaling ${top_sku.get('refunded_usd', 0)} in West."
                    ),
                    "citations": ["Q3"],
                    "impact": "high",
                },
                {
                    "claim": (
                        f"Incident period refunds rose from {base.get('refund_count', 0)} to "
                        f"{inc.get('refund_count', 0)} (${base.get('refunded_usd', 0)} -> ${inc.get('refunded_usd', 0)})."
                    ),
                    "citations": ["Q4"],
                    "impact": "medium",
                },
            ],
            "recommendations": [
                "Temporarily reroute West region shipments from SwiftShip to FastFreight or NorthStar.",
                "Audit packaging protection for EL-401 (AeroSound Wireless Headset) to curb damaged-in-transit claims.",
                "Open an SLA credit review with SwiftShip covering delayed West deliveries since 2026-10-15.",
            ],
            "limitations": [
                "Orders marked is_deleted = 1 are excluded consistently across queries.",
                "Observation confirms carrier-region correlation; hub-level root cause requires SwiftShip scan logs.",
            ],
        }


def create_llm_client(settings: Settings, dialect: str = "sqlite", simulate_repairs: bool = True) -> LLMClient:
    if settings.llm_provider == "openai":
        return OpenAICompatibleLLMClient(settings)
    return MockLLMClient(dialect=dialect, simulate_repairs=simulate_repairs)
