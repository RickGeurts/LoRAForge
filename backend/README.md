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

## Endpoints

- `GET/POST/PUT/DELETE /failure-ontologies`, `GET /failure-ontologies/{id}/stats`, `GET /failure-ontologies/{id}/versions/{version}` — Failure ontologies in two layers. A shared ontology with no `extendsId` can be a generic layer; a project layer sets `extendsId` (+ `extendsVersion`, default the current one) and stores only its own modes, which may hang under generic ones. Generic modes come back read-only in `inheritedModes` from the pinned version's snapshot; a layer can't reuse a generic mode id. A PUT that leaves out `extendsId` keeps the pin. A generic layer with layers on it can't be deleted or moved into a project. Stats on a generic layer include tags made through its layers, rolled up to the generic mode, with a per-project split (`byProject`).
- `GET/POST/PUT/DELETE /projects`, `POST /projects/move` — Projects (one per workstream). A project owns workflows, failure ontologies and datasets; adapters and tasks are shared. List endpoints for those take `?project=<id>`. A workflow node may only bind a failure ontology from its own project or a shared one (no project). Runs freeze `projectId` into the record hash (omitted when unset, so older records verify unchanged). On first boot after upgrading, existing items move into "Default project"; existing runs are attributed through their workflow, not restamped.
- `GET/POST/PUT/DELETE /tasks` — Task registry. The task row is a working copy: kind, labels with definitions and accepted spellings, positive label, what to do with an answer that names no label (`review` / `fail` / `unknown`), prompt, plus name, description, expected output and base model. `DELETE` only for a non-built-in task nothing uses (adapters, datasets, workflow nodes, runs).
- Task versions: `POST /tasks/{id}/publish` (`{actor, note}`) freezes the working copy's governed content (kind, labels, definitions, spellings, positive label, unmatched-answer rule, prompt; scheme `task-v1`) as the next version with a content hash and a `task.published` ledger entry. `GET /tasks/{id}/versions`, `.../versions/{n}`, `.../draft` (changes since the latest version, publish problems). Existing tasks were backfilled as v1 (`task.backfilled`); built-in tasks are no longer reset to the seed at startup.
- `GET /tasks/{id}/usage`, `GET /tasks/usage` (counts per task), `POST /tasks/{id}/archive` / `.../restore` (`{actor, reason}`, ledgered), `POST /tasks/{id}/try` (`{text, version?}`: renders the prompt and asks Ollama once; nothing recorded; 503 when Ollama is down)
- `GET/POST/PUT/DELETE /adapters` — Adapter registry. New registrations start as `draft`; after draft only the name can change. `taskVersion` names the task version the adapter was trained for (fine-tunes set it; the server fills `taskHash`). `DELETE` only for draft/trained adapters no run cites.
- `POST /adapters/{id}/status` (`{status, actor, note}`), `GET /adapters/{id}/history` — Governance status changes, forward only (draft/trained → validated → published → deprecated), each a ledger entry
- `GET /datasets`, `GET /datasets/{id}` — Datasets + row inspection. `rows` and the column fields mirror the latest frozen version; `versions` lists every version. `DELETE` is refused once a fine-tune run trained on the dataset.
- Dataset versions (see "Dataset versions" below):
  - `POST /datasets/{id}/versions/upload` (multipart `file`, optional `sheet`, `headerRow`, `actor`) — CSV/TSV/JSONL/JSON/XLSX/Parquet into a new draft
  - `POST /datasets/{id}/versions/paste` (`{text, actor}`), `.../derive` (`{fromVersionId}`), `.../from-runs` (`{workflowId?, projectId?}`) — other ways to start a draft
  - `GET /datasets/{id}/versions`, `GET .../versions/{vid}` (draft: with preview; frozen: with `verified`), `GET .../versions/{vid}/rows?split=`
  - `PUT .../versions/{vid}/recipe` — save a draft's recipe, returns the preview; `POST .../preview` — try a recipe without saving
  - `POST .../versions/{vid}/freeze` (`{actor, note}`) — freeze; refused while a check fails
  - `GET .../history` (ledger), `.../used-by` (fine-tunes, adapters), `.../diff/{other}`; `DELETE` drafts only
