"""httpx.AsyncClient helpers — per-call timeout enforcement.

Catches a common mistake where learners set the timeout at the session
level (once across the whole AsyncClient lifecycle) instead of per
.get/.post call. The session-level timeout still applies but does not
fire per call, so slow upstreams can starve faster ones.

Here the timeout is bound to the per-call ``httpx.Timeout(timeout_s)``
passed into the client constructor for *this* call only — the client is
created and torn down inside ``call_upstream``, so the timeout is scoped
to the single request rather than shared across a long-lived session.
"""
import json
import logging
import time

import httpx

logger = logging.getLogger("coordinator.upstream")


async def call_upstream(service: str, url: str, payload: dict, timeout_s: float = 5.0) -> dict:
    """Call one upstream service. Returns an ``UpstreamResult``-shaped dict.

    Contract (matches ``coordinator.models.UpstreamResult``):

        {"service": str, "status": "ok"|"error"|"timeout",
         "latency_ms": float, "payload": dict|None, "error": str|None}

    Failure mapping:
      * ``httpx.TimeoutException``  → ``status="timeout"``
      * upstream HTTP 5xx           → ``status="error"`` (e.g. a 503 from
        a downstream the coordinator must degrade around)
      * any other exception         → ``status="error"`` with ``error``

    One structured log line is emitted per call (service / status /
    latency_ms) so the fan-out is observable. Module 11 reads this format.
    """
    start = time.perf_counter()
    status = "ok"
    body: dict | None = None
    error: str | None = None

    try:
        # Per-call timeout: the client (and therefore the timeout) lives
        # only for the duration of this single request.
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_s)) as client:
            resp = await client.post(url, json=payload)
            # Real httpx.Response always carries status_code; getattr keeps
            # this resilient to lightweight test doubles that omit it.
            status_code = getattr(resp, "status_code", 200)
            if status_code >= 500:
                status = "error"
                error = f"upstream returned HTTP {status_code}"
            else:
                body = resp.json()
    except httpx.TimeoutException:
        status = "timeout"
        error = f"timed out after {timeout_s}s"
    except Exception as exc:  # noqa: BLE001 — map any transport error to a result
        status = "error"
        error = str(exc)

    latency_ms = round((time.perf_counter() - start) * 1000, 2)

    logger.info(
        json.dumps(
            {
                "event": "upstream_call",
                "service": service,
                "status": status,
                "latency_ms": latency_ms,
                "error": error,
            }
        )
    )

    return {
        "service": service,
        "status": status,
        "latency_ms": latency_ms,
        "payload": body,
        "error": error,
    }
