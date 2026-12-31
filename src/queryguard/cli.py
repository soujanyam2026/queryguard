"""Rich CLI interface for QueryGuard."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from queryguard.config import Settings
from queryguard.engine import QueryGuardEngine

app = typer.Typer(
    name="queryguard",
    help="Safe multi-stage LLM root-cause investigation engine for MySQL.",
    add_completion=False,
)
console = Console()


@app.command()
def investigate(
    question: str = typer.Argument(..., help="Operational incident question to investigate."),
    backend: Optional[str] = typer.Option(None, help="Override QG_DB_BACKEND (sqlite|mysql)."),
    provider: Optional[str] = typer.Option(None, help="Override QG_LLM_PROVIDER (mock|openai)."),
    export_json: Optional[Path] = typer.Option(None, help="Optional path to save full JSON trace."),
    show_sql: bool = typer.Option(True, help="Print final SQL and repair attempts for each query."),
) -> None:
    """Run a full 5-stage root-cause investigation against MySQL or the local SQLite mirror."""
    base = Settings.from_env()
    settings = Settings(
        **{
            **base.__dict__,
            "db_backend": backend or base.db_backend,
            "llm_provider": provider or base.llm_provider,
        }
    )
    engine = QueryGuardEngine(settings=settings)
    report = engine.investigate(question)

    console.print(
        Panel.fit(
            f"[bold cyan]QueryGuard Root-Cause Investigation[/bold cyan]\n"
            f"[dim]Backend:[/dim] {report.backend}   "
            f"[dim]LLM:[/dim] {report.llm_provider}   "
            f"[dim]Total:[/dim] {report.timings.total_ms:.1f} ms",
            border_style="cyan",
        )
    )
    console.print(f"[bold]Question:[/bold] {report.question}\n")
    console.print(f"[bold]Selected Schema Subgraph ({len(report.selected_tables)}/{len(engine.catalog.tables)} tables):[/bold] {', '.join(report.selected_tables)}")
    if report.join_paths:
        console.print("[dim]FK Join Paths:[/dim] " + " | ".join(report.join_paths))

    console.print("\n[bold underline]Execution Trace & Self-Healing Loop[/bold underline]")
    trace_tbl = Table(show_header=True, header_style="bold magenta")
    trace_tbl.add_column("ID", width=4)
    trace_tbl.add_column("Hypothesis", min_width=24)
    trace_tbl.add_column("Attempts", justify="center", width=10)
    trace_tbl.add_column("Status", width=16)
    trace_tbl.add_column("Rows", justify="right", width=6)
    trace_tbl.add_column("Time (ms)", justify="right", width=10)

    for ex in report.executions:
        if ex.succeeded and ex.repaired:
            status = "[yellow]REPAIRED OK[/yellow]"
        elif ex.succeeded:
            status = "[green]OK[/green]"
        else:
            status = "[red]FAILED[/red]"
        trace_tbl.add_row(
            ex.query_id,
            ex.hypothesis_title,
            str(len(ex.attempts)),
            status,
            str(ex.row_count),
            f"{ex.duration_ms:.2f}",
        )
    console.print(trace_tbl)

    if show_sql:
        for ex in report.executions:
            for att in ex.attempts:
                if att.status != "succeeded":
                    console.print(
                        f"  [yellow]↻ {ex.query_id} attempt #{att.attempt_number} ({att.status})[/yellow] "
                        f"[dim]{att.error_code}:[/dim] {(att.error_message or '').splitlines()[0]}"
                    )

    console.print(
        Panel(
            f"[bold]Executive Summary[/bold]\n{report.executive_summary}\n\n"
            f"[bold]Root Cause[/bold]\n{report.root_cause}",
            border_style="green",
            title="Verified Diagnosis",
        )
    )

    console.print("[bold]Key Findings (Citation-Grounded)[/bold]")
    for f in report.findings:
        cites = ", ".join(f.citations)
        console.print(f"  • [{cites}] ({f.impact}) {f.claim}")

    console.print("\n[bold]Recommended Actions[/bold]")
    for rec in report.recommendations:
        console.print(f"  → {rec}")

    nc = report.numeric_check
    console.print(
        f"\n[dim]Numeric grounding check: {nc.grounded_numbers}/{nc.total_numbers_checked} "
        f"({nc.grounding_rate * 100:.1f}%) numbers verified against query results.[/dim]"
    )

    if export_json:
        export_json.parent.mkdir(parents=True, exist_ok=True)
        export_json.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        console.print(f"[green]Saved JSON report to {export_json}[/green]")


@app.command()
def schema() -> None:
    """Inspect the live database schema and foreign-key join graph."""
    settings = Settings.from_env()
    engine = QueryGuardEngine(settings=settings)
    tbl = Table(title=f"Schema Catalog: {engine.catalog.database} ({engine.catalog.dialect})")
    tbl.add_column("Table", style="cyan")
    tbl.add_column("Rows (est.)", justify="right")
    tbl.add_column("Columns")
    for tname, tinfo in sorted(engine.catalog.tables.items()):
        cols = ", ".join(c.name for c in tinfo.columns)
        tbl.add_row(tname, f"{tinfo.row_count_estimate:,}", cols)
    console.print(tbl)
    console.print(f"\n[bold]Foreign Keys ({len(engine.catalog.foreign_keys)}):[/bold]")
    for fk in engine.catalog.foreign_keys:
        console.print(f"  {fk.source_table}.{fk.source_column} → {fk.target_table}.{fk.target_column}")


@app.command()
def validate(sql: str = typer.Argument(..., help="SQL query to run through QueryGuard SQLGuard.")) -> None:
    """Run a SQL query through the safety, dialect, and schema validator without executing it."""
    settings = Settings.from_env()
    engine = QueryGuardEngine(settings=settings)
    result = engine.guard.validate(sql)
    if result.allowed:
        console.print("[bold green]ALLOWED[/bold green]")
        console.print(result.sanitized_sql)
        if result.warnings:
            console.print("[yellow]Warnings:[/yellow] " + "; ".join(result.warnings))
    else:
        console.print("[bold red]BLOCKED[/bold red]")
        for v in result.violations:
            console.print(f"  [red][{v.code}][/red] {v.message}")
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
