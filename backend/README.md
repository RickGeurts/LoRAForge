# LoRA Forge — Backend

FastAPI service backing the LoRA Forge UI. SQLModel persistence (SQLite), real Ollama integration with stub fallback, and real QLoRA fine-tuning via Hugging Face + PEFT.

## Setup

From the **project root** (the `.venv` lives there):

```powershell
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
```

## Run

```powershell
cd backend
uvicorn app.main:app --reload --port 8001
```

Open http://127.0.0.1:8001/docs for the OpenAPI UI.

> **Port 8001, not 8000** — port 8000 is reserved on this machine for the
> LabelLex project. Using `127.0.0.1` (not `localhost`) avoids Windows
> IPv6/IPv4 resolution issues with Node 18+.

## Environment

- `OLLAMA_BASE_URL` (default `http://localhost:11434`)
- `OLLAMA_DEFAULT_MODEL` (default `llama3.1:8b`)

If Ollama isn't reachable, calls return deterministic stub results so the app keeps rendering.

- `LORAFORGE_SPIDER_ALLOW_PRIVATE_HOSTS` (default off) — lets the spider crawl
  loopback/private addresses. Off by default: the guard exists so a mistyped
  allowlist entry can't turn the crawler into a probe of your own network. Set
  it to `1` only to crawl a local fixture site; the crawl log says loudly when
  it is on.

## Endpoints

- `GET/POST/DELETE /tasks` — Task registry (prompts, expected fields, etc.)
- `GET/POST/DELETE /adapters` — Adapter registry
- `GET /datasets`, `GET /datasets/{id}` — Datasets + row inspection
- `GET/POST /workflows` — Workflow definitions
- `GET /templates` — Workflow templates
- `GET/POST/DELETE /runs` — Workflow runs with full audit trail
- `POST /finetune`, `GET /finetune/{id}` — Real QLoRA fine-tune jobs with live progress and per-epoch accuracy/F1
- `GET/POST/DELETE /crawl/sources` — Registered crawl sources (root URL + domain allowlist)
- `POST /crawl/runs`, `GET /crawl/runs/{id}`, `POST /crawl/runs/{id}/stop` — Crawls with a live event log
- `GET /crawl/candidates`, `POST /crawl/candidates/{id}/decision` — Review queue and analyst verdicts
- `PUT /crawl/sources/{id}` — Retune a source in place (depth, page budget, relevance floor)
- `POST /crawl/candidates/rescore` — Re-score undecided candidates from cache after a taxonomy or adapter change
- `GET /ollama/status` — Ollama daemon reachability (real probe)
- `GET /ollama/models` — Locally pulled Ollama models (real `/api/tags`)

## Layout

```
backend/
├── app/
│   ├── main.py                       # FastAPI app, CORS, router includes, lifespan seed
│   ├── db.py                         # SQLModel engine + init
│   ├── routers/                      # one file per domain
│   ├── models/                       # SQLModel + pydantic schemas
│   └── services/
│       ├── ollama_client.py          # real httpx client with stub fallback
│       ├── hf_inference.py           # HF + LoRA inference for adapter-bound nodes
│       ├── executor.py               # workflow executor (Ollama-backed AI nodes)
│       ├── real_finetune.py          # QLoRA training loop
│       ├── finetune_executor.py      # job runner + progress streaming
│       ├── mrel_clauses_dataset.py   # 200-row seed dataset
│       ├── spider.py                 # allowlisted, robots-respecting crawler
│       ├── candidate_scorer.py       # prospectus relevance (heuristics or trained adapter)
│       ├── crawl_executor.py         # crawl job runner + live event log
│       ├── templates.py              # seed workflow templates
│       └── seed.py                   # lifespan-time seeding
└── requirements.txt
```

## Spider

Discovers prospectus PDFs on registered sources and files each one into a review
queue. It is the only part of the backend that makes outbound requests, so it is
deliberately constrained:

- every URL must be inside the source's domain allowlist (dot-anchored, so
  `evil-example.com` never matches an entry of `example.com`);
- `robots.txt` is fetched per origin and honoured — an unreadable one means the
  host is skipped, not crawled;
- one request per host at a time, never faster than 0.5s regardless of config;
- hosts resolving to loopback/private/link-local addresses are refused;
- depth, page count, response size, and total runtime are all capped.

Candidates are scored against an explicit MREL scope taxonomy: an instrument
class (Additional Tier 1, Tier 2, Senior Non-Preferred, Senior Preferred, own
funds / eligible liabilities), an out-of-scope class where one applies (covered
bond, securitisation — secured and exempt from bail-in under BRRD Art. 44(2)(b)),
and a document kind (final terms, supplement, transaction document,
presentation). Anything below the source's **relevance floor** is filed as
`skipped` rather than queued — still recorded and revealable on the crawl page,
so a false negative stays recoverable.

**Nothing a crawl finds enters a dataset on its own.** Candidates are queued;
approving one copies the PDF into `data/crawled-documents/` (point a Document
Handler node at that folder) and records the verdict as a labelled row in the
`ds_spider_relevance` dataset. Fine-tuning that dataset produces an adapter for
the `spider_relevance` task, which the scorer then uses in place of heuristics —
so the queue is pre-sorted by a classifier trained on your own decisions.
