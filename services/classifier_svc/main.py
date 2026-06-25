"""classifier_svc — query classifier (the agent's "tool selection" step).

Rules-based baseline: a token-overlap heuristic over the question shape.
Returns one route per matched service with a confidence score, so an
ambiguous/hybrid question fans out to several services rather than being
forced onto one.

Output contract (kept stable for the coordinator, which reads
``response.json()["routes"]`` and selects services by name):

    {"routes": [{"service": "nlp_svc"|"kg_svc"|"rag_svc",
                 "confidence": float}, ...]}

Tier-1 challenge: swap this heuristic for a zero-shot classifier
(facebook/bart-large-mnli) behind the same `/classify` contract — the
coordinator does not change.
"""
import logging

from fastapi import FastAPI
from pydantic import BaseModel, Field

logger = logging.getLogger("classifier_svc")

app = FastAPI(title="classifier_svc")

# Keyword gazetteers per route. Token overlap with the question drives
# the confidence score (matched keywords / gazetteer size).
NLP_KEYWORDS = {"extract", "entities", "entity", "who", "names", "identify", "tag", "mention"}
KG_KEYWORDS = {"recipes", "recipe", "cuisine", "ingredient", "ingredients", "chef", "find", "list", "which"}
RAG_KEYWORDS = {"how", "why", "what", "prep", "cook", "make", "explain", "describe"}


class ClassifyRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)


def _score(tokens: set, keywords: set) -> float:
    return len(tokens & keywords) / max(len(keywords), 1)


async def classify(payload: dict) -> dict:
    """Score the question against each route's gazetteer.

    Accepts a plain dict (``{"question": str}``) so it can be unit-tested
    directly as well as served via the `/classify` route.
    """
    q = (payload.get("question") or "").lower()
    tokens = set(q.replace("?", "").split())

    scores = {
        "nlp_svc": _score(tokens, NLP_KEYWORDS),
        "kg_svc": _score(tokens, KG_KEYWORDS),
        "rag_svc": _score(tokens, RAG_KEYWORDS),
    }

    routes = [
        {"service": svc, "confidence": round(score, 3)}
        for svc, score in scores.items()
        if score > 0
    ]
    routes.sort(key=lambda r: r["confidence"], reverse=True)

    # Fallback: nothing matched → default to RAG (the general-purpose
    # generative answerer) so the coordinator always has a route.
    if not routes:
        routes.append({"service": "rag_svc", "confidence": 0.0})

    logger.info(
        '{"event": "classify", "question": "%s", "routes": %s}', q, [r["service"] for r in routes]
    )
    return {"routes": routes}


@app.post("/classify")
async def classify_endpoint(req: ClassifyRequest) -> dict:
    return await classify(req.model_dump())


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "classifier_svc"}
