# CLAUDE.md — LoRA Forge

LoRA Forge is a local-first web app for designing, running and auditing
regulatory AI workflows built around modular LoRA adapters and local LLM
runtimes (Ollama). Primary domain: bank resolution (Internal Resolution Team
work: MREL eligibility, prospectus clause extraction, instrument
classification).

LoRA Forge is NOT a chatbot. It is a visual, auditable, workflow-driven system
for regulated decision support. When in doubt, choose the option that keeps a
decision defensible.

## Core principles

1. Regulatory outputs must be auditable: a run carries everything needed to defend its decision.
2. AI output carries traceable reasoning and real source references. Never invent citations or confidence.
3. Human review is a real pause point with reviewer sign-off.
4. Adapters are governed, versioned artifacts; base-model compatibility is enforced.
5. Local-first: no external APIs, no cloud deployment, no auth system.
6. Explicit workflows over hidden automation; simplicity and correctness over feature bloat.
7. The UI must be usable by regulatory analysts, not only engineers.

Two separated flows:
- Fine-tune flow (Dataset → Preprocess → Base model → LoRA trainer → Evaluation → Adapter registry) produces adapters.
- Regulatory workflows consume adapters (e.g. Document → Extract → Classify → Validate → Confidence → Human review → Output).

## Current state (keep this section up to date)

