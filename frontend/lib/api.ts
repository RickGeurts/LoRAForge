const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8001";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE_URL}${path}`, {
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    throw new Error(`API ${path} failed: ${res.status} ${res.statusText}`);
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
    throw new Error(`API ${path} failed: ${res.status} ${res.statusText}`);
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
  createdAt: string;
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
};

export type WorkflowEdge = { id: string; source: string; target: string };

export type Workflow = {
  id: string;
  name: string;
  version: string;
  description: string | null;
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

export type ReviewRecord = {
  nodeId: string;
  nodeLabel: string;
  decision: ReviewDecisionValue;
  reviewer: string;
  note: string;
  reviewedAt: string;
};

export type ReviewDecision = {
  decision: ReviewDecisionValue;
  reviewer?: string;
  note?: string;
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
};

export type Run = {
  id: string;
  workflowId: string;
  workflowVersion: string;
  status: RunStatus;
  inputs: Record<string, unknown>;
  output: {
    decision: string;
    confidence: number;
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
};

export type RunCreate = {
  workflowId: string;
  inputs?: Record<string, unknown>;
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
};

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

export type Task = {
  id: string;
  name: string;
  description: string;
  promptTemplate: string;
  expectedOutput: string;
  nodeGroup: NodeGroup;
  defaultBaseModel: string;
  kind: TaskKind;
  labels: string[];
  builtin: boolean;
  createdAt: string;
  updatedAt: string;
};

// ---- spider / crawl -------------------------------------------------------

export type CrawlStatus =
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "stopped";

export type CandidateStatus =
  | "pending"
  | "approved"
  | "rejected"
  // Scored below the source's relevance floor; never entered the queue.
  | "skipped";

export type CrawlSource = {
  id: string;
  name: string;
  rootUrl: string;
  allowedDomains: string[];
  maxDepth: number;
  maxPages: number;
  delaySeconds: number;
  relevanceFloor: number;
  enabled: boolean;
  notes: string;
  createdAt: string;
};

export type CrawlSourceCreate = {
  name: string;
  rootUrl: string;
  allowedDomains?: string[];
  maxDepth?: number;
  maxPages?: number;
  delaySeconds?: number;
  relevanceFloor?: number;
  enabled?: boolean;
  notes?: string;
};

export type CrawlEvent = {
  at: string;
  kind: string;
  message: string;
  url: string | null;
};

export type CrawlRun = {
  id: string;
  sourceId: string;
  sourceName: string;
  status: CrawlStatus;
  progress: number;
  pagesVisited: number;
  pagesQueued: number;
  candidatesFound: number;
  bytesDownloaded: number;
  stopRequested: boolean;
  events: CrawlEvent[];
  error: string | null;
  startedAt: string;
  finishedAt: string | null;
};

export type Candidate = {
  id: string;
  runId: string;
  sourceId: string;
  url: string;
  filename: string;
  contentHash: string;
  byteSize: number;
  contentType: string;
  httpStatus: number;
  referrer: string | null;
  title: string;
  textSnippet: string;
  pageCount: number | null;
  score: number;
  reasoning: string;
  scoredBy: string;
  instrumentClasses: string[];
  status: CandidateStatus;
  reviewer: string | null;
  decisionNote: string;
  decidedAt: string | null;
  storedPath: string | null;
  fetchedAt: string;
};

export type CandidateDecision = {
  decision: "approved" | "rejected";
  reviewer?: string;
  note?: string;
};

// ---- source discovery -----------------------------------------------------

export type Institution = {
  id: string;
  name: string;
  country: string;
  lei: string | null;
  domain: string | null;
  seedUrl: string | null;
  sourceId: string | null;
  notes: string;
  createdAt: string;
};

export type DiscoveryRun = {
  id: string;
  status: CrawlStatus;
  progress: number;
  institutionsTotal: number;
  institutionsDone: number;
  pagesVisited: number;
  candidatesFound: number;
  stopRequested: boolean;
  events: CrawlEvent[];
  error: string | null;
  startedAt: string;
  finishedAt: string | null;
};

export type SourceCandidate = {
  id: string;
  discoveryRunId: string;
  institutionId: string;
  institutionName: string;
  url: string;
  title: string;
  score: number;
  reasoning: string;
  scoredBy: string;
  signals: string[];
  pdfLinkCount: number;
  textSnippet: string;
  status: CandidateStatus;
  reviewer: string | null;
  decisionNote: string;
  decidedAt: string | null;
  createdSourceId: string | null;
  supersededByUrl: string | null;
  suppliedByReviewer: boolean;
  foundAt: string;
};

export type SourceCandidateDecision = {
  decision: "approved" | "rejected";
  reviewer?: string;
  note?: string;
  maxDepth?: number;
  maxPages?: number;
  // Supply a better page instead: the proposed one is rejected and this
  // one is fetched, scored, and registered in its place.
  alternativeUrl?: string;
};

export type DocumentRow = {
  id: string;
  filename: string;
  url: string;
  sourceId: string;
  sourceName: string;
  score: number;
  pageCount: number | null;
  byteSize: number;
  instrumentClasses: string[];
  reasoning: string;
  status: CandidateStatus;
  reviewer: string | null;
  storedPath: string | null;
};

export type DocumentPage = {
  total: number;
  counts: Record<string, number>;
  instruments: Record<string, number>;
  sources: Array<{ id: string; name: string }>;
  items: DocumentRow[];
};

export type DocumentQuery = {
  status?: string;
  sourceId?: string;
  instrument?: string;
  minScore?: number;
  maxScore?: number;
  q?: string;
  limit?: number;
  offset?: number;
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

const json = (body: unknown): RequestInit => ({
  method: "POST",
  body: JSON.stringify(body),
});

export const api = {
  // Reads
  adapters: () => request<Adapter[]>("/adapters"),
  adapter: (id: string) => request<Adapter>(`/adapters/${id}`),
  workflows: () => request<Workflow[]>("/workflows"),
  workflow: (id: string) => request<Workflow>(`/workflows/${id}`),
  runs: () => request<Run[]>("/runs"),
  run: (id: string) => request<Run>(`/runs/${id}`),
  ollamaStatus: () => request<OllamaStatus>("/ollama/status"),
  ollamaModels: () => request<OllamaModel[]>("/ollama/models"),

  // Writes
  createAdapter: (payload: Adapter) => request<Adapter>("/adapters", json(payload)),
  replaceAdapter: (id: string, payload: Adapter) =>
    request<Adapter>(`/adapters/${id}`, { ...json(payload), method: "PUT" }),
  deleteAdapter: (id: string) =>
    requestVoid(`/adapters/${id}`, { method: "DELETE" }),

  createWorkflow: (payload: Workflow) =>
    request<Workflow>("/workflows", json(payload)),
  createBlankWorkflow: (name: string) =>
    request<Workflow>(
      `/workflows/blank?name=${encodeURIComponent(name)}`,
      { method: "POST" },
    ),
  replaceWorkflow: (id: string, payload: Workflow) =>
    request<Workflow>(`/workflows/${id}`, { ...json(payload), method: "PUT" }),
  deleteWorkflow: (id: string) =>
    requestVoid(`/workflows/${id}`, { method: "DELETE" }),

  createRun: (payload: RunCreate) => request<Run>("/runs", json(payload)),
  deleteRun: (id: string) => requestVoid(`/runs/${id}`, { method: "DELETE" }),
  reviewRun: (id: string, payload: ReviewDecision) =>
    request<Run>(`/runs/${id}/review`, json(payload)),
  artifactUrl: (runId: string, nodeId: string) =>
    `${API_BASE_URL}/runs/${runId}/artifacts/${nodeId}`,

  institutions: (resolved?: boolean) =>
    request<Institution[]>(
      `/discovery/institutions${resolved === undefined ? "" : `?resolved=${resolved}`}`,
    ),
  importInstitutions: (text: string, defaultCountry = "") =>
    request<Institution[]>(
      "/discovery/institutions/import",
      json({ text, defaultCountry }),
    ),
  deleteInstitution: (id: string) =>
    requestVoid(`/discovery/institutions/${id}`, { method: "DELETE" }),

  discoveryRuns: () => request<DiscoveryRun[]>("/discovery/runs"),
  discoveryRun: (id: string) => request<DiscoveryRun>(`/discovery/runs/${id}`),
  startDiscovery: (payload: {
    institutionIds?: string[];
    maxPagesPerSite?: number;
    maxDepth?: number;
    relevanceFloor?: number;
  }) => request<DiscoveryRun>("/discovery/runs", json(payload)),
  stopDiscovery: (id: string) =>
    request<DiscoveryRun>(`/discovery/runs/${id}/stop`, { method: "POST" }),
  deleteDiscoveryRun: (id: string) =>
    requestVoid(`/discovery/runs/${id}`, { method: "DELETE" }),

  sourceCandidates: (params?: { runId?: string; status?: CandidateStatus }) => {
    const query = new URLSearchParams();
    if (params?.runId) query.set("runId", params.runId);
    if (params?.status) query.set("status", params.status);
    const suffix = query.toString() ? `?${query}` : "";
    return request<SourceCandidate[]>(`/discovery/candidates${suffix}`);
  },
  supplyInstitutionSource: (
    institutionId: string,
    payload: {
      url: string;
      reviewer: string;
      note?: string;
      maxDepth?: number;
      maxPages?: number;
    },
  ) =>
    request<{
      sourceId: string;
      rootUrl: string;
      scored: boolean;
      score: number | null;
      note: string;
    }>(`/discovery/institutions/${institutionId}/source`, json(payload)),

  decideSourceCandidates: (
    candidateIds: string[],
    payload: SourceCandidateDecision,
  ) =>
    request<{ decided: number; decision: string; sourcesCreated: number }>(
      "/discovery/candidates/decide",
      json({ candidateIds, ...payload }),
    ),
  decideSourceCandidate: (id: string, payload: SourceCandidateDecision) =>
    request<SourceCandidate>(
      `/discovery/candidates/${id}/decision`,
      json(payload),
    ),

  documents: (params: DocumentQuery = {}) => {
    const query = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== "") query.set(k, String(v));
    }
    const suffix = query.toString() ? `?${query}` : "";
    return request<DocumentPage>(`/crawl/documents${suffix}`);
  },
  decideDocuments: (payload: {
    decision: "approved" | "rejected";
    reviewer: string;
    note?: string;
    ids?: string[];
    filter?: Omit<DocumentQuery, "limit" | "offset">;
    expectedCount?: number;
  }) =>
    request<{ decided: number; decision: string }>(
      "/crawl/documents/decide",
      json(payload),
    ),

  crawlSources: () => request<CrawlSource[]>("/crawl/sources"),
  createCrawlSource: (payload: CrawlSourceCreate) =>
    request<CrawlSource>("/crawl/sources", json(payload)),
  updateCrawlSource: (id: string, payload: CrawlSourceCreate) =>
    request<CrawlSource>(`/crawl/sources/${id}`, {
      ...json(payload),
      method: "PUT",
    }),
  deleteCrawlSource: (id: string) =>
    requestVoid(`/crawl/sources/${id}`, { method: "DELETE" }),

  crawlRuns: () => request<CrawlRun[]>("/crawl/runs"),
  crawlRun: (id: string) => request<CrawlRun>(`/crawl/runs/${id}`),
  startCrawl: (sourceId: string) =>
    request<CrawlRun>("/crawl/runs", json({ sourceId })),
  stopCrawl: (id: string) =>
    request<CrawlRun>(`/crawl/runs/${id}/stop`, { method: "POST" }),
  deleteCrawlRun: (id: string) =>
    requestVoid(`/crawl/runs/${id}`, { method: "DELETE" }),

  candidates: (params?: { runId?: string; status?: CandidateStatus }) => {
    const query = new URLSearchParams();
    if (params?.runId) query.set("runId", params.runId);
    if (params?.status) query.set("status", params.status);
    const suffix = query.toString() ? `?${query}` : "";
    return request<Candidate[]>(`/crawl/candidates${suffix}`);
  },
  rescoreCandidates: (runId?: string) =>
    request<{
      rescored: number;
      queued: number;
      skipped: number;
      cacheMissing: number;
      scoredBy: string;
    }>(
      `/crawl/candidates/rescore${runId ? `?runId=${encodeURIComponent(runId)}` : ""}`,
      { method: "POST" },
    ),
  decideCandidate: (id: string, payload: CandidateDecision) =>
    request<Candidate>(`/crawl/candidates/${id}/decision`, json(payload)),
  decideCandidates: (
    candidateIds: string[],
    payload: CandidateDecision,
  ) =>
    request<Candidate[]>(
      "/crawl/candidates/decisions",
      json({ candidateIds, ...payload }),
    ),
  candidateDownloadUrl: (id: string) =>
    `${API_BASE_URL}/crawl/candidates/${id}/download`,

  datasets: () => request<Dataset[]>("/datasets"),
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
  cloneTemplate: (id: string) =>
    request<Workflow>(`/templates/${id}/clone`, { method: "POST" }),

  tasks: (group?: NodeGroup) =>
    request<Task[]>(`/tasks${group ? `?group=${group}` : ""}`),
  task: (id: string) => request<Task>(`/tasks/${id}`),
  createTask: (payload: {
    id?: string;
    name: string;
    description: string;
    promptTemplate: string;
    expectedOutput: string;
    nodeGroup: NodeGroup;
    defaultBaseModel: string;
    kind: TaskKind;
    labels: string[];
  }) => request<Task>("/tasks", json(payload)),
  replaceTask: (
    id: string,
    payload: {
      name: string;
      description: string;
      promptTemplate: string;
      expectedOutput: string;
      nodeGroup: NodeGroup;
      defaultBaseModel: string;
      kind: TaskKind;
      labels: string[];
    },
  ) => request<Task>(`/tasks/${id}`, { ...json(payload), method: "PUT" }),
  deleteTask: (id: string) => requestVoid(`/tasks/${id}`, { method: "DELETE" }),
};
