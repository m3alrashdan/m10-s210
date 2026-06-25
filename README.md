# Stretch Thu — Multi-Service Coordinator (Honors Track)

> Honors Track — for learners who have completed all core Module 10
> assignments, are On Track or Advanced, and are attending consistently.

The Module 10 Lab's monolithic backend is decomposed into three
downstream microservices (NLP, KG, RAG). A **query-classifier** service
decides which service(s) should answer a question, and a **coordinator**
service fans out to the selected service(s), aggregates their responses,
and degrades gracefully on partial failure.

This is the scaffold for the multi-agent capstone: the classifier is the
agent's *tool-selection* step, and the coordinator is the *orchestration
layer* that routes between tools and handles their failure modes.

> Full spec on the cohort site:
> <https://LevelUp-Applied-AI.github.io/aispire-14005-pages/modules/module-10/14bc816e>

---

## Architecture

```
                   ┌──────────────────────────────────────────────┐
   POST /answer    │                 coordinator                  │
  ───────────────▶ │  1. POST classifier_svc:/classify            │
                   │  2. fan out (asyncio.gather) to chosen svc(s) │
                   │  3. aggregate → AnswerResponse                │
                   │  4. partial-failure handling                 │
                   └───────┬───────────────┬───────────────┬──────┘
                           │               │               │
              per-call 5s  │      5s       │      10s (gen-heavy)
                           ▼               ▼               ▼
                     ┌──────────┐   ┌──────────┐    ┌──────────┐
                     │ nlp_svc  │   │  kg_svc  │    │ rag_svc  │
                     │ /extract │   │ /kg/query│    │/rag/answer│
                     └──────────┘   └──────────┘    └──────────┘
                           ▲
                     ┌─────┴────────┐
   classify routes ◀─│classifier_svc│  POST /classify → {"routes":[...]}
                     └──────────────┘
```

| Service          | Path           | Host port | Per-call timeout | Notes |
|------------------|----------------|-----------|------------------|-------|
| `coordinator`    | `/answer`      | 8000      | —                | orchestration layer |
| `classifier_svc` | `/classify`    | 8001      | 5 s              | rules-based route selection |
| `nlp_svc`        | `/extract`     | 8002      | 5 s              | entity extraction |
| `kg_svc`         | `/kg/query`    | 8003      | 5 s              | graph query (Neo4j optional) |
| `rag_svc`        | `/rag/answer`  | 8004      | **10 s**         | retrieval + generation (Weaviate optional) |

Internal service-to-service calls use each container's port **8000** over
the `coordinator-net` bridge; the host port mappings above exist only so
you can `curl` each service directly while debugging.

### Contracts

```jsonc
// POST /classify   (classifier_svc)
{"question": "..."}  →  {"routes": [{"service": "kg_svc", "confidence": 0.22}, ...]}

// POST /answer      (coordinator)
{"question": "..."}  →  {
  "results":   {"kg_svc": { ...payload... }, "rag_svc": null},  // null = failed upstream
  "partial":   true,            // ≥1 upstream failed AND ≥1 succeeded
  "responded": ["kg_svc"]       // upstreams that returned OK within timeout
}
```

---

## Setup

```bash
git clone https://github.com/<your-username>/m10-s210.git
cd m10-s210
git checkout -b stretch-10-thu-coordinator
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Runbook — end-to-end demo

### 1. Bring the stack up

```bash
docker compose build
docker compose up -d
docker compose ps   # wait for all 5 to report (healthy)
```

The coordinator `depends_on` the classifier and all three backends with
`condition: service_healthy`, so it only starts **after** they pass their
healthchecks. Expected `docker compose ps`:

```
NAME             STATUS                    PORTS
classifier_svc   Up (healthy)   0.0.0.0:8001->8000/tcp
coordinator      Up (healthy)   0.0.0.0:8000->8000/tcp
kg_svc           Up (healthy)   0.0.0.0:8003->8000/tcp
nlp_svc          Up (healthy)   0.0.0.0:8002->8000/tcp
rag_svc          Up (healthy)   0.0.0.0:8004->8000/tcp
```

### 2. Exercise routing

```bash
# KG-shaped → kg_svc only
curl -s localhost:8000/answer -H 'content-type: application/json' \
  -d '{"question":"find Sichuan recipes"}' | jq

# RAG-shaped → rag_svc only
curl -s localhost:8000/answer -H 'content-type: application/json' \
  -d '{"question":"how do I cook ginger"}' | jq

