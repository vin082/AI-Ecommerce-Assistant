"""FastAPI microservice for Dual-Corpus Knowledge Ingestion (`ingestion-service`)."""

from __future__ import annotations

from fastapi import FastAPI

from ecom_support.models import KnowledgeChunk, KnowledgeDocumentInput
from ecom_support.storage import ArtifactStore, SupportRepository
from services.ingestion.pipeline import KnowledgeIngestionPipeline

app = FastAPI(title="E-Com Knowledge Ingestion Service", version="0.1.0")
repo = SupportRepository()
artifacts = ArtifactStore()
pipeline = KnowledgeIngestionPipeline(repo=repo, artifacts=artifacts)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "ingestion-service"}


@app.post("/internal/ingest", response_model=list[KnowledgeChunk])
async def ingest_document(doc: KnowledgeDocumentInput) -> list[KnowledgeChunk]:
    return pipeline.ingest_document(doc)