Everything below is real, not mocked:
- FastAPI backend with SQLModel/SQLite persistence and lifespan seeding.
- Registries: tasks, adapters, datasets, workflows, templates, runs.
- Workflow execution: AI nodes call Ollama (deterministic placeholders when it is down, flagged `synthetic`), adapter-bound nodes run through HF + LoRA when weights exist, Transformer node, map-reduce chunking of whichever input makes a prompt oversized, rule validator, Human Review pause/resume.
- Clause extraction reads real prospectuses (ALL-CAPS parts + numbered conditions + printed page numbers), not only `§N.M`-marked samples; clauses carry page, part, type and content tags.
- Real QLoRA fine-tuning (classifier and generator tasks, accuracy/F1 or ROUGE-L) with live progress.
- Dataset versions (backend only so far; UI still the old form): uploads (CSV/TSV/JSONL/JSON/XLSX/Parquet), paste, derive, LabelLex and signed-off decision runs land as draft versions shaped by a recipe (`services/dataset_recipe.py`: transforms, value maps, computed columns, label check, filters, exact/near dedup, seeded sampling, seeded split by random/label/group/column). Freezing stores the finished rows + split, hashes rows + split + roles + the pinned task version, ledgers `dataset.frozen`; frozen versions never change. Fine-tunes record version + hash, use its split per row (test held out, scored once), and an adapter trained on a draft can't be validated. Pre-version datasets were backfilled as frozen v1. Labels stay on the task; the dataset only maps values onto them.
- Audit record per run: frozen workflow snapshot, verbatim prompts + hashes, document hashes, per-step evidence, reviewer sign-off, record hash. Export via `GET /runs/{id}/audit`.
- Failure ontologies: a versioned failure-mode tree per ontology, bound to workflow nodes (optionally scoped to branches), drawn as a mind map. At Human Review the reviewer tags the steps they disagree with; the tags are hashed into the audit record and the map shows tag counts per step. Two layers: a shared generic layer (`generic_failures`: system failures and universal AI failure modes) and project layers that `extend` it at a pinned version. A project layer stores only its own modes (which may hang under generic ones); generic modes come read-only from the pinned version's snapshot (`failure_ontology_version` table, `services/failure_layers.py`), so it can't rename, move or delete them and generic edits reach it only when it moves its pin. The MREL tree is a project layer; older databases are layered once at startup. Tags on a layer record the generic id + pinned version; generic-layer stats roll project tags up to their generic mode and split them per project. In the map editor, double-click a bubble to rename it (Enter keeps, Escape cancels).
- Projects: one per regulatory workstream. A project owns workflows, failure ontologies and datasets (adapters and tasks stay shared); a node may only bind its own project's or a shared failure ontology. Runs freeze `projectId` into the record hash (only when set). A sidebar switcher scopes the lists and create forms. Moves go through `POST /projects/move`; saving a workflow or ontology never changes its project.
- Append-only audit trail: runs cannot be deleted, only voided (who, why). A hash-chained `ledger_entry` table (triggers refuse UPDATE/DELETE) records every run recorded/reviewed/voided and adapter status change; `/ledger/head` and each audit export carry the chain head for anchoring outside the app. Existing runs are backfilled at startup.
- Model identity per AI step: Ollama digest + version, or adapter weights sha256 + base-model revision + library versions.
- Task versions: the task row is a working copy; `POST /tasks/{id}/publish` freezes its governed content (kind, labels, definitions, accepted spellings, positive label, unmatched-answer rule, prompt) as a hashed, ledgered version (`services/task_versions.py`, `task_contract.py`). Existing tasks were backfilled as v1; built-in tasks are no longer reset at startup. Runs use the latest published version unless a node pins `config.task_version` (the editor pins on pick and offers "Update to vN"); each AI step's evidence carries `task: {version, hash}`. Fail closed: a missing pinned version, a never-published task in a decision run, or an adapter trained for another task version (`adapter.taskVersion`, set by fine-tunes) stops the run. Dataset versions pin `{taskId, taskVersion, taskHash}` (hash scheme `dataset-v2`; v1 versions still verify). Classifier answers are matched to labels/spellings (`evidence.answer`); no match goes to review, fails, or is recorded as unknown per task. Fine-tune scoring reads the task's labels (F1 for the positive label, else macro F1). Prompts can use `{labels}` and `{label_definitions}`. Tasks UI: list with usage and health, tabs Overview / Labels / Prompt (with a "Try it" call to Ollama) / Versions (diff + publish) / Used by (archive; delete only when unused).
- Adapter governance: bound steps fail closed (missing adapter, no/changed weights, disallowed status, LoRA failure stop the run as `failed`, never fall back to another model). Decision runs need `validated`/`published`; `test` runs may use `draft`/`trained`. Status moves forward only via `POST /adapters/{id}/status`; identity is frozen after draft.
- Maker-checker: runs record `initiator`; the reviewer must be someone else. Names only, no auth.
- Flow nodes: Router checks one condition on run state and switches off the branch not taken (a node runs if any incoming edge is live; survives Human Review; misconfiguration stops the run). Decision Output fixes the decision from a named source and never falls through. Report Generator writes a hashed Markdown report. No node type is a placeholder any more.
- Review gates: a Human Review node can carry a review form (`config.review_form`) built in the editor's full-screen gate builder from "show" blocks (summary, confidence, rules, clauses, step output, instruction) and "ask" blocks (checklist, yes/no, choice, change the decision, confirm sources, rating, note, failure tags), with "only show when" rules and approval rules. Layout "document" puts the run's own document beside the form (text served only when its hash matches what the run read) with chosen clause labels highlighted; the reviewer judges each clause (correct / wrong label / wrong text) and can add a missed clause by selecting text. The server re-checks every answer and rule on Approve (`services/review_form.py`, `routers/review_gate.py`); answers, clause verdicts, added clauses and a changed decision join the review record only when a form is used. A changed decision replaces the AI's, survives Decision Output and is stated in the explanation. Reviewer screen: `/runs/[id]/review`.
- Node guide: plain-English explanation per node type in `frontend/lib/node-guide.json`, shown in the editor's node drawer; `frontend/scripts/render-node-guides.mjs` renders it to `public/node-guides/<type>.png` (re-run after editing the JSON).
- React Flow workflow editor in a Next.js frontend.
- Clearwater theme (`frontend/app/globals.css`): cool blue-grey neutrals mapped onto Tailwind's `zinc` scale, an indigo `brand-*` scale for primary actions, selection and focus, amber kept for review, rounder corners and soft card shadows; Inter body, Manrope headings, DM Mono for hashes and IDs. Light is the default and the system setting is ignored; the light / dark switch at the top right (`components/theme-switch.tsx`, `lib/theme.ts`) flips it, remembered per browser in localStorage. Dark mode is the `dark` class on <html> (set before first paint by an inline script), so use `dark:` variants, never `prefers-color-scheme`. New UI uses `zinc-*` for neutrals and `brand-600` / `dark:brand-300` for the main action.

