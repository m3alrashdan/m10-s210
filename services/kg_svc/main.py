"""kg_svc — decomposed Knowledge-Graph microservice (Lab `/kg/query`).

One container, one path operation (`POST /kg/query`). Translates a
natural-language question into a Cypher query and returns matching rows.

Neo4j is optional for the stretch (Task 4), so persistence is stubbed
with a tiny in-memory graph loaded at startup. To wire a real backend,
read NEO4J_URI in the lifespan and replace `_query_graph`; the response
shape stays identical so the coordinator does not change.
"""
import logging
import os
from contextlib import asynccontextmanager
from typing import List

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("kg_svc")

RESOURCES: dict = {}

# Stub graph: recipe -> cuisine / ingredients. Stands in for Neo4j.
RECIPES = [
    {"recipe": "Mapo Tofu", "cuisine": "Sichuan", "ingredients": ["tofu", "ginger", "chili"]},
    {"recipe": "Margherita Pizza", "cuisine": "Italian", "ingredients": ["basil", "tomato"]},
    {"recipe": "Green Curry", "cuisine": "Thai", "ingredients": ["ginger", "basil", "coconut"]},
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info('{"event": "startup", "service": "kg_svc"}')
    # A real deployment connects to Neo4j here using NEO4J_URI.
    RESOURCES["uri"] = os.environ.get("NEO4J_URI", "stub://in-memory")
    RESOURCES["recipes"] = RECIPES
    yield
    RESOURCES.clear()
    logger.info('{"event": "shutdown", "service": "kg_svc"}')


app = FastAPI(title="kg_svc", lifespan=lifespan)


class KGQueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)


class KGQueryResponse(BaseModel):
    cypher: str
    rows: List[dict]
    count: int
    service: str = "kg_svc"


@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc):
    logger.error('{"event": "error", "service": "kg_svc", "detail": "%s"}', exc)
    return JSONResponse(status_code=500, content={"error": "internal_error", "service": "kg_svc"})


def _query_graph(question: str) -> List[dict]:
    q = question.lower()
    rows = [
        r
        for r in RESOURCES["recipes"]
        if r["cuisine"].lower() in q or any(ing in q for ing in r["ingredients"])
    ]
    return rows


@app.post("/kg/query", response_model=KGQueryResponse)
async def kg_query(req: KGQueryRequest) -> KGQueryResponse:
    if "recipes" not in RESOURCES:
        raise HTTPException(status_code=503, detail={"error": "graph not loaded", "service": "kg_svc"})
    rows = _query_graph(req.question)
    cypher = "MATCH (r:Recipe)-[:HAS_INGREDIENT]->(i) WHERE ... RETURN r, i"
    return KGQueryResponse(cypher=cypher, rows=rows, count=len(rows))


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "kg_svc", "ready": "recipes" in RESOURCES}
