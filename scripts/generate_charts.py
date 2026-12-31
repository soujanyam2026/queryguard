"""Generate portfolio-ready visualizations from live QueryGuard evaluation & DB data."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd


def generate_eval_chart(eval_json_path: Path, out_path: Path) -> None:
    data = json.loads(eval_json_path.read_text(encoding="utf-8"))

    labels = [
        "Adversarial SQL\nBlock Rate",
        "Benign SQL\nPass Rate",
        "First-Pass\nQuery Success",
        "Post-Repair\nQuery Success",
        "Avg Schema\nTable Pruning",
    ]
    avg_pruning = sum(s["schema_reduction_pct"] for s in data["scenarios"]) / len(data["scenarios"])
    values = [
        data["adversarial_block_rate_pct"],
        round(100.0 - data["false_positive_rate_pct"], 1),
        data["first_pass_success_pct"],
        data["final_success_after_repair_pct"],
        round(avg_pruning, 1),
    ]
    colors = ["#2563eb", "#059669", "#f59e0b", "#10b981", "#6366f1"]

    fig, ax = plt.subplots(figsize=(9.5, 4.6), dpi=160)
    bars = ax.bar(labels, values, color=colors, width=0.58, edgecolor="#1e293b", linewidth=0.6)
    ax.set_ylim(0, 114)
    ax.set_ylabel("Percentage (%)", fontsize=10, fontweight="bold")
    ax.set_title("QueryGuard Safety, Retrieval & Self-Healing Evaluation Metrics", fontsize=12, fontweight="bold", pad=12)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.set_axisbelow(True)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)

    for bar, val in zip(bars, values):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            val + 2.2,
            f"{val:.1f}%",
            ha="center",
            va="bottom",
            fontsize=10,
            fontweight="bold",
            color="#0f172a",
        )

    plt.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def generate_refund_anomaly_chart(db_path: Path, out_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    query = """
        SELECT c.region, s.carrier, COUNT(r.refund_id) AS refund_count,
               ROUND(AVG(s.delivery_days), 2) AS avg_delivery_days
        FROM refunds r
        JOIN orders o ON r.order_id = o.order_id
        JOIN customers c ON o.customer_id = c.customer_id
        JOIN shipments s ON o.order_id = s.order_id
        WHERE r.refund_date >= '2026-10-15' AND o.is_deleted = 0
        GROUP BY c.region, s.carrier
        ORDER BY c.region, s.carrier
    """
    df = pd.read_sql_query(query, conn)
    conn.close()

    pivot_cnt = df.pivot(index="region", columns="carrier", values="refund_count").fillna(0)
    pivot_days = df.pivot(index="region", columns="carrier", values="avg_delivery_days").fillna(0)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.4), dpi=160)
    palette = ["#94a3b8", "#3b82f6", "#64748b", "#ef4444"]

    pivot_cnt.plot(kind="bar", ax=ax1, color=palette, edgecolor="#1e293b", linewidth=0.5)
    ax1.set_title("Refund Count by Region & Carrier (Oct 15–31)", fontsize=11, fontweight="bold")
    ax1.set_ylabel("Refunds", fontsize=10)
    ax1.set_xlabel("Region", fontsize=10)
    ax1.tick_params(axis="x", rotation=0)
    ax1.grid(axis="y", linestyle="--", alpha=0.35)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    pivot_days.plot(kind="bar", ax=ax2, color=palette, edgecolor="#1e293b", linewidth=0.5)
    ax2.axhline(3.0, color="#0f172a", linestyle="--", linewidth=1.1, label="3-day SLA target")
    ax2.set_title("Avg Delivery Days by Region & Carrier", fontsize=11, fontweight="bold")
    ax2.set_ylabel("Days", fontsize=10)
    ax2.set_xlabel("Region", fontsize=10)
    ax2.tick_params(axis="x", rotation=0)
    ax2.legend(fontsize=8)
    ax2.grid(axis="y", linestyle="--", alpha=0.35)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    plt.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    generate_eval_chart(Path("docs/eval_results.json"), Path("docs/architecture_eval.png"))
    generate_refund_anomaly_chart(Path("data/ops_demo.db"), Path("docs/incident_refund_spike.png"))
    print("Generated docs/architecture_eval.png and docs/incident_refund_spike.png")


if __name__ == "__main__":
    main()
