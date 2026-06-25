"""nlp_svc — decomposed NLP microservice (Module 10 Lab `/extract`).

One container, one path operation (`POST /extract`). Carries its own
copy of the shared concerns (Pydantic models, `/healthz`, structured
errors, lifespan) — that duplication is deliberate and is the point of
the microservice-split lesson.

The Lab's spaCy/transformer entity model is stubbed here with a small
gazetteer loaded at startup so the stack stays inside the 16 GB
hardware budget; swap the lifespan body for a real model load to
restore Lab parity.
"""
import logging
from contextlib import asynccontextmanager
from typing import List

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("nlp_svc")

# Resource populated at startup and shared across requests.
RESOURCES: dict = {}

# Stand-in "entity model": a domain gazetteer mapping surface forms to
# entity types. A real deployment loads a spaCy pipeline here instead.
GAZETTEER = {
    "sichuan": "CUISINE",
    "italian": "CUISINE",
    "thai": "CUISINE",
    "ginger": "INGREDIENT",
    "garlic": "INGREDIENT",
    "basil": "INGREDIENT",
    "chef": "ROLE",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info('{"event": "startup", "service": "nlp_svc"}')
    RESOURCES["gazetteer"] = GAZETTEER
    yield
    RESOURCES.clear()
    logger.info('{"event": "shutdown", "service": "nlp_svc"}')


app = FastAPI(title="nlp_svc", lifespan=lifespan)


class ExtractRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)


class Entity(BaseModel):
    text: str
    label: str


class ExtractResponse(BaseModel):
    entities: List[Entity]
    service: str = "nlp_svc"


@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc):
    """Structured error envelope shared by every service in the stack."""
    logger.error('{"event": "error", "service": "nlp_svc", "detail": "%s"}', exc)
    return JSONResponse(status_code=500, content={"error": "internal_error", "service": "nlp_svc"})


@app.post("/extract", response_model=ExtractResponse)
async def extract(req: ExtractRequest) -> ExtractResponse:
    gazetteer = RESOURCES.get("gazetteer")
    if gazetteer is None:
        raise HTTPException(status_code=503, detail={"error": "model not loaded", "service": "nlp_svc"})
    tokens = req.question.lower().replace("?", "").split()
    entities = [
        Entity(text=tok, label=gazetteer[tok]) for tok in tokens if tok in gazetteer
    ]
    return ExtractResponse(entities=entities)


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "nlp_svc", "ready": "gazetteer" in RESOURCES}