Out of scope here: document acquisition. The prospectus crawler lives in the
sibling project `../ProspectusSpider` (ports 8002/3001). The handoff is the
filesystem: the spider copies approved documents into a folder and a Document
Handler node points at it. No shared tables, no webhooks. Do not re-add crawl
or discovery code to this repo.

## Layout

```
backend/   FastAPI app (app/main.py, app/db.py, app/routers/, app/models/, app/services/), tests/
frontend/  Next.js 16 + React 19 + Tailwind v4 (app/, components/, lib/api.ts)
.venv/     Python 3.13 virtualenv at the repo root
```

Key backend files: `services/executor.py` (workflow executor), `services/audit.py`
(record hashing + export), `models/run.py` (run + trace model),
`services/real_finetune.py` / `finetune_executor.py` (training), `services/seed.py`.
Schema changes to existing tables go through `_COLUMN_PATCHES` in `app/db.py`
(no Alembic yet).

## Commands (Windows / PowerShell, from the repo root)

```powershell
# Backend: port 8001. Port 8000 belongs to LabelLex on this machine.
.\.venv\Scripts\Activate.ps1
cd backend; uvicorn app.main:app --reload --port 8001     # docs: http://127.0.0.1:8001/docs

# Backend tests: run before changing executor.py, models/run.py or audit.py
cd backend; ..\.venv\Scripts\python.exe -m pytest tests -q

# Frontend: port 3000, talks to http://127.0.0.1:8001 (NEXT_PUBLIC_API_BASE_URL)
cd frontend; npm run dev
cd frontend; npm run lint
cd frontend; npm run build
```

- Use `127.0.0.1`, not `localhost`, for backend URLs (Windows IPv6/IPv4 issues).
- Env vars: `OLLAMA_BASE_URL` (default `http://localhost:11434`), `OLLAMA_DEFAULT_MODEL` (default `llama3.1:8b`), `LORAFORGE_DB_PATH` (tests point this at a throwaway file; never let tests touch `backend/data/loraforge.db`).
- torch is installed separately from the PyTorch CUDA index; do not pin it in `requirements.txt`.
- Frontend: this Next.js version has breaking changes; read `frontend/AGENTS.md` and the docs in `node_modules/next/dist/docs/` before writing frontend code.

## UI rules

- Delete, Edit and Refresh/Renew buttons always show their matching icon next to the label (lucide-react): `Trash2` for delete/remove, `Pencil` for edit, `RefreshCw` for refresh/renew/re-run. Icon-only buttons of these kinds get an `aria-label`. Mark the icon `aria-hidden` and lay the button out with `inline-flex items-center gap-1.5`.

## Audit invariants (do not break)

`backend/tests/test_audit_record.py` is the executable specification. In short:
- `sources` lists only anchors a step actually produced; otherwise it is empty.
- No default confidence: `null` when nothing measured one; a rejection has no confidence rather than `0.0`.
- Placeholder output is marked `synthetic: true`, excluded from the decision's explanation and listed as a caveat.
- Each run freezes the graph it executed (`workflowSnapshot`) and stores the record hash; `integrity` and `reliability` are separate verdicts.
- Runs are never deleted, and every change to a record is chained in the ledger in the same transaction. New fields join the record hash only when set, so older records keep their hashes.
- An adapter-bound step runs on its own pinned weights or stops the run; no fallback model answers under an adapter's name.

## Working agreements for Claude

- Long-running commands (pip/npm installs, builds, training, dev servers): run in the background or with a 10-minute timeout; verify installs afterwards (`pip show`, `npm ls`).
- Keep changes small and commit each finished unit of work with a message that explains why.
- Push `main` to `origin` (github.com/RickGeurts/LoRAForge) after each finished unit of work, so the Claude project that monitors this repo sees the real state. Do not leave work only on this machine.
- Run the backend tests before committing backend changes, and `npm run lint` before committing frontend changes. Report failures instead of skipping tests.
- Update the "Current state" section above and the READMEs when a feature lands or is removed.
- Never commit `backend/data/`, `*.db`, `.env*`, `.venv/`, adapter weights or `.claude/settings.local.json`.
