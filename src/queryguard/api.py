"""Minimal FastAPI wrapper exposing QueryGuard as a JSON service."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from queryguard.config import Settings
from queryguard.engine import QueryGuardEngine
from queryguard.models import GuardResult, InvestigationReport

app = FastAPI(
    title="QueryGuard API",
    description="Safe multi-stage LLM root-cause investigation engine for MySQL.",
    version="0.1.0",
)


class InvestigateRequest(BaseModel):
    question: str = Field(..., min_length=5, examples=["Why did refunds spike in October 2026?"])


class ValidateSQLRequest(BaseModel):
    sql: str = Field(..., min_length=1)


@app.get("/health")
def health() -> dict[str, str]:
    settings = Settings.from_env()
    return {"status": "ok", "backend": settings.db_backend, "llm_provider": settings.llm_provider}


@app.post("/investigate", response_model=InvestigationReport)
def investigate(req: InvestigateRequest) -> InvestigationReport:
    try:
        engine = QueryGuardEngine(settings=Settings.from_env())
        return engine.investigate(req.question)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/validate-sql", response_model=GuardResult)
def validate_sql(req: ValidateSQLRequest) -> GuardResult:
    try:
        engine = QueryGuardEngine(settings=Settings.from_env())
        return engine.guard.validate(req.sql)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