# Hybrid → both kg_svc and rag_svc
curl -s localhost:8000/answer -H 'content-type: application/json' \
  -d '{"question":"find recipes that explain how to prep ginger"}' | jq

# NLP-shaped → nlp_svc
curl -s localhost:8000/answer -H 'content-type: application/json' \
  -d '{"question":"identify entities and names"}' | jq
```

### 3. Partial-failure test (kill rag_svc mid-run)

```bash
docker compose stop rag_svc
curl -i -s localhost:8000/answer -H 'content-type: application/json' \
  -d '{"question":"find recipes that explain how to prep ginger"}'
```

The coordinator returns **HTTP 200** (not 5xx) with the working upstream's
payload, `"partial": true`, and the dead service mapped to `null`:

```json
{"results":{"rag_svc":null,"kg_svc":{ ...rows... }},"partial":true,"responded":["kg_svc"]}
```

If *every* chosen upstream is down, the coordinator returns **HTTP 503**
with a structured detail body:

```json
{"detail":{"error":"all upstreams failed","called":["rag_svc","kg_svc"],"results":{"rag_svc":null,"kg_svc":null}}}
```

Restore with `docker compose start rag_svc`; tear down with
`docker compose down`.

## Observability

The coordinator emits **one structured (JSON) log line per inbound
request** plus one per upstream call. Module 11 reads this format.

```
coordinator.upstream INFO {"event": "upstream_call", "service": "rag_svc", "status": "error", "latency_ms": 31.42, "error": "All connection attempts failed"}
coordinator.upstream INFO {"event": "upstream_call", "service": "kg_svc",  "status": "ok",    "latency_ms": 19.51, "error": null}
coordinator          INFO {"event": "answer", "question": "...", "called": ["rag_svc","kg_svc"], "responded": ["kg_svc"], "partial": true, "total_latency_ms": 50.53}
```

View with `docker compose logs -f coordinator`.

## Tests

```bash
pip install -r coordinator/requirements-dev.txt PyYAML
pytest tests/ -v
```

CI runs these unit-style tests against `httpx` mocks (fast, hermetic, no
Docker). They cover the `AnswerResponse`/`UpstreamResult` attribution
shapes, per-call timeout enforcement, the classifier's route+confidence
output, structured per-call logging, and the `depends_on:
service_healthy` chain in `docker-compose.yml`. End-to-end routing and
partial-failure correctness are verified manually via the runbook above.

## Design notes

**Coordinator design.** `POST /answer` runs *classify → fan-out →
aggregate → respond*. It first calls `classifier_svc` to get a list of
`{service, confidence}` routes, then issues concurrent
`httpx.AsyncClient` calls (`asyncio.gather`) to each chosen backend, each
with its own per-call timeout (5 s; 10 s for `rag_svc` since generation
dominates). Each call is normalized to an `UpstreamResult`
(`ok`/`error`/`timeout`). The coordinator never lets one slow or dead
upstream lose another's answer: if at least one upstream succeeds it
returns **200** with `partial` flagging whether any failed and
`responded` listing the survivors; only when *all* chosen upstreams fail
does it return **503** with structured detail. Per-call timeouts are
scoped to each request (the client is created and torn down inside
`call_upstream`) rather than shared on a long-lived session, so a hanging
upstream cannot starve faster ones.

**Cost/benefit of the microservice split.** Splitting the monolith bought
independent failure isolation and scaling: `rag_svc` (the heavy,
generation-bound service) can crash, time out, or scale to N replicas
without touching `nlp_svc`/`kg_svc`, and the coordinator degrades around
it instead of 500-ing the whole request. Each service deploys, versions,
and gets a per-call latency budget on its own. The cost is duplication and
operational surface area: the shared Pydantic models, `/healthz`,
lifespan, and structured-error envelope are now copy-pasted into four
`requirements.txt`/`Dockerfile` pairs, there are five containers and a
healthcheck/`depends_on` graph to keep correct, and every request now pays
extra network hops (classifier + fan-out) plus serialization that the
in-process monolith never did. For this domain the split pays because the
three workloads have genuinely different resource and latency profiles and
different failure blast radii — exactly the tradeoff a multi-tool agent
faces when choosing between tools.

## Capstone bridge (optional, not graded)

The coordinator pattern extends naturally to an iterative agent loop:
*classify → query → if confidence is low, re-route to a different service
or refine the question and retry.* Wire that loop into `/answer` and you
have built the orchestration layer of a multi-tool agent.

---

## Submission

PR URL pasted into TalentLMS → Module 10 → Stretch Thu.

## License

This repository is provided for educational use only. See
[LICENSE](LICENSE) for terms.