- `GET /adapters/{id}/lineage` — adapter → fine-tune run → dataset version and hash, with whether the version still verifies
- `GET/POST /workflows` — Workflow definitions
- `GET /templates` — Workflow templates
- `GET/POST /runs` — Workflow runs with full audit trail. `POST` needs `initiator`; `purpose` is `decision` (default) or `test`. `GET` hides voided runs unless `?include_voided=true`. There is no `DELETE`.
- `POST /runs/{id}/review` — Sign off a parked run; `reviewer` is required and must differ from the initiator
- `GET /runs/{id}/review-context` — What the review gate screen needs for a parked run: the frozen form, run facts, clauses (with offsets and `highlighted`), documents (without text)
- `GET /runs/{id}/documents/{index}/text?start&end` — A window (max 40,000 chars) of a document's text, only when its hash matches what the run read; `.../file` serves the original bytes under the same check
- `POST /runs/{id}/void` (`{actor, reason}`) — Withdraw a run; it stays stored, chained and exportable
- `GET /ledger`, `GET /ledger/head`, `GET /ledger/verify` — The hash-chained integrity ledger and its chain head
- `GET /runs/{id}/audit` — Self-contained audit record (`?format=json|md`, `?download=true`)
- `POST /finetune`, `GET /finetune/{id}` — Real QLoRA fine-tune jobs with live progress and per-epoch accuracy/F1. Optional `datasetVersionId`; default is the latest frozen version, else the latest draft. The run records the version, its hash (null for a draft) and split counts; test rows are held out and scored once after training. `DELETE` is refused while the produced adapter exists.
- `GET /ollama/status` — Ollama daemon reachability (real probe)
- `GET /ollama/models` — Locally pulled Ollama models (real `/api/tags`)

## Dataset versions

