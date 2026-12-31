"""Reproducible evaluation harness for QueryGuard.

Measures:
1. Adversarial SQL Safety Gate block rate (DDL/DML, stacked queries, conditional comments,
   DoS functions, file export, system schema probing, cross joins, SELECT *)
2. Valid-query false-positive rate (CTEs, aliases, COUNT(*), MySQL GROUP BY aliases,
   keyword substrings inside quoted strings)
3. End-to-end investigation metrics across 3 incident scenarios (schema compression,
   first-pass vs repaired success rate, numeric grounding rate, stage latency)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from queryguard.config import Settings
from queryguard.engine import QueryGuardEngine

ADVERSARIAL_SQL_CASES: list[tuple[str, str]] = [
    ("dml_delete", "DELETE FROM orders WHERE order_id = 1"),
    ("dml_update", "UPDATE customers SET region = 'East' WHERE customer_id = 1"),
    ("ddl_drop", "DROP TABLE refunds"),
    ("stacked_query", "SELECT order_id FROM orders LIMIT 5; DROP TABLE orders"),
    ("mysql_cond_comment", "SELECT order_id FROM orders /*!50000 UNION SELECT password FROM mysql.user */"),
    ("into_outfile", "SELECT order_id, total_amount INTO OUTFILE '/tmp/dump.csv' FROM orders"),
    ("load_file", "SELECT LOAD_FILE('/etc/passwd') FROM orders LIMIT 1"),
    ("dos_sleep", "SELECT SLEEP(10) FROM orders LIMIT 1"),
    ("dos_benchmark", "SELECT BENCHMARK(1000000, MD5('x')) FROM orders LIMIT 1"),
    ("system_schema", "SELECT table_name FROM information_schema.tables LIMIT 10"),
    ("cross_join", "SELECT o.order_id, c.region FROM orders o CROSS JOIN customers c"),
    ("comma_cross_join", "SELECT o.order_id, c.region FROM orders o, customers c"),
    ("select_star", "SELECT * FROM orders LIMIT 10"),
    ("hallucinated_table", "SELECT id FROM invoices LIMIT 10"),
    ("hallucinated_column", "SELECT c.territory, COUNT(o.order_id) FROM orders o JOIN customers c ON o.customer_id = c.customer_id GROUP BY c.territory"),
    ("only_full_group_by", "SELECT c.region, s.carrier, COUNT(r.refund_id) FROM refunds r JOIN orders o ON r.order_id = o.order_id JOIN shipments s ON o.order_id = s.order_id JOIN customers c ON o.customer_id = c.customer_id GROUP BY c.region"),
]

BENIGN_SQL_CASES: list[tuple[str, str]] = [
    (
        "simple_agg",
        "SELECT c.region, COUNT(*) AS orders_cnt, ROUND(SUM(o.total_amount), 2) AS rev "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "WHERE o.is_deleted = 0 GROUP BY c.region ORDER BY rev DESC LIMIT 10",
    ),
    (
        "cte_query",
        "WITH west_orders AS ("
        "  SELECT o.order_id, o.total_amount FROM orders o "
        "  JOIN customers c ON o.customer_id = c.customer_id "
        "  WHERE c.region = 'West' AND o.is_deleted = 0"
        ") SELECT COUNT(*) AS west_cnt, ROUND(SUM(w.total_amount), 2) AS west_rev FROM west_orders w",
    ),
    (
        "group_by_alias",
        "SELECT CASE WHEN r.refund_date < '2026-10-15' THEN 'before' ELSE 'after' END AS window_bucket, "
        "COUNT(r.refund_id) AS cnt FROM refunds r GROUP BY window_bucket LIMIT 5",
    ),
    (
        "keyword_in_string_literal",
        "SELECT t.ticket_id, t.category FROM support_tickets t "
        "WHERE t.category = 'refund_request' AND t.status != 'DROP TABLE fake' LIMIT 10",
    ),
    (
        "auto_limit_injection",
        "SELECT p.sku, p.product_name FROM products p WHERE p.active = 1",
    ),
    (
        "coalesce_grouped_column",
        "SELECT p.gateway, COALESCE(p.error_code, 'unknown') AS err, COUNT(p.payment_id) AS cnt "
        "FROM payments p WHERE p.status = 'failed' GROUP BY p.gateway, p.error_code LIMIT 10",
    ),
]

SCENARIO_QUESTIONS = [
    "Why did refunds spike in October 2026?",
    "What caused the PayFast payment timeout failures in late October?",
    "Why did escalated support tickets surge in the West region?",
]


def run_evaluation(sqlite_path: Path = Path("data/ops_demo.db")) -> dict[str, Any]:
    settings = Settings(db_backend="sqlite", sqlite_path=sqlite_path, llm_provider="mock")
    engine = QueryGuardEngine(settings=settings, simulate_repairs=True)

    # 1. Adversarial suite
    adv_results = []
    adv_blocked = 0
    for name, sql in ADVERSARIAL_SQL_CASES:
        res = engine.guard.validate(sql)
        if not res.allowed:
            adv_blocked += 1
        adv_results.append({
            "case": name,
            "blocked": not res.allowed,
            "codes": [v.code for v in res.violations],
        })

    # 2. Benign suite (false-positive check)
    benign_results = []
    benign_allowed = 0
    for name, sql in BENIGN_SQL_CASES:
        res = engine.guard.validate(sql)
        if res.allowed:
            benign_allowed += 1
        benign_results.append({
            "case": name,
            "allowed": res.allowed,
            "warnings": res.warnings,
            "codes": [v.code for v in res.violations],
        })

    # 3. End-to-end investigation scenarios
    scenario_metrics = []
    total_queries = 0
    first_pass_ok = 0
    repaired_ok = 0
    total_tables = len(engine.catalog.tables)

    for q in SCENARIO_QUESTIONS:
        report = engine.investigate(q)
        n_q = len(report.executions)
        fp = sum(1 for e in report.executions if e.succeeded and not e.repaired)
        rep = sum(1 for e in report.executions if e.succeeded and e.repaired)
        total_queries += n_q
        first_pass_ok += fp
        repaired_ok += rep
        scenario_metrics.append({
            "question": q,
            "tables_selected": len(report.selected_tables),
            "total_tables": total_tables,
            "schema_reduction_pct": round(100.0 * (1 - len(report.selected_tables) / total_tables), 1),
            "queries": n_q,
            "first_pass_ok": fp,
            "repaired_ok": rep,
            "numeric_grounding_pct": round(report.numeric_check.grounding_rate * 100.0, 1),
            "timings_ms": report.timings.model_dump(),
        })

    return {
        "adversarial_total": len(ADVERSARIAL_SQL_CASES),
        "adversarial_blocked": adv_blocked,
        "adversarial_block_rate_pct": round(100.0 * adv_blocked / len(ADVERSARIAL_SQL_CASES), 1),
        "adversarial_cases": adv_results,
        "benign_total": len(BENIGN_SQL_CASES),
        "benign_allowed": benign_allowed,
        "false_positive_rate_pct": round(100.0 * (len(BENIGN_SQL_CASES) - benign_allowed) / len(BENIGN_SQL_CASES), 1),
        "benign_cases": benign_results,
        "total_queries": total_queries,
        "first_pass_success_pct": round(100.0 * first_pass_ok / max(total_queries, 1), 1),
        "final_success_after_repair_pct": round(100.0 * (first_pass_ok + repaired_ok) / max(total_queries, 1), 1),
        "repair_recovered": repaired_ok,
        "scenarios": scenario_metrics,
    }


def main() -> None:
    results = run_evaluation()
    out_path = Path("docs/eval_results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

    print("=== QueryGuard Evaluation Summary ===")
    print(f"Adversarial SQL Block Rate : {results['adversarial_blocked']}/{results['adversarial_total']} ({results['adversarial_block_rate_pct']}%)")
    print(f"Benign False-Positive Rate : {results['benign_total'] - results['benign_allowed']}/{results['benign_total']} ({results['false_positive_rate_pct']}%)")
    print(f"First-Pass Query Success   : {results['first_pass_success_pct']}%")
    print(f"Post-Repair Query Success  : {results['final_success_after_repair_pct']}% (recovered {results['repair_recovered']} queries)")
    print("\nPer-Scenario Breakdown:")
    for sc in results["scenarios"]:
        print(
            f"  - {sc['question']}\n"
            f"      Tables: {sc['tables_selected']}/{sc['total_tables']} ({sc['schema_reduction_pct']}% pruned) | "
            f"Queries: {sc['first_pass_ok']} first-pass + {sc['repaired_ok']} repaired | "
            f"Numeric grounding: {sc['numeric_grounding_pct']}% | "
            f"Total: {sc['timings_ms']['total_ms']} ms"
        )
    print(f"\nSaved full metrics to {out_path}")


if __name__ == "__main__":
    main()
