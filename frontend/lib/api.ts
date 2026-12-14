const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8001";

// Keeps the status in the message (callers match /404/) and adds the
// backend's `detail`, which says *why* — e.g. which ontology mode a
// workflow node still points at.
// A structured `detail` (the review gate's {message, missing, problems})
// is kept on the error, so a form can show each item where it belongs.
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly detail: unknown,
  ) {
    super(message);
  }
}

async function failureMessage(path: string, res: Response): Promise<ApiError> {
  let detail = "";
  let raw: unknown = null;
  try {
    const body = (await res.json()) as { detail?: unknown };
    raw = body.detail ?? null;
    if (typeof body.detail === "string") detail = ` — ${body.detail}`;
    else if (body.detail && typeof body.detail === "object" && "message" in body.detail) {
      detail = ` — ${String((body.detail as { message: unknown }).message)}`;
    }
  } catch {
    detail = "";
  }
  return new ApiError(
    `API ${path} failed: ${res.status} ${res.statusText}${detail}`,
    res.status,
    raw,
  );
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE_URL}${path}`, {
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    throw await failureMessage(path, res);
  }
  return (await res.json()) as T;
}

async function requestVoid(path: string, init?: RequestInit): Promise<void> {
  const res = await fetch(`${API_BASE_URL}${path}`, {
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    throw await failureMessage(path, res);
  }
}

export type Adapter = {
  id: string;
  name: string;
  baseModel: string;
  taskType: string;
  version: string;
  status: string;
  trainingDataSummary: string | null;
  evaluationMetrics: Record<string, unknown> | null;
  weightsPath: string | null;
  // sha256 over the weights directory, pinned at training. A run refuses
  // the adapter if the files on disk no longer match.
  weightsSha256?: string | null;
  // The task version the adapter was trained for; null before versions.
  taskVersion?: number | null;
  taskHash?: string | null;
  createdAt: string;
};

// Governance status. Moves forward only, through api.changeAdapterStatus.
export const ADAPTER_TRANSITIONS: Record<string, string[]> = {
  draft: ["validated", "deprecated"],
  trained: ["validated", "deprecated"],
  validated: ["published", "deprecated"],
  published: ["deprecated"],
  deprecated: [],
};

export type NodeGroup = "documents" | "ai" | "rules" | "logic" | "output";

export type WorkflowNode = {
  id: string;
  type: string;
  group: NodeGroup;
  label: string;
  config: Record<string, unknown>;
  position: { x: number; y: number } | null;
  adapterId: string | null;
  // Failure ontology a reviewer tags this step with, and the branches of
  // it that apply here (empty or absent = the whole tree).
  failureOntologyId?: string | null;
  failureModeScope?: string[];
};

export type WorkflowEdge = { id: string; source: string; target: string };

export type Workflow = {
  id: string;
  name: string;
  version: string;
  description: string | null;
  // The project (workstream) the workflow belongs to. Saving the graph
  // never changes it; moves go through api.moveToProject.
  projectId?: string | null;
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  createdAt: string;
  updatedAt: string;
};

export type RunStatus =
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "needs_review"
  // Parked at a Human Review node, waiting on a reviewer.
  | "awaiting_review"
  // Terminated by a reviewer; downstream nodes never executed.
  | "rejected";

export type ReviewDecisionValue = "approved" | "rejected";

export type FailureTag = {
  nodeId: string;
  nodeLabel: string;
  ontologyId: string;
  ontologyVersion: string;
  modeId: string;
  modeLabel: string;
  // Labels from the top-level category down, as they stood at review time.
  modePath: string[];
  // Only on a project layer: the generic layer and pinned version, and
  // whether the mode itself came from the generic layer.
  baseOntologyId?: string;
  baseOntologyVersion?: string;
  modeIsGeneric?: boolean;
};

export type ReviewRecord = {
  nodeId: string;
  nodeLabel: string;
  decision: ReviewDecisionValue;
  reviewer: string;
  note: string;
  reviewedAt: string;
  failureTags?: FailureTag[];
  // Only when the Human Review node had a review gate form.
  form?: { id: string; version: number | string | null; sha256: string };
  responses?: RecordedAnswer[];
  shownBecause?: { componentId: string; condition: string }[];
  clauseJudgements?: ClauseJudgement[];
  addedClauses?: AddedClause[];
  override?: { aiDecision: string | null; finalDecision: string; justification: string };
};

export type ReviewDecision = {
  decision: ReviewDecisionValue;
  // Required, and must differ from the run's initiator.
  reviewer: string;
  note?: string;
  failureTags?: { nodeId: string; modeId: string }[];
  // Review gate answers, by question id.
  responses?: Record<string, ReviewAnswer>;
  clauseJudgements?: { index: number; verdict: ClauseVerdict; newLabel?: string; note?: string }[];
  addedClauses?: { filename: string; start: number; end: number; label: string }[];
};

// ---- Review gate forms (stored in a Human Review node's config) -----

export type ReviewBlockType =
  | "summary"
  | "confidence"
  | "rules"
  | "clauses"
  | "output"
  | "instruction"
  | "checklist"
  | "yesno"
  | "choice"
  | "override"
  | "source"
  | "rating"
  | "note"
  | "tags";

export type GateOperator =
  | "equals"
  | "not_equals"
  | "contains"
  | "gte"
  | "lt"
  | "is_true"
  | "is_false"
  | "exists";

// source is "run:<path into run state>" or "answer:<question id>".
export type GateCondition = { source: string; op: GateOperator; value?: string };

export type ReviewBlock = {
  id: string;
  type: ReviewBlockType;
  label: string;
  help?: string;
  required?: boolean;
  showIf?: GateCondition | null;
  // Block settings; which ones apply depends on the type.
  items?: string;
  options?: string;
  multi?: boolean;
  reasonOn?: "no" | "yes" | "never";
  min?: number;
  low?: string;
  high?: string;
  text?: string;
  field?: string;
  threshold?: number;
  onlyFailed?: boolean;
  types?: string[];
};

export type ReviewSection = { id: string; title: string; components: ReviewBlock[] };

export type ReviewForm = {
  id: string;
  version: number;
  title: string;
  intro?: string;
  layout: "form" | "document";
  document?: { labels: string[]; allowRelabel: boolean; allowAdd: boolean; requireAll: boolean };
  sections: ReviewSection[];
  approveWhen: GateCondition[];
};

export type ReviewAnswer = {
  answer: unknown;
  reason?: string;
  justification?: string;
};

export type RecordedAnswer = {
  componentId: string;
  label: string;
  type: ReviewBlockType;
  answer: unknown;
  answerText?: string[];
  reason?: string;
  justification?: string;
};

export type ClauseVerdict = "correct" | "relabel" | "wrong_text";

export type ClauseJudgement = {
  index: number;
  anchor: string;
  label: string | null;
  verdict: ClauseVerdict;
  newLabel?: string;
  note?: string;
  clauseTextSha256: string;
};

export type AddedClause = {
  filename: string;
  documentTextSha256: string;
  start: number;
  end: number;
  label: string;
  text: string;
  textSha256: string;
};

export type ReviewClause = {
  index: number;
  anchor: string;
  section: string | null;
  title: string | null;
  type: string | null;
  tags: string | null;
  page: number | null;
  sourceFile: string | null;
  documentIndex: number | null;
  start: number | null;
  end: number | null;
  text: string;
  // Shown in the document pane for the reviewer to judge.
  highlighted: boolean;
};

export type ReviewDocument = {
  index: number;
  filename: string;
  sha256: string | null;
  textSha256: string | null;
  textChars: number;
  verified: boolean;
  problem: string | null;
};

export type ReviewContext = {
  runId: string;
  nodeId: string;
  nodeLabel: string;
  initiator: string | null;
  form: ReviewForm | null;
  formHash: string | null;
  formProblems: string[];
  facts: Record<string, unknown>;
  clauseSources: string[];
  clauses: ReviewClause[];
  labels: string[];
  documents: ReviewDocument[];
};

export type DocumentWindow = {
  filename: string;
  textSha256: string;
  start: number;
  end: number;
  total: number;
  text: string;
};

export type FailureMode = {
  id: string;
  label: string;
  description: string;
  // null = a top-level category.
  parentId: string | null;
  position: { x: number; y: number } | null;
};

export type FailureOntology = {
  id: string;
  name: string;
  description: string;
  // Bumped by the backend whenever the vocabulary (not the layout) changes.
  version: string;
  // null = shared: any project's workflows may bind it.
  projectId: string | null;
  // Project layer: the generic (shared) ontology it builds on and the
  // pinned version of it. null for a standalone or generic ontology.
  extendsId?: string | null;
  extendsVersion?: string | null;
  // This layer's own modes only.
  modes: FailureMode[];
  // Generic modes from the pinned version: read-only here. Positions are
  // this layer's layout of them.
  inheritedModes?: FailureMode[];
  // The generic layer's current version (to offer an upgrade).
  extendsLatestVersion?: string | null;
  // Project layers built on this ontology (when it is a generic layer).
  extendedBy?: string[];
  createdAt: string;
  updatedAt: string;
};

/** Both layers as one list: generic modes first, then the layer's own. */
export function allModes(o: FailureOntology): FailureMode[] {
  return [...(o.inheritedModes ?? []), ...o.modes];
}

export type FailureOntologyWrite = {
  id?: string;
  name: string;
  description: string;
  // Only read on create; ownership changes go through api.moveToProject.
  projectId?: string | null;
  // Omit both to keep the current pin; extendsId null detaches.
  extendsId?: string | null;
  extendsVersion?: string | null;
  modes: FailureMode[];
  inheritedLayout?: Record<string, { x: number; y: number }>;
};

export type FailureOntologyStats = {
  reviewedRuns: number;
  totalTags: number;
  byMode: { modeId: string; count: number }[];
  byNode: {
    workflowId: string;
    nodeId: string;
    nodeLabel: string;
    modeId: string;
    modeLabel: string;
    count: number;
  }[];
  // Tags per project and mode; on a generic layer, tags made through its
  // project layers are counted at the generic mode they fall under.
  byProject?: { projectId: string | null; modeId: string; count: number }[];
};

export type TraceStatus = "ok" | "warn" | "error";

export type TransformerFormat = "json" | "csv" | "markdown";

export type TraceArtifact = {
  format: TransformerFormat | string;
  filename: string;
  contentType: string;
  content: string;
  savedPath: string | null;
  byteSize: number;
};

export type TraceEntry = {
  nodeId: string;
  nodeType: string;
  label: string;
  group: string;
  status: TraceStatus;
  summary: string;
  startedAt: string;
  finishedAt: string;
  model: string | null;
  totalTokens: number | null;
  latencyMs: number | null;
  adapterId: string | null;
  adapterVersion: string | null;
  artifact?: TraceArtifact | null;
  // --- Evidence: what this step was asked, and whether it really ran ---
  // The exact prompt sent to the model. Null for non-AI steps, and for a
  // map-reduce step whose per-chunk prompts live in `evidence` instead.
  prompt?: string | null;
  promptHash?: string | null;
  promptChars?: number | null;
  systemPrompt?: string | null;
  taskId?: string | null;
  taskTemplateHash?: string | null;
  // True when `summary` is placeholder text rather than output from the
  // component the node names. Must be surfaced wherever the summary is:
  // an unmarked placeholder reads as a regulatory finding.
  synthetic?: boolean;
  // Node-type-specific provenance — document digests, per-rule results,
  // clause anchors, chunk coverage.
  evidence?: Record<string, unknown> | null;
};

export type WorkflowSnapshot = {
  name: string;
  version: string;
  description: string | null;
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  graphHash: string;
};

export type Run = {
  id: string;
  workflowId: string;
  workflowVersion: string;
  // Frozen at run time. Null for runs recorded before projects existed.
  projectId: string | null;
  // Who started the run. Null for runs recorded before this was captured.
  initiator: string | null;
  // "test" runs may use unvalidated adapters and are not decision records.
  purpose: RunPurpose;
  status: RunStatus;
  inputs: Record<string, unknown>;
  output: {
    decision: string;
    // Null when nothing measured one. Never substitute a default: a
    // number here reads as a measurement.
    confidence: number | null;
    explanation: string;
    sources: string[];
    adapterVersion: string;
    workflowVersion: string;
    timestamp: string;
  } | null;
  trace: TraceEntry[];
  startedAt: string;
  finishedAt: string | null;
  review: ReviewRecord | null;
  // Only set while status is "awaiting_review".
  awaitingNodeId: string | null;
  // The graph as executed, frozen at run time. Null only for runs
  // recorded before snapshots existed.
  workflowSnapshot: WorkflowSnapshot | null;
  // sha256 over the run's immutable content, written when it was stored.
  recordHash: string | null;
  // Runs are never deleted. A withdrawn run is voided: still stored,
  // chained in the ledger and exportable.
  voidedAt: string | null;
  voidedBy: string | null;
  voidReason: string | null;
};

export type RunPurpose = "decision" | "test";

export type LedgerEntry = {
  seq: number;
  scheme: string;
  event: string;
  subjectId: string;
  subjectHash: string;
  actor: string;
  note: string;
  at: string;
  prevHash: string;
  entryHash: string;
};

export type LedgerChainVerdict = {
  verified: boolean;
  entries: number;
  firstBrokenSeq: number | null;
  note: string;
};

export type LedgerHead = {
  scheme: string;
  seq: number;
  entryHash: string;
  at: string | null;
  note: string;
  chain: LedgerChainVerdict;
};

// ---------------------------------------------------------------------
// Audit record (GET /runs/{id}/audit)
// ---------------------------------------------------------------------

export type AuditIntegrity = {
  algorithm: string;
  computedHash: string;
  storedHash: string | null;
  // true = unaltered, false = altered after the fact, null = recorded
  // before hashing existed and so cannot be checked either way.
  verified: boolean | null;
  note: string;
  // How the record stands against the hash-chained ledger. The record
  // hash alone can be recomputed by whoever edits the row; the ledger
  // entry was chained at the time.
  ledger?: {
    inLedger: boolean;
    matchesLedger: boolean | null;
    entries: LedgerEntry[];
    voided: LedgerEntry | null;
    note: string;
    chain: LedgerChainVerdict;
    head: Omit<LedgerHead, "chain">;
  };
};

export type AuditReliability = {
  modelBackedSteps: number;
  syntheticSteps: number;
  syntheticNodeIds: string[];
  // False when some step did not do what its node type claims, so the
  // record cannot be relied on as a regulatory conclusion.
  assessmentGrade: boolean;
  caveats: string[];
  fourEyes?: {
    initiator: string | null;
    reviewer: string | null;
    shown: boolean | null;
    note: string;
  };
};

export type AuditDrift = {
  comparable: boolean;
  executedGraphHash?: string;
  currentGraphHash?: string;
  unchanged?: boolean;
  note: string;
};

export type AuditPackage = {
  auditSchemaVersion: string;
  exportedAt: string;
  run: {
    id: string;
    status: RunStatus;
    startedAt: string;
    finishedAt: string | null;
    inputs: Record<string, unknown>;
    projectId?: string | null;
    initiator?: string | null;
    purpose?: RunPurpose;
    voided?: { at: string; by: string; reason: string } | null;
  };
  integrity: AuditIntegrity;
  reliability: AuditReliability;
  workflow: {
    id: string;
    versionAtRun: string;
    snapshot: WorkflowSnapshot | null;
    drift: AuditDrift;
  };
  adapters: {
    adapterId: string;
    versionAtRun: string | null;
    stillInRegistry: boolean;
    currentVersion: string | null;
    baseModel: string | null;
    taskType: string | null;
    status: string | null;
    trainingDataSummary: string | null;
  }[];
  decision: Run["output"];
  review: ReviewRecord | null;
  trace: TraceEntry[];
};

export type RunCreate = {
  workflowId: string;
  inputs?: Record<string, unknown>;
  // Who is starting the run. The reviewer must be someone else.
  initiator: string;
  purpose?: RunPurpose;
};

export type DocumentEntry = { name: string; size: number };
export type DocumentList = { path: string; files: DocumentEntry[] };
export type DocumentContent = { path: string; filename: string; text: string };

export type RulePrimitiveParam =
  | "target"
  | "value"
  | "values"
  | "pattern"
  | "bound"
  | "case_sensitive";

export type RulePrimitive = {
  type: string;
  name: string;
  description: string;
  params: RulePrimitiveParam[];
};

export type RuleInstance = {
  id?: string;
  name?: string;
  type: string;
  target?: string;
  value?: string;
  values?: string;
  pattern?: string;
  bound?: number | string;
  case_sensitive?: boolean;
  reason_on_fail?: string;
};

export type DatasetSource = "file" | "text" | "external" | "mock";

export type Dataset = {
  id: string;
  name: string;
  taskType: string;
  sourceType: DatasetSource;
  summary: string;
  rowCount: number;
  rows: Array<Record<string, unknown>>;
  labelColumn: string;
  textColumn: string;
  rationaleColumn: string | null;
  projectId: string | null;
  createdAt: string;
};

export type DatasetCreate = {
  name: string;
  taskType: string;
  sourceType: DatasetSource;
  summary: string;
  rowCount: number;
  labelColumn?: string;
  textColumn?: string;
  rationaleColumn?: string | null;
  projectId?: string | null;
};

// ---------------------------------------------------------------------
// Projects: one regulatory workstream. Owns workflows, failure
// ontologies and datasets; adapters and tasks are shared.
// ---------------------------------------------------------------------

export type Project = {
  id: string;
  name: string;
  description: string;
  context: string;
  createdAt: string;
  updatedAt: string;
};

export type ProjectSummary = Project & {
  counts: {
    workflows: number;
    failureOntologies: number;
    datasets: number;
    runs: number;
  };
};

export type ProjectWrite = {
  id?: string;
  name: string;
  description: string;
  context: string;
};

export type ProjectItemKind = "workflow" | "failure_ontology" | "dataset";

export type FineTuneStatus = "queued" | "running" | "completed" | "failed";

export type FineTuneHyperparams = {
  epochs: number;
  learningRate: number;
  batchSize: number;
};

export type FineTuneStep = {
  epoch: number;
  accuracy: number;
  f1: number;
  evalLoss: number;
};

export type FineTuneMetrics = {
  accuracy: number | null;
  f1: number | null;
  evalLoss: number | null;
  notes: string | null;
  history: FineTuneStep[];
};

export type TrainingPair = {
  rowId: string | null;
  prompt: string;
  completion: string;
};

export type FineTuneRun = {
  id: string;
  datasetId: string;
  baseModel: string;
  adapterName: string;
  taskType: string;
  hyperparams: FineTuneHyperparams;
  status: FineTuneStatus;
  metrics: FineTuneMetrics | null;
  producedAdapterId: string | null;
  trace: TraceEntry[];
  trainingPairs: TrainingPair[];
  progress: number;
  currentStep: number;
  totalSteps: number;
  currentEpoch: number;
  error: string | null;
  startedAt: string;
  finishedAt: string | null;
};

export type FineTuneRunCreate = {
  datasetId: string;
  baseModel: string;
  adapterName: string;
  hyperparams?: FineTuneHyperparams;
};

export type Template = {
  id: string;
  name: string;
  description: string;
  nodeCount: number;
  edgeCount: number;
};

export type TaskKind = "classifier" | "generator";

export type UnmatchedAnswer = "review" | "fail" | "unknown";

export type TaskFields = {
  name: string;
  description: string;
  promptTemplate: string;
  expectedOutput: string;
  nodeGroup: NodeGroup;
  defaultBaseModel: string;
  kind: TaskKind;
  labels: string[];
  labelDefinitions: Record<string, string>;
  labelAliases: Record<string, string[]>;
  positiveLabel: string | null;
  unmatchedAnswer: UnmatchedAnswer;
};

export type Task = TaskFields & {
  id: string;
  builtin: boolean;
  createdAt: string;
  updatedAt: string;
  // The published version this content is; null for a working copy that
  // differs from every published version.
  version: number | null;
  publishedVersion: number | null;
  contentHash: string | null;
  draft: boolean;
  archivedAt: string | null;
  archivedBy: string | null;
  archiveReason: string | null;
};

export type TaskVersionContent = {
  scheme: string;
  kind: TaskKind;
  labels: string[];
  labelDefinitions: Record<string, string>;
  labelAliases: Record<string, string[]>;
  positiveLabel: string | null;
  unmatchedAnswer: UnmatchedAnswer | null;
  promptTemplate: string;
};

export type TaskVersion = {
  id: string;
  taskId: string;
  version: number;
  name: string;
  description: string;
  content: TaskVersionContent;
  contentHash: string;
  publishedAt: string;
  publishedBy: string;
  note: string;
};

export type TaskChange = {
  change: "added" | "removed" | "changed";
  field: string;
  label?: string;
  before?: unknown;
  after?: unknown;
};

export type TaskDraft = {
  baseVersion: number | null;
  changes: TaskChange[];
  contentHash: string;
  problems: string[];
};

export type TaskUsageCounts = {
  adapters: number;
  datasetVersions: number;
  workflowNodes: number;
  runs: number;
};

export type TaskUsage = {
  adapters: {
    id: string;
    name: string;
    version: string;
    status: string;
    taskVersion: number | null;
  }[];
  datasetVersions: {
    id: string;
    datasetId: string;
    datasetName: string;
    version: number;
    status: string;
    taskVersion: number | null;
  }[];
  datasets: { id: string; name: string }[];
  workflowNodes: {
    workflowId: string;
    workflowName: string;
    projectId: string | null;
    nodeId: string;
    nodeLabel: string;
    taskVersion: number | null;
    adapterId: string | null;
  }[];
  runs: number;
  runsByVersion: Record<string, number>;
  counts: TaskUsageCounts;
  canDelete: boolean;
};

export type TaskTry = {
  prompt: string;
  promptChars: number;
  emptyFields: string[];
  answer: string;
  model: string;
  latencyMs: number;
  matched: string | null;
  version: number | null;
};

export type OllamaStatus = {
  reachable: boolean;
  baseUrl: string;
  version?: string;
  modelCount?: number;
  error?: string;
  stub?: boolean;
};

export type OllamaModel = {
  name: string;
  size: string;
  family: string;
  stub?: boolean;
};

const projectQuery = (projectId?: string | null, sep = "?") =>
  projectId ? `${sep}project=${encodeURIComponent(projectId)}` : "";

const json = (body: unknown): RequestInit => ({
  method: "POST",
  body: JSON.stringify(body),
});

export const api = {
  // Reads
  adapters: () => request<Adapter[]>("/adapters"),
  adapter: (id: string) => request<Adapter>(`/adapters/${id}`),
  workflows: (projectId?: string | null) =>
    request<Workflow[]>(`/workflows${projectQuery(projectId)}`),
  workflow: (id: string) => request<Workflow>(`/workflows/${id}`),
  runs: (projectId?: string | null) =>
    request<Run[]>(`/runs${projectQuery(projectId)}`),
  run: (id: string) => request<Run>(`/runs/${id}`),
  ollamaStatus: () => request<OllamaStatus>("/ollama/status"),
  ollamaModels: () => request<OllamaModel[]>("/ollama/models"),

  // Writes
  createAdapter: (payload: Adapter) => request<Adapter>("/adapters", json(payload)),
  replaceAdapter: (id: string, payload: Adapter) =>
    request<Adapter>(`/adapters/${id}`, { ...json(payload), method: "PUT" }),
  deleteAdapter: (id: string) =>
    requestVoid(`/adapters/${id}`, { method: "DELETE" }),
  changeAdapterStatus: (
    id: string,
    payload: { status: string; actor: string; note: string },
  ) => request<Adapter>(`/adapters/${id}/status`, json(payload)),
  adapterHistory: (id: string) =>
    request<LedgerEntry[]>(`/adapters/${id}/history`),

  ledgerHead: () => request<LedgerHead>("/ledger/head"),

  createWorkflow: (payload: Workflow) =>
    request<Workflow>("/workflows", json(payload)),
  createBlankWorkflow: (name: string, projectId?: string | null) =>
    request<Workflow>(
      `/workflows/blank?name=${encodeURIComponent(name)}${projectQuery(projectId, "&")}`,
      { method: "POST" },
    ),
  replaceWorkflow: (id: string, payload: Workflow) =>
    request<Workflow>(`/workflows/${id}`, { ...json(payload), method: "PUT" }),
  deleteWorkflow: (id: string) =>
    requestVoid(`/workflows/${id}`, { method: "DELETE" }),

  createRun: (payload: RunCreate) => request<Run>("/runs", json(payload)),
  // Runs can't be deleted; a run that shouldn't count is voided.
  voidRun: (id: string, payload: { actor: string; reason: string }) =>
    request<Run>(`/runs/${id}/void`, json(payload)),
  reviewRun: (id: string, payload: ReviewDecision) =>
    request<Run>(`/runs/${id}/review`, json(payload)),
  reviewContext: (runId: string) =>
    request<ReviewContext>(`/runs/${runId}/review-context`),
  documentText: (runId: string, index: number, start: number, end: number) =>
    request<DocumentWindow>(
      `/runs/${runId}/documents/${index}/text?start=${start}&end=${end}`,
    ),
  documentFileUrl: (runId: string, index: number) =>
    `${API_BASE_URL}/runs/${runId}/documents/${index}/file`,
  artifactUrl: (runId: string, nodeId: string) =>
    `${API_BASE_URL}/runs/${runId}/artifacts/${nodeId}`,
  auditRecord: (runId: string) =>
    request<AuditPackage>(`/runs/${runId}/audit`),
  auditUrl: (runId: string, format: "json" | "md") =>
    `${API_BASE_URL}/runs/${runId}/audit?format=${format}&download=true`,

  datasets: (projectId?: string | null) =>
    request<Dataset[]>(`/datasets${projectQuery(projectId)}`),
  dataset: (id: string) => request<Dataset>(`/datasets/${id}`),
  createDataset: (payload: DatasetCreate) =>
    request<Dataset>("/datasets", json(payload)),
  deleteDataset: (id: string) =>
    requestVoid(`/datasets/${id}`, { method: "DELETE" }),

  listDocuments: (path: string) =>
    request<DocumentList>(
      `/documents/list?path=${encodeURIComponent(path)}`,
    ),
  readDocument: (path: string, filename: string) =>
    request<DocumentContent>(
      `/documents/read?path=${encodeURIComponent(path)}&filename=${encodeURIComponent(filename)}`,
    ),

  rulePrimitives: () => request<RulePrimitive[]>("/rules/primitives"),

  finetuneRuns: () => request<FineTuneRun[]>("/finetune"),
  finetuneRun: (id: string) => request<FineTuneRun>(`/finetune/${id}`),
  createFinetuneRun: (payload: FineTuneRunCreate) =>
    request<FineTuneRun>("/finetune", json(payload)),
  deleteFinetuneRun: (id: string) =>
    requestVoid(`/finetune/${id}`, { method: "DELETE" }),

  templates: () => request<Template[]>("/templates"),
  cloneTemplate: (id: string, projectId?: string | null) =>
    request<Workflow>(`/templates/${id}/clone${projectQuery(projectId)}`, {
      method: "POST",
    }),

  tasks: (group?: NodeGroup) =>
    request<Task[]>(`/tasks${group ? `?group=${group}` : ""}`),
  task: (id: string) => request<Task>(`/tasks/${id}`),
  createTask: (payload: TaskFields & { id?: string }) =>
    request<Task>("/tasks", json(payload)),
  replaceTask: (id: string, payload: TaskFields) =>
    request<Task>(`/tasks/${id}`, { ...json(payload), method: "PUT" }),
  taskUsageCounts: () =>
    request<Record<string, TaskUsageCounts>>("/tasks/usage"),
  taskFields: () => request<{ task: string[]; run: string[] }>("/tasks/fields"),
  taskVersions: (id: string) => request<TaskVersion[]>(`/tasks/${id}/versions`),
  taskDraft: (id: string) => request<TaskDraft>(`/tasks/${id}/draft`),
  publishTask: (id: string, payload: { actor: string; note: string }) =>
    request<TaskVersion>(`/tasks/${id}/publish`, json(payload)),
  archiveTask: (id: string, payload: { actor: string; reason: string }) =>
    request<Task>(`/tasks/${id}/archive`, json(payload)),
  restoreTask: (id: string, payload: { actor: string; reason: string }) =>
    request<Task>(`/tasks/${id}/restore`, json(payload)),
  taskUsage: (id: string) => request<TaskUsage>(`/tasks/${id}/usage`),
  tryTask: (id: string, payload: { text: string; version?: number | null }) =>
    request<TaskTry>(`/tasks/${id}/try`, json(payload)),
  deleteTask: (id: string) => requestVoid(`/tasks/${id}`, { method: "DELETE" }),

  failureOntologies: (projectId?: string | null) =>
    request<FailureOntology[]>(`/failure-ontologies${projectQuery(projectId)}`),
  failureOntology: (id: string) =>
    request<FailureOntology>(`/failure-ontologies/${id}`),
  failureOntologyVersion: (id: string, version: string) =>
    request<FailureOntology>(`/failure-ontologies/${id}/versions/${version}`),
  failureOntologyStats: (id: string) =>
    request<FailureOntologyStats>(`/failure-ontologies/${id}/stats`),
  createFailureOntology: (payload: FailureOntologyWrite) =>
    request<FailureOntology>("/failure-ontologies", json(payload)),
  replaceFailureOntology: (id: string, payload: FailureOntologyWrite) =>
    request<FailureOntology>(`/failure-ontologies/${id}`, {
      ...json(payload),
      method: "PUT",
    }),
  deleteFailureOntology: (id: string) =>
    requestVoid(`/failure-ontologies/${id}`, { method: "DELETE" }),

  projects: () => request<ProjectSummary[]>("/projects"),
  project: (id: string) => request<ProjectSummary>(`/projects/${id}`),
  createProject: (payload: ProjectWrite) =>
    request<Project>("/projects", json(payload)),
  updateProject: (id: string, payload: ProjectWrite) =>
    request<Project>(`/projects/${id}`, { ...json(payload), method: "PUT" }),
  deleteProject: (id: string) =>
    requestVoid(`/projects/${id}`, { method: "DELETE" }),
  // projectId null: no project (for a failure ontology, that means shared).
  moveToProject: (kind: ProjectItemKind, id: string, projectId: string | null) =>
    requestVoid("/projects/move", json({ kind, id, projectId })),
};
