"""Multi-service coordinator — Stretch Thu (Honors Track).

The coordinator exposes a single POST /answer endpoint. On each call it:
1. Calls the classifier service to identify which downstream service(s)
   should answer the question.
2. Fans out to the selected service(s) via httpx.AsyncClient with a
   per-call timeout (5 s default; RAG gets 10 s because generation
   dominates its latency).
3. Aggregates the responses and returns a single AnswerResponse.
4. If any upstream returns a 5xx or times out, the coordinator returns
   200 with `partial: true` and a per-service attribution payload —
   never a 5xx that would lose the working upstream's response.
5. If *every* chosen upstream fails, returns 503 with structured detail.

This is the multi-agent capstone scaffold: the classifier is the
"tool selection" step; this coordinator is the orchestration layer that
routes between tools and degrades around their failure modes.
"""
import asyncio
import json
import logging
import os
import time

import httpx
from fastapi import FastAPI, HTTPException

# Support both import styles: `coordinator.main` (tests / `uvicorn
# coordinator.main:app`) and top-level `main` (the container runs
# `uvicorn main:app` from inside /app).
try:
    from .models import AnswerRequest, AnswerResponse
    from .upstream import call_upstream
except ImportError:  # pragma: no cover - container import path
    from models import AnswerRequest, AnswerResponse
    from upstream import call_upstream

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
logger = logging.getLogger("coordinator")

# Downstream endpoints are configured by env var so the same image runs
# under Compose (service-name DNS) or locally (localhost ports). Internal
# Compose calls use each container's port 8000.
CLASSIFIER_URL = os.environ.get("CLASSIFIER_URL", "http://classifier_svc:8000")

# service name -> (base URL, path, per-call timeout in seconds).
# RAG gets the longer budget because generation dominates its latency.
SERVICE_ROUTES: dict[str, tuple[str, str, float]] = {
    "nlp_svc": (os.environ.get("NLP_URL", "http://nlp_svc:8000"), "/extract", 5.0),
    "kg_svc": (os.environ.get("KG_URL", "http://kg_svc:8000"), "/kg/query", 5.0),
    "rag_svc": (os.environ.get("RAG_URL", "http://rag_svc:8000"), "/rag/answer", 10.0),
}

CLASSIFY_TIMEOUT_S = float(os.environ.get("CLASSIFY_TIMEOUT_S", "5.0"))

app = FastAPI(title="Stretch Thu — Multi-Service Coordinator")


async def _classify(question: str) -> list[dict]:
    """Ask the classifier which downstream service(s) should answer.

    Reads ``response.json()["routes"]`` per the Task 2 contract. A
    classifier that is down or malformed raises HTTPException(503) — the
    coordinator cannot route without it.
    """
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(CLASSIFY_TIMEOUT_S)) as client:
            resp = await client.post(
                f"{CLASSIFIER_URL}/classify", json={"question": question}
            )
            resp.raise_for_status()
            routes = resp.json().get("routes", [])
    except Exception as exc:  # noqa: BLE001
        logger.error(json.dumps({"event": "classify_failed", "error": str(exc)}))
        raise HTTPException(
            status_code=503,
            detail={"error": "classifier unavailable", "cause": str(exc)},
        )
    return routes


@app.post("/answer", response_model=AnswerResponse)
async def answer(req: AnswerRequest) -> AnswerResponse:
    """Classify → fan out → aggregate → respond.

    Returns AnswerResponse. `partial: true` iff at least one chosen
    upstream failed *and* at least one succeeded.
    """
    start = time.perf_counter()

    routes = await _classify(req.question)
    # Preserve order, dedupe, and keep only services we know how to reach.
    selected: list[str] = []
    for route in routes:
        svc = route.get("service")
        if svc in SERVICE_ROUTES and svc not in selected:
            selected.append(svc)

    if not selected:
        raise HTTPException(
            status_code=503,
            detail={"error": "classifier selected no reachable services"},
        )

    # Fan out concurrently — one in-flight call per chosen service, each
    # with its own per-call timeout.
    async def _dispatch(svc: str) -> dict:
        base, path, timeout_s = SERVICE_ROUTES[svc]
        return await call_upstream(
            svc, f"{base}{path}", {"question": req.question}, timeout_s=timeout_s
        )

    outcomes = await asyncio.gather(*(_dispatch(svc) for svc in selected))

    results: dict[str, dict | None] = {}
    responded: list[str] = []
    for outcome in outcomes:
        svc = outcome["service"]
        if outcome["status"] == "ok":
            responded.append(svc)
            results[svc] = outcome.get("payload")
        else:
            results[svc] = None

    total_latency_ms = round((time.perf_counter() - start) * 1000, 2)

    # One structured request log line per inbound /answer. Module 11
    # reads this format: which upstreams were called, which responded,
    # whether the response was partial, and total latency.
    logger.info(
        json.dumps(
            {
                "event": "answer",
                "question": req.question,
                "called": selected,
                "responded": responded,
                "partial": bool(responded) and len(responded) < len(selected),
                "total_latency_ms": total_latency_ms,
            }
        )
    )

    if not responded:
        # Every chosen upstream failed → there is nothing to return.
        raise HTTPException(
            status_code=503,
            detail={
                "error": "all upstreams failed",
                "called": selected,
                "results": results,
            },
        )

    partial = len(responded) < len(selected)
    return AnswerResponse(results=results, partial=partial, responded=responded)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}
