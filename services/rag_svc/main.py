"""rag_svc — decomposed Retrieval-Augmented-Generation microservice
(Lab `/rag/answer`).

One container, one path operation (`POST /rag/answer`). Retrieves the
top chunks for a question and composes a grounded, cited answer.

Weaviate + a generator model are optional for the stretch (Task 4), so
both are stubbed: retrieval is a keyword score over an in-memory corpus
loaded at startup, and "generation" is a template. This keeps the stack
inside the 16 GB budget. Wire WEAVIATE_URL and a model server in the
lifespan to restore Lab parity; the response shape is unchanged.

The coordinator grants this service the longer (10 s) per-call timeout
because generation dominates RAG latency.
"""
import logging
import os
from contextlib import asynccontextmanager
from typing import List

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("rag_svc")

RESOURCES: dict = {}

# Stub corpus: stands in for the Weaviate vector store.
CORPUS = [
    {"chunk_id": 1, "text": "Mince ginger finely and bloom it in hot oil before adding aromatics."},
    {"chunk_id": 2, "text": "Sichuan cooking balances numbing peppercorn heat with chili oil."},
    {"chunk_id": 3, "text": "Fresh basil is added off the heat to preserve its aroma."},
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info('{"event": "startup", "service": "rag_svc"}')
    # A real deployment connects to Weaviate / a generator model here.
    RESOURCES["store"] = os.environ.get("WEAVIATE_URL", "stub://in-memory")
    RESOURCES["corpus"] = CORPUS
    yield
    RESOURCES.clear()
    logger.info('{"event": "shutdown", "service": "rag_svc"}')


app = FastAPI(title="rag_svc", lifespan=lifespan)


class RAGRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)


class Citation(BaseModel):
    chunk_id: int
    score: float


class RAGResponse(BaseModel):
    answer: str
    citations: List[Citation]
    confidence: float
    service: str = "rag_svc"


@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc):
    logger.error('{"event": "error", "service": "rag_svc", "detail": "%s"}', exc)
    return JSONResponse(status_code=500, content={"error": "internal_error", "service": "rag_svc"})


def _retrieve(question: str) -> List[dict]:
    q_tokens = set(question.lower().replace("?", "").split())
    scored = []
    for chunk in RESOURCES["corpus"]:
        overlap = len(q_tokens & set(chunk["text"].lower().split()))
        if overlap:
            scored.append({"chunk_id": chunk["chunk_id"], "score": round(overlap / len(q_tokens), 3)})
    scored.sort(key=lambda c: c["score"], reverse=True)
    return scored[:3]


@app.post("/rag/answer", response_model=RAGResponse)
async def rag_answer(req: RAGRequest) -> RAGResponse:
    if "corpus" not in RESOURCES:
        raise HTTPException(status_code=503, detail={"error": "store not loaded", "service": "rag_svc"})
    hits = _retrieve(req.question)
    if hits:
        cited = " ".join(f"[{h['chunk_id']}]" for h in hits)
        answer = f"Grounded answer assembled from retrieved context {cited}."
        confidence = round(min(0.99, sum(h["score"] for h in hits)), 3)
    else:
        answer = "No supporting context was retrieved for this question."
        confidence = 0.0
    citations = [Citation(**h) for h in hits]
    return RAGResponse(answer=answer, citations=citations, confidence=confidence)


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "rag_svc", "ready": "corpus" in RESOURCES}
