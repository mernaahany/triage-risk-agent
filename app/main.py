from fastapi import FastAPI

from app.api.diagnostics import router as diagnostics_router
from app.api.health import router as health_router
from app.api.github_webhook import router as github_router
from app.api.triage import router as triage_router

app = FastAPI(title="Triage Agent", version="1.0.0")

app.include_router(health_router)
app.include_router(diagnostics_router)
app.include_router(github_router)
app.include_router(triage_router)