A dataset is a container; its content lives in versions. A **draft** holds
the imported rows and a **recipe**, applied in this order: transforms (trim,
lower/upper, underscores, truncate, replace, value map that can drop rows),
computed columns (`"{Instrument}: {Clause text}"`), row ids, label check
(classifier labels must be in the task's set), filters, dedup (exact, or
near-identical by word-trigram Jaccard), sampling (all, random N, at most N
per label; seeded) and split (random, stratified by label, by group column,
or from a column; seeded; optionally keeping an earlier version's test rows).
Every excluded row is listed with its stage and reason (`services/dataset_recipe.py`).

**Freezing** applies the recipe once, refuses if a check fails, stores the
finished rows and their split, and hashes rows + split + column roles + the
task's label set (`dataset-v1`, `services/dataset_versions.py`). The recipe
gets its own hash. The source rows are dropped; the source file's sha256 stays.
A `dataset.frozen` ledger entry is written in the same transaction. A frozen
version never changes; changes go into a new draft (`derive`).

Rules that follow from it:
- Fine-tuning uses the version's split per row, so every window of one
  document stays on one side; test rows are never trained on.
- An adapter trained on a draft can't move to `validated` or `published`.
- A dataset behind a fine-tune run can't be deleted; a fine-tune run that
  produced an existing adapter can't be deleted.
- LabelLex publishes add a draft version to the project's one dataset.
- Rows from reviewed runs (`from-runs`): approved, non-voided decision runs
  only, with document text that still hashes to the run record; always train.
- Datasets from before versions were frozen as v1 at startup
  (`dataset.backfilled`), without a row-level split (fine-tuning keeps the
  legacy 90/10 pair split for them).
- A task prompt variable the rows don't have (e.g. `{clauses}`) is filled
  from the text column when training pairs are built.

## Flow nodes

- **Router** (`field`, `operator`, `value`, `true_target`, `false_target`):
  checks one condition on the run state (equals, not_equals, contains, gte,
  lt, is_true, is_false, exists; dotted paths read inside a result) and marks
  the edges it did not take as dead. A node runs only if at least one edge
  into it is live, so a node both branches reach still runs. Skipped nodes
  have no trace entry; the Router's evidence lists the dead edges. Leave
  `false_target` empty to end the path on "no". A misconfigured Router stops
  the run; a value it cannot check takes the "no" branch and is flagged.
- **Decision Output** (`decision_from`: auto | validation | ai_confidence |
  ai_output, `slot`): fixes the run's decision from the named source. A source
  with nothing to offer yields "No decision produced"; placeholder AI text is
  refused.
- **Human Review** (`review_form`, optional): a review gate built in the
  editor. See `app/services/review_form.py` for the shape. On Approve the server
  checks every visible required answer, a reason on a "no", a justification for
  a changed decision, every highlighted clause (when the gate asks for it) and
  the gate's approval rules; a failed check is a 422 listing what is missing.
  The record keeps the form's id, version and sha256, the answers with the
  question as shown, why conditional blocks were shown, clause verdicts (with
  the clause text's sha256) and reviewer-added clauses (sliced from verified
  text on the server). A changed decision becomes the run's decision with
  source `human_review_override`; a later Decision Output keeps it.
- **Report Generator** (`title`, `include_prompts`, `output_path`): a Markdown
  report of the run so far, attached as an artifact with its sha256.

## The audit record

A run is the unit of evidence. Everything needed to defend its decision is
stored on the run itself, and `GET /runs/{id}/audit` exports it as one
document (JSON, or Markdown for a case file).

**What each run records**

- **The graph as executed.** Workflow rows are editable and version strings
  don't necessarily move, so each run freezes the nodes, edges, bindings and
  config it ran (`workflowSnapshot`). The export compares that graph's hash
  against the live workflow and states whether it has been edited since.
- **What each AI step was asked.** The rendered prompt verbatim, its sha256,
  the system prompt, the Task id, and a hash of that task's prompt template as
  it stood at run time. Templates are editable too: the id alone would not
  distinguish two runs that were asked different questions.
- **Which bytes were read.** Every loaded document carries the sha256 of the
  file and of the extracted text, plus its size. The two differ whenever the
  extractor changes, which a single digest could not tell apart from a changed
  document.
- **Per-step provenance.** Rule-by-rule validator outcomes, clause anchors,
  chunk coverage for map-reduced documents, probe probabilities, artifact
  digests — under `evidence` on each trace entry.
- **What answered.** For Ollama steps the model digest and Ollama version;
  for adapter steps the sha256 of the adapter's weight files, the base-model
  revision and the torch/transformers/peft versions. A tag can be re-pulled
  with other weights; a digest can't.
- **The human sign-off.** Who decided what, when, and why. The run also
  records who started it, and the reviewer must be a different person.

**Adapter bindings fail closed**

A step bound to an adapter runs on that adapter's own weights or not at all.
The run stops as `failed`, with the reason on the blocked step, when the
adapter is gone, has no weights on disk, has weights that no longer match the
hash pinned at training, has a status the run may not use, or its LoRA
inference fails. It never falls back to another model. Decision runs use only
`validated` or `published` adapters; a `test` run may try `draft` or `trained`
ones and its record says it is not a decision. `deprecated` never runs.

**The ledger**

The record hash sits in the row it protects, so it only catches accidents:
whoever can write the database can edit a run and recompute its hash. Every
event that fixes or changes a record (run recorded, reviewed, voided; adapter
status changed) is therefore also appended to `ledger_entry` with the
subject's hash and the previous entry's hash. SQLite triggers refuse updates
and deletes on that table. `GET /ledger/verify` walks the chain and names the
first broken link; the audit export reports whether the run still matches its
latest ledger entry. `GET /ledger/head`, and every audit export, carry the
chain head: file it outside LoRA Forge, because a rebuilt chain will not
reproduce a head someone already holds. Runs that existed before the ledger
are entered at startup as `run.backfilled`, which says nothing about their
history before that. This is tamper-evidence, not tamper-proofing.

**Two separate verdicts**

`integrity` recomputes the stored record hash. A mismatch means the record was
altered after it was written — tamper-evident, not tamper-proof: anyone with
the SQLite file can edit it, but not unnoticed. A run recorded before hashing
existed reports `verified: null`, which is not the same as passing.

`reliability` asks a different question: did each step do what its node type
claims? Steps that produced placeholder text — because no model runtime was
reachable, or because the node type has no implementation — are flagged
`synthetic: true`, marked in the summary itself, excluded from the decision's
explanation, and listed as caveats. A record with any of them is not
assessment-grade.

**What is never invented**

No fabricated citations: `sources` lists only anchors a step actually produced,
and is empty otherwise. No default confidence: the field is `null` when nothing
measured one. A rejection carries no confidence rather than `0.0`.

`tests/test_audit_record.py` is the executable specification for all of the
above; run it before changing `services/executor.py` or `models/run.py`:

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest tests -q
```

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
│       ├── clause_extractor.py       # prospectus → citable clauses (real + marked-up)
│       ├── mrel_clauses_dataset.py   # 200-row seed dataset
│       ├── dataset_ingest.py         # upload parsing (CSV/JSONL/XLSX/Parquet)
│       ├── dataset_recipe.py         # recipe: mapping, filters, dedup, sample, split
│       ├── dataset_versions.py       # drafts, freeze + hash, backfill, training data
│       ├── reviewed_runs.py          # rows from signed-off decision runs
│       ├── templates.py              # seed workflow templates
│       ├── audit.py                   # record hashing + audit-record export
│       └── seed.py                   # lifespan-time seeding
├── tests/                            # audit-record + step-evidence specs
└── requirements.txt
```

## Clause extraction

`services/clause_extractor.py` turns a prospectus into citable clauses. It
reads two conventions:

- **Real prospectuses.** ALL-CAPS part headings (`TERMS AND CONDITIONS OF THE
  NOTES`) with numbered conditions beneath them (`2. Status of the Senior
  Preferred Notes`). Clauses are read from the terms-and-conditions part, so
  the numbered risk factors and the Final Terms template are not mistaken for
  contractual terms; consecutive numbering is what separates a condition from
  prose that happens to start with a digit; and rows with dotted leaders are
  table-of-contents entries, not headings.
- **Marked-up samples.** Explicit `§4.2 Title:` markers, as in the bundled
  fixtures. A document that marks its clauses takes precedence.

Clauses carry the **printed page** they start on, read from the page numbers
the PDF prints on their own lines. The marker numbers the content that follows
it — calibrated against the fixture's own table of contents — and the page
sequence is the longest consistent rising run of those numbers, so a missing
page number does not discard every later one and a stray figure in a table does
not become a page. A clause whose page cannot be established carries `None`
rather than a guess.

Each clause is **typed by its heading and tagged by its content**: a condition
headed "Status of the Senior Preferred Notes" is a `status` clause whose tags
include `ranking` and `set_off`. Keywords match on word boundaries, so
"unsubordinated" — the defining feature of a senior preferred note — does not
read as "subordinated", its opposite. A body too long to be about one thing
(Condition 6 of the fixture runs to 43,000 characters) is typed from its
heading or not at all.

`tests/test_clause_extraction.py` runs against the real prospectus in
`data/sample-documents/`, not a synthetic sample.

## Documents

The Document Handler node reads from a filesystem path (`.txt`, `.md`, `.pdf`,
`.docx`), hashing each file as it loads so the run records which bytes were
assessed. Document acquisition is a separate concern and lives in a separate
project: [ProspectusSpider](../../ProspectusSpider) crawls for prospectuses and
copies approved ones into a folder, and a Document Handler node is pointed at
that folder. No shared tables, no webhook — the handoff is the filesystem.
