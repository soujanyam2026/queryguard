"""End-to-end tests for schema graph retrieval, repair loop, cycle detection, and numeric grounding."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from queryguard.config import Settings
from queryguard.engine import QueryGuardEngine
from queryguard.llm_client import LLMClient
from queryguard.models import QueryExecution
from queryguard.synthesizer import verify_numeric_grounding


@pytest.fixture(scope="module")
def seeded_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("qg") / "test_ops.db"
    seed_file = Path(__file__).resolve().parents[1] / "data" / "seed.py"
    spec = importlib.util.spec_from_file_location("qg_seed", seed_file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    data = mod._generate_dataset(seed=42, n_customers=220, n_orders=900)
    mod.seed_sqlite(db_path, data)
    return db_path


def test_schema_graph_prunes_unrelated_tables(seeded_db_path: Path) -> None:
    engine = QueryGuardEngine(Settings(db_backend="sqlite", sqlite_path=seeded_db_path))
    tables, join_paths = engine.retriever.retrieve_subgraph("Why did PayFast payment timeouts spike?")
    assert "payments" in tables
    assert "marketing_campaigns" not in tables
    assert "warehouse_inventory" not in tables
    assert len(tables) < len(engine.catalog.tables)


def test_refund_investigation_repairs_hallucination_and_casing(seeded_db_path: Path) -> None:
    engine = QueryGuardEngine(
        Settings(db_backend="sqlite", sqlite_path=seeded_db_path, llm_provider="mock"),
        simulate_repairs=True,
    )
    report = engine.investigate("Why did refunds spike in October 2026?")
    assert len(report.executions) == 4
    assert all(e.succeeded for e in report.executions)

    # Q1 should have caught hallucinated column c.territory and repaired on attempt 2
    q1 = report.executions[0]
    assert q1.repaired is True
    assert q1.attempts[0].status == "guard_blocked"
    assert q1.attempts[0].error_code == "UNKNOWN_COLUMN"

    # Q3 should have caught lowercase 'west' empty result and repaired on attempt 2
    q3 = report.executions[2]
    assert q3.repaired is True
    assert q3.attempts[0].status == "empty_warning"

    # Root cause must surface the planted SwiftShip + West anomaly
    assert "SwiftShip" in report.root_cause
    assert "West" in report.root_cause
    assert report.numeric_check.grounding_rate == 1.0


def test_cycle_detection_stops_oscillating_llm(seeded_db_path: Path) -> None:
    class StuckLLM(LLMClient):
        provider_name = "stuck-test"

        def plan_investigation(self, question: str, schema_context: str):
            return {
                "question": question,
                "intent_summary": "test",
                "hypotheses": [
                    {
                        "id": "H1",
                        "title": "Stuck query",
                        "rationale": "Trigger cycle detection",
                        "focus_tables": ["orders"],
                        "sql_goal": "broken",
                    }
                ],
            }

        def generate_sql(self, **kwargs) -> str:
            return "SELECT o.nonexistent_col FROM orders o LIMIT 5"

        def synthesize_report(self, question: str, evidence_bundle):
            return {
                "executive_summary": "Unable to complete query.",
                "root_cause": "Cycle stopped.",
                "findings": [],
                "recommendations": [],
                "limitations": [],
            }

    engine = QueryGuardEngine(
        Settings(db_backend="sqlite", sqlite_path=seeded_db_path, max_retries=4),
        llm=StuckLLM(),
    )
    report = engine.investigate("Test cycle detection")
    q1 = report.executions[0]
    assert not q1.succeeded
    assert len(q1.attempts) == 2
    assert q1.attempts[-1].status == "cycle_stopped"


def test_numeric_grounding_flags_hallucinated_figures() -> None:
    executions = [
        QueryExecution(
            query_id="Q1",
            hypothesis_id="H1",
            hypothesis_title="Sample",
            succeeded=True,
            columns=["carrier", "refund_count", "refunded_usd"],
            rows=[{"carrier": "SwiftShip", "refund_count": 72, "refunded_usd": 14820.5}],
            row_count=1,
        )
    ]
    res = verify_numeric_grounding(
        ["SwiftShip had 72 refunds ($14820.50), representing 999 fake units."],
        executions,
    )
    assert res.total_numbers_checked == 3
    assert res.grounded_numbers == 2
    assert "999" in res.ungrounded_numbers
