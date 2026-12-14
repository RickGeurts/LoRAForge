"use client";

import { Pencil, RefreshCw, Trash2 } from "lucide-react";
import "@xyflow/react/dist/style.css";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  addEdge,
  useEdgesState,
  useNodesState,
  useReactFlow,
  Handle,
  Position,
  MarkerType,
  type Connection,
  type Edge,
  type EdgeTypes,
  type Node,
  type NodeProps,
  type NodeTypes,
} from "@xyflow/react";

import {
  api,
  type Adapter,
  type DocumentEntry,
  allModes,
  type FailureOntology,
  type NodeGroup,
  type RuleInstance,
  type RulePrimitive,
  type RulePrimitiveParam,
  type Task,
  type Workflow as ApiWorkflow,
  type ReviewForm,
} from "@/lib/api";
import { NodeGuide } from "@/components/node-guide";
import { GateBuilder } from "@/components/review-gate/gate-builder";
import { BLOCKS, exampleForm } from "@/lib/review-gate";
import { TaskChip } from "@/components/task-chip";
import { useActingAs } from "@/lib/acting-as";

type PaletteItem = { group: NodeGroup; type: string; label: string };

// Single source of truth for the palette. AI is just two generic kinds
// — Classifier and Generator — each bound to a Task in the drawer.
const PALETTE: PaletteItem[] = [
  { group: "documents", type: "document_handler", label: "Document Handler" },
  { group: "documents", type: "pdf_extractor", label: "PDF Extractor" },
  { group: "documents", type: "clause_extractor", label: "Clause Extractor" },
  { group: "ai", type: "classifier", label: "Classifier" },
  { group: "ai", type: "generator", label: "Generator" },
  { group: "rules", type: "validator", label: "Validator" },
  { group: "rules", type: "rules_threshold", label: "Rules Threshold" },
  { group: "rules", type: "ai_confidence_filter", label: "AI Confidence Filter" },
  { group: "logic", type: "router", label: "Router" },
  { group: "logic", type: "human_review", label: "Human Review" },
  { group: "output", type: "decision_output", label: "Decision Output" },
  { group: "output", type: "report_generator", label: "Report Generator" },
  { group: "output", type: "transformer", label: "Transformer" },
];

const AI_KINDS = new Set(["classifier", "generator"]);

function slugifySlot(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9_]+/g, "_")
    .replace(/^_+|_+$/g, "");
}

const GROUP_ORDER: NodeGroup[] = ["documents", "ai", "rules", "logic", "output"];

const GROUP_LABELS: Record<NodeGroup, string> = {
  documents: "Documents",
  ai: "AI",
  rules: "Rules",
  logic: "Logic",
  output: "Output",
};

const GROUP_TONE: Record<NodeGroup, { border: string; bg: string; dot: string }> = {
  documents: {
    border: "border-sky-300 dark:border-sky-800",
    bg: "bg-sky-50 dark:bg-sky-950/40",
    dot: "bg-sky-500",
  },
  ai: {
    border: "border-violet-300 dark:border-violet-800",
    bg: "bg-violet-50 dark:bg-violet-950/40",
    dot: "bg-violet-500",
  },
  rules: {
    border: "border-amber-300 dark:border-amber-800",
    bg: "bg-amber-50 dark:bg-amber-950/40",
    dot: "bg-amber-500",
  },
  logic: {
    border: "border-pink-300 dark:border-pink-800",
    bg: "bg-pink-50 dark:bg-pink-950/40",
    dot: "bg-pink-500",
  },
  output: {
    border: "border-emerald-300 dark:border-emerald-800",
    bg: "bg-emerald-50 dark:bg-emerald-950/40",
    dot: "bg-emerald-500",
  },
};

const DRAG_MIME = "application/loraforge-node";

type FlowNodeData = {
  group: NodeGroup;
  label: string;
  nodeType: string;
  config: Record<string, unknown>;
  adapterId: string | null;
  // Display-only — set during workflowToFlow so the node card can show
  // a human-readable badge without redoing the lookup on every render.
  adapterLabel: string | null;
  failureOntologyId: string | null;
  failureModeScope: string[];
};

type FlowNode = Node<FlowNodeData, "loraforge">;

function LoraForgeNode({ data }: NodeProps<FlowNode>) {
  const tone = GROUP_TONE[data.group];
  return (
    <div
      className={`rounded-md border ${tone.border} ${tone.bg} px-3 py-2 shadow-sm min-w-[160px]`}
    >
      <Handle type="target" position={Position.Left} className="!bg-zinc-400" />
      <div className="flex items-center gap-2">
        <span className={`inline-block w-2 h-2 rounded-full ${tone.dot}`} />
        <span className="text-xs uppercase tracking-wide text-zinc-500">
          {GROUP_LABELS[data.group]}
        </span>
      </div>
      <p className="mt-1 text-sm font-medium text-zinc-900 dark:text-zinc-50">
        {data.label}
      </p>
      <p className="text-[10px] font-mono text-zinc-500">{data.nodeType}</p>
      {data.adapterId ? (
        <p className="mt-1 text-[10px] font-mono text-zinc-700 dark:text-zinc-300 bg-white/60 dark:bg-zinc-900/60 rounded px-1 py-0.5 truncate max-w-[180px]">
          ⚡ {data.adapterLabel ?? data.adapterId}
        </p>
      ) : data.group === "ai" ? (
        <p className="mt-1 text-[10px] text-zinc-400 italic">no adapter bound</p>
      ) : null}
      {data.failureOntologyId ? (
        <p
          className="mt-1 text-[10px] text-zinc-600 dark:text-zinc-400 truncate max-w-[180px]"
          title={`Reviewers tag this step with failure ontology ${data.failureOntologyId}`}
        >
          ⚑ {data.failureModeScope.length > 0
            ? `${data.failureModeScope.length} failure branch${data.failureModeScope.length === 1 ? "" : "es"}`
            : "failure ontology"}
        </p>
      ) : null}
      {data.nodeType === "document_handler" && data.config.path ? (
        <p className="mt-1 text-[10px] font-mono text-zinc-700 dark:text-zinc-300 bg-white/60 dark:bg-zinc-900/60 rounded px-1 py-0.5 truncate max-w-[180px]">
          📁 {String(data.config.path).split(/[\\/]/).slice(-2).join("/")}
        </p>
      ) : null}
      <Handle type="source" position={Position.Right} className="!bg-zinc-400" />
    </div>
  );
}

const NODE_TYPES: NodeTypes = { loraforge: LoraForgeNode };
const EDGE_TYPES: EdgeTypes = {};

function autoPosition(index: number): { x: number; y: number } {
  return { x: 40 + (index % 6) * 220, y: 80 + Math.floor(index / 6) * 140 };
}

function adapterLabelFor(
  id: string | null,
  adapters: Adapter[],
): string | null {
  if (!id) return null;
  const a = adapters.find((x) => x.id === id);
  return a ? `${a.name} v${a.version}` : id;
}

function workflowToFlow(
  workflow: ApiWorkflow,
  adapters: Adapter[],
): { nodes: FlowNode[]; edges: Edge[] } {
  const nodes: FlowNode[] = workflow.nodes.map((n, i) => ({
    id: n.id,
    type: "loraforge",
    position: n.position ?? autoPosition(i),
    data: {
      group: n.group,
      label: n.label,
      nodeType: n.type,
      config: n.config,
      adapterId: n.adapterId ?? null,
      adapterLabel: adapterLabelFor(n.adapterId ?? null, adapters),
      failureOntologyId: n.failureOntologyId ?? null,
      failureModeScope: n.failureModeScope ?? [],
    },
  }));
  const edges: Edge[] = workflow.edges.map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
    markerEnd: { type: MarkerType.ArrowClosed },
  }));
  return { nodes, edges };
}

function flowToWorkflow(
  base: ApiWorkflow,
  nodes: FlowNode[],
  edges: Edge[],
): ApiWorkflow {
  return {
    ...base,
    nodes: nodes.map((n) => ({
      id: n.id,
      type: n.data.nodeType,
      group: n.data.group,
      label: n.data.label,
      config: n.data.config,
      position: { x: n.position.x, y: n.position.y },
      adapterId: n.data.adapterId,
      failureOntologyId: n.data.failureOntologyId,
      failureModeScope: n.data.failureOntologyId ? n.data.failureModeScope : [],
    })),
    edges: edges.map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
    })),
    updatedAt: new Date().toISOString(),
  };
}

function findUpstreamClassifierTask(
  nodeId: string,
  nodes: FlowNode[],
  edges: Edge[],
  aiTasks: Task[],
): Task | null {
  const taskById = new Map(aiTasks.map((t) => [t.id, t]));
  const visited = new Set<string>();
  const queue: string[] = [nodeId];
  while (queue.length > 0) {
    const current = queue.shift()!;
    if (visited.has(current)) continue;
    visited.add(current);
    for (const e of edges) {
      if (e.target !== current) continue;
      const source = nodes.find((n) => n.id === e.source);
      if (!source) continue;
      if (source.data.group === "ai") {
        const taskId = source.data.config.task_id;
        if (typeof taskId === "string") {
          const task = taskById.get(taskId);
          if (task && task.kind === "classifier") return task;
        }
      }
      queue.push(source.id);
    }
  }
  return null;
}

function hasCycle(nodes: FlowNode[], edges: Edge[]): boolean {
  const adj = new Map<string, string[]>();
  for (const n of nodes) adj.set(n.id, []);
  for (const e of edges) adj.get(e.source)?.push(e.target);
  const WHITE = 0, GRAY = 1, BLACK = 2;
  const color = new Map<string, number>();
  for (const n of nodes) color.set(n.id, WHITE);

  const visit = (id: string): boolean => {
    color.set(id, GRAY);
    for (const next of adj.get(id) ?? []) {
      const c = color.get(next) ?? WHITE;
      if (c === GRAY) return true;
      if (c === WHITE && visit(next)) return true;
    }
    color.set(id, BLACK);
    return false;
  };

  for (const n of nodes) {
    if (color.get(n.id) === WHITE && visit(n.id)) return true;
  }
  return false;
}

function validate(nodes: FlowNode[], edges: Edge[]): string | null {
  if (nodes.length === 0) return "Workflow is empty.";
  if (!nodes.some((n) => n.data.group === "documents"))
    return "Workflow must have at least one input node (Documents group).";
  if (!nodes.some((n) => n.data.group === "output"))
    return "Workflow must have at least one output node (Output group).";
  if (hasCycle(nodes, edges))
    return "Workflow has a cycle. Remove the back-edge before saving.";
  for (const n of nodes) {
    if (n.data.nodeType === "router") {
      const targets = new Set(edges.filter((e) => e.source === n.id).map((e) => e.target));
      const yes = n.data.config.true_target;
      const no = n.data.config.false_target;
      if (typeof n.data.config.field !== "string" || !n.data.config.field.trim()) {
        return `Router "${n.data.label}" needs a field to check — open it and set one.`;
      }
      if (typeof yes !== "string" || !targets.has(yes)) {
        return `Router "${n.data.label}" needs a connected "yes" path — open it and pick one.`;
      }
      if (typeof no === "string" && no && !targets.has(no)) {
        return `Router "${n.data.label}": its "no" path is no longer connected.`;
      }
      const stray = [...targets].filter((t) => t !== yes && t !== no);
      if (stray.length) {
        return `Router "${n.data.label}" has a connection that is neither its "yes" nor its "no" path.`;
      }
    }
    if (AI_KINDS.has(n.data.nodeType)) {
      const taskId = n.data.config.task_id;
      if (typeof taskId !== "string" || !taskId.trim()) {
        return `AI node "${n.data.label}" needs a Task — open it and pick one in the drawer.`;
      }
    }
  }
  return null;
}

export function WorkflowEditor({
  workflow,
  adapters,
  aiTasks,
  primitives,
  ontologies = [],
}: {
  workflow: ApiWorkflow;
  adapters: Adapter[];
  aiTasks: Task[];
  primitives: RulePrimitive[];
  ontologies?: FailureOntology[];
}) {
  return (
    <ReactFlowProvider>
      <EditorInner
        workflow={workflow}
        adapters={adapters}
        aiTasks={aiTasks}
        primitives={primitives}
        ontologies={ontologies}
      />
    </ReactFlowProvider>
  );
}

function EditorInner({
  workflow,
  adapters,
  aiTasks,
  primitives,
  ontologies,
}: {
  workflow: ApiWorkflow;
  adapters: Adapter[];
  aiTasks: Task[];
  primitives: RulePrimitive[];
  ontologies: FailureOntology[];
}) {
  const initial = useMemo(
    () => workflowToFlow(workflow, adapters),
    [workflow, adapters],
  );
  const palette = PALETTE;
  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode>(initial.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(initial.edges);
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);
  const [actingAs, setActingAs] = useActingAs();
  // A test run may try adapters nobody has validated yet; its record
  // says it is not a decision.
  const [testRun, setTestRun] = useState(false);
  const [editingNodeId, setEditingNodeId] = useState<string | null>(null);
  const [message, setMessage] = useState<{ tone: "ok" | "err"; text: string } | null>(null);
  const { screenToFlowPosition } = useReactFlow();
  const router = useRouter();

  const nodeTypes = useMemo(() => NODE_TYPES, []);
  const edgeTypes = useMemo(() => EDGE_TYPES, []);

  const onConnect = useCallback(
    (conn: Connection) => {
      if (conn.source === conn.target) return;
      setEdges((eds) =>
        addEdge({ ...conn, markerEnd: { type: MarkerType.ArrowClosed } }, eds),
      );
    },
    [setEdges],
  );

  const onDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
  }, []);

  const onDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      const raw = e.dataTransfer.getData(DRAG_MIME);
      if (!raw) return;
      const item = JSON.parse(raw) as PaletteItem;
      const position = screenToFlowPosition({ x: e.clientX, y: e.clientY });
      const id = `n_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
      const newNode: FlowNode = {
        id,
        type: "loraforge",
        position,
        data: {
          group: item.group,
          label: item.label,
          nodeType: item.type,
          config: {},
          adapterId: null,
          adapterLabel: null,
          failureOntologyId: null,
          failureModeScope: [],
        },
      };
      setNodes((ns) => [...ns, newNode]);
    },
    [screenToFlowPosition, setNodes],
  );

  const onSave = useCallback(async () => {
    const err = validate(nodes, edges);
    if (err) {
      setMessage({ tone: "err", text: err });
      return;
    }
    setSaving(true);
    setMessage(null);
    try {
      const updated = flowToWorkflow(workflow, nodes, edges);
      await api.replaceWorkflow(workflow.id, updated);
      setMessage({ tone: "ok", text: "Saved." });
    } catch (e) {
      setMessage({
        tone: "err",
        text: e instanceof Error ? e.message : "Save failed.",
      });
    } finally {
      setSaving(false);
    }
  }, [workflow, nodes, edges]);

  const onRun = useCallback(async () => {
    const err = validate(nodes, edges);
    if (err) {
      setMessage({ tone: "err", text: err });
      return;
    }
    const initiator = actingAs.trim();
    if (!initiator) {
      setMessage({
        tone: "err",
        text: "Enter your name before running: the run is recorded against it, and someone else must review it.",
      });
      return;
    }
    setRunning(true);
    setMessage(null);
    try {
      // Save first so the run executes against the canvas state, not stale DB.
      const updated = flowToWorkflow(workflow, nodes, edges);
      await api.replaceWorkflow(workflow.id, updated);
      const run = await api.createRun({
        workflowId: workflow.id,
        inputs: {},
        initiator,
        purpose: testRun ? "test" : "decision",
      });
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setMessage({
        tone: "err",
        text: e instanceof Error ? e.message : "Run failed.",
      });
      setRunning(false);
    }
  }, [workflow, nodes, edges, router, actingAs, testRun]);

  const onNodeDoubleClick = useCallback(
    (_: React.MouseEvent, node: Node) => setEditingNodeId(node.id),
    [],
  );

  const setNodeAdapter = useCallback(
    (nodeId: string, adapterId: string | null) => {
      setNodes((ns) =>
        ns.map((n) =>
          n.id === nodeId
            ? {
                ...n,
                data: {
                  ...n.data,
                  adapterId,
                  adapterLabel: adapterLabelFor(adapterId, adapters),
                },
              }
            : n,
        ),
      );
    },
    [setNodes, adapters],
  );

  const setNodeConfigValue = useCallback(
    (nodeId: string, key: string, value: string | null) => {
      setNodes((ns) =>
        ns.map((n) => {
          if (n.id !== nodeId) return n;
          const next = { ...n.data.config };
          if (value === null || value === "") {
            delete next[key];
          } else {
            next[key] = value;
          }
          return { ...n, data: { ...n.data, config: next } };
        }),
      );
    },
    [setNodes],
  );

  const setNodeConfigField = useCallback(
    (nodeId: string, key: string, value: unknown) => {
      setNodes((ns) =>
        ns.map((n) => {
          if (n.id !== nodeId) return n;
          const next = { ...n.data.config, [key]: value };
          return { ...n, data: { ...n.data, config: next } };
        }),
      );
    },
    [setNodes],
  );

  const setNodeFailureBinding = useCallback(
    (nodeId: string, ontologyId: string | null, scope: string[]) => {
      setNodes((ns) =>
        ns.map((n) =>
          n.id === nodeId
            ? {
                ...n,
                data: {
                  ...n.data,
                  failureOntologyId: ontologyId,
                  failureModeScope: ontologyId ? scope : [],
                },
              }
            : n,
        ),
      );
    },
    [setNodes],
  );

  const setNodeLabel = useCallback(
    (nodeId: string, label: string) => {
      setNodes((ns) =>
        ns.map((n) =>
          n.id === nodeId ? { ...n, data: { ...n.data, label } } : n,
        ),
      );
    },
    [setNodes],
  );

  const editingNode = nodes.find((n) => n.id === editingNodeId) ?? null;
  const upstreamClassifier = useMemo(() => {
    if (!editingNode || editingNode.data.nodeType !== "ai_confidence_filter") {
      return null;
    }
    return findUpstreamClassifierTask(editingNode.id, nodes, edges, aiTasks);
  }, [editingNode, nodes, edges, aiTasks]);

  return (
    <div className="flex h-[calc(100vh-12rem)] min-h-[480px] border-t border-zinc-200 dark:border-zinc-800">
      <aside className="w-56 shrink-0 border-r border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950 overflow-y-auto">
        <div className="px-4 py-3 border-b border-zinc-200 dark:border-zinc-800">
          <p className="text-xs uppercase tracking-wide text-zinc-500">
            Node palette
          </p>
          <p className="mt-1 text-[11px] text-zinc-500">
            Drag a node onto the canvas. Double-click a node to configure it.
          </p>
        </div>
        <div className="p-3 space-y-4">
          {GROUP_ORDER.map((group) => (
            <div key={group}>
              <p className="text-[11px] uppercase tracking-wide text-zinc-500 px-1 mb-1">
                {GROUP_LABELS[group]}
              </p>
              <div className="space-y-1">
                {palette.filter((p) => p.group === group).map((item) => (
                  <PaletteCard key={item.type} item={item} />
                ))}
              </div>
            </div>
          ))}
        </div>
      </aside>

      <div
        className="flex-1 relative"
        onDragOver={onDragOver}
        onDrop={onDrop}
      >
        <div className="absolute top-3 right-3 z-10 flex items-center gap-2">
          {message ? (
            <span
              className={`text-xs px-2 py-1 rounded ${
                message.tone === "ok"
                  ? "bg-green-100 text-green-800 dark:bg-green-950/40 dark:text-green-300"
                  : "bg-red-100 text-red-800 dark:bg-red-950/40 dark:text-red-300"
              }`}
            >
              {message.text}
            </span>
          ) : null}
          <button
            type="button"
            onClick={onSave}
            disabled={saving || running}
            className="text-sm px-3 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-900 dark:text-zinc-50 hover:bg-zinc-50 dark:hover:bg-zinc-800 disabled:opacity-50"
          >
            {saving ? "Saving…" : "Save"}
          </button>
          <input
            value={actingAs}
            onChange={(e) => setActingAs(e.target.value)}
            placeholder="Your name"
            aria-label="Your name, recorded as who started the run"
            title="Recorded as who started the run. A different person must review it."
            className="w-32 text-sm px-2 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-900 dark:text-zinc-50"
          />
          <label
            className="flex items-center gap-1 text-xs text-zinc-600 dark:text-zinc-400"
            title="A test run may use trained adapters nobody has validated. Its record says it is not a decision."
          >
            <input
              type="checkbox"
              checked={testRun}
              onChange={(e) => setTestRun(e.target.checked)}
            />
            Test run
          </label>
          <button
            type="button"
            onClick={onRun}
            disabled={saving || running}
            className="text-sm px-3 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90 disabled:opacity-50"
          >
            {running ? "Running…" : "Run"}
          </button>
        </div>
        <ReactFlow
          nodes={nodes}
          edges={edges}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          onNodeDoubleClick={onNodeDoubleClick}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          fitView
          deleteKeyCode={["Backspace", "Delete"]}
          defaultEdgeOptions={{ markerEnd: { type: MarkerType.ArrowClosed } }}
        >
          <Background gap={16} />
          <Controls />
          <MiniMap pannable zoomable />
        </ReactFlow>
      </div>

      {editingNode ? (
        <NodeConfigDrawer
          node={editingNode}
          adapters={adapters}
          aiTasks={aiTasks}
          primitives={primitives}
          upstreamClassifier={upstreamClassifier}
          onClose={() => setEditingNodeId(null)}
          onAdapterChange={setNodeAdapter}
          onConfigChange={setNodeConfigValue}
          onConfigField={setNodeConfigField}
          onLabelChange={setNodeLabel}
          ontologies={ontologies}
          onFailureBindingChange={setNodeFailureBinding}
          outgoing={edges
            .filter((e) => e.source === editingNode.id)
            .map((e) => ({
              id: e.target,
              label:
                nodes.find((n) => n.id === e.target)?.data.label ?? e.target,
            }))}
          aiSlots={nodes
            .filter((n) => AI_KINDS.has(n.data.nodeType))
            .map((n) => {
              const explicit = n.data.config.output_slot;
              return typeof explicit === "string" && explicit.trim()
                ? slugifySlot(explicit)
                : slugifySlot(n.data.label) || n.id;
            })}
        />
      ) : null}
    </div>
  );
}

function PaletteCard({ item }: { item: PaletteItem }) {
  const tone = GROUP_TONE[item.group];
  const onDragStart = (e: React.DragEvent) => {
    e.dataTransfer.setData(DRAG_MIME, JSON.stringify(item));
    e.dataTransfer.effectAllowed = "move";
  };
  return (
    <div
      draggable
      onDragStart={onDragStart}
      className={`cursor-grab active:cursor-grabbing rounded border ${tone.border} ${tone.bg} px-2.5 py-1.5 text-sm text-zinc-900 dark:text-zinc-50`}
    >
      {item.label}
    </div>
  );
}

function NodeConfigDrawer({
  node,
  adapters,
  aiTasks,
  primitives,
  upstreamClassifier,
  onClose,
  onAdapterChange,
  onConfigChange,
  onConfigField,
  onLabelChange,
  ontologies,
  onFailureBindingChange,
  outgoing,
  aiSlots,
}: {
  outgoing: { id: string; label: string }[];
  aiSlots: string[];
  node: FlowNode;
  adapters: Adapter[];
  aiTasks: Task[];
  primitives: RulePrimitive[];
  upstreamClassifier: Task | null;
  onClose: () => void;
  onAdapterChange: (nodeId: string, adapterId: string | null) => void;
  onConfigChange: (nodeId: string, key: string, value: string | null) => void;
  onConfigField: (nodeId: string, key: string, value: unknown) => void;
  onLabelChange: (nodeId: string, label: string) => void;
  ontologies: FailureOntology[];
  onFailureBindingChange: (
    nodeId: string,
    ontologyId: string | null,
    scope: string[],
  ) => void;
}) {
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [onClose]);

  const isAi = node.data.group === "ai";
  const isDocumentHandler = node.data.nodeType === "document_handler";
  const isRulesThreshold = node.data.nodeType === "rules_threshold";
  const isAiConfidenceFilter = node.data.nodeType === "ai_confidence_filter";
  const isValidator = node.data.nodeType === "validator";
  const isTransformer = node.data.nodeType === "transformer";
  const isRouter = node.data.nodeType === "router";
  const isDecisionOutput = node.data.nodeType === "decision_output";
  const isReport = node.data.nodeType === "report_generator";
  const isHumanReview = node.data.nodeType === "human_review";
  const hasTypeSpecificConfig =
    isRouter ||
    isHumanReview ||
    isDecisionOutput ||
    isReport ||
    isAi ||
    isDocumentHandler ||
    isRulesThreshold ||
    isAiConfidenceFilter ||
    isValidator ||
    isTransformer;

  return (
    <div className="fixed inset-0 z-50 flex">
      <div
        className="flex-1 bg-black/40"
        onClick={onClose}
        aria-label="Close"
      />
      <aside className="w-[36rem] max-w-full bg-white dark:bg-zinc-950 shadow-2xl border-l border-zinc-200 dark:border-zinc-800 flex flex-col">
        <header className="px-5 py-4 border-b border-zinc-200 dark:border-zinc-800 flex items-start justify-between">
          <div>
            <p className="text-[11px] uppercase tracking-wide text-zinc-500">
              Configure node
            </p>
            <p className="mt-1 text-base font-medium text-zinc-900 dark:text-zinc-50">
              {node.data.label}
            </p>
            <p className="mt-0.5 text-[11px] font-mono text-zinc-500">
              {node.data.nodeType} · {node.data.group}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50 px-2 py-1 rounded"
            aria-label="Close drawer"
          >
            ✕
          </button>
        </header>

        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-6">
          <NodeGuide type={node.data.nodeType} />
          <NodeLabelConfig node={node} onLabelChange={onLabelChange} />
          {isRouter ? (
            <RouterConfig
              node={node}
              outgoing={outgoing}
              onConfigChange={onConfigChange}
            />
          ) : null}
          {isHumanReview ? (
            <ReviewGateConfig node={node} onConfigField={onConfigField} />
          ) : null}
          {isDecisionOutput ? (
            <DecisionOutputConfig
              node={node}
              aiSlots={aiSlots}
              onConfigChange={onConfigChange}
            />
          ) : null}
          {isReport ? (
            <ReportGeneratorConfig node={node} onConfigChange={onConfigChange} />
          ) : null}
          {isAi ? (
            <AiTaskBindingConfig
              node={node}
              aiTasks={aiTasks}
              onConfigField={onConfigField}
              onConfigChange={onConfigChange}
            />
          ) : null}
          {isDocumentHandler ? (
            <DocumentHandlerConfig node={node} onConfigChange={onConfigChange} />
          ) : null}
          {isValidator ? (
            <ValidatorConfig
              node={node}
              primitives={primitives}
              onConfigField={onConfigField}
            />
          ) : null}
          {isRulesThreshold ? (
            <RulesThresholdConfig node={node} onConfigChange={onConfigChange} />
          ) : null}
          {isAiConfidenceFilter ? (
            <AiConfidenceFilterConfig
              node={node}
              upstreamClassifier={upstreamClassifier}
              onConfigChange={onConfigChange}
              onConfigField={onConfigField}
            />
          ) : null}
          {isTransformer ? (
            <TransformerConfig
              node={node}
              onConfigChange={onConfigChange}
            />
          ) : null}
          {isAi ? (
            <AdapterBindingConfig
              node={node}
              adapters={adapters}
              aiTasks={aiTasks}
              onAdapterChange={onAdapterChange}
            />
          ) : null}
          <FailureOntologyBindingConfig
            node={node}
            ontologies={ontologies}
            onChange={onFailureBindingChange}
          />
          {!hasTypeSpecificConfig ? (
            <p className="text-sm text-zinc-500 leading-relaxed">
              This node runs deterministic logic and has no configurable
              parameters yet.
            </p>
          ) : null}
        </div>

        <footer className="px-5 py-3 border-t border-zinc-200 dark:border-zinc-800 flex justify-end">
          <button
            type="button"
            onClick={onClose}
            className="text-sm px-3 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90"
          >
            Done
          </button>
        </footer>
      </aside>
    </div>
  );
}

function ReviewGateConfig({
  node,
  onConfigField,
}: {
  node: FlowNode;
  onConfigField: (nodeId: string, key: string, value: unknown) => void;
}) {
  const [open, setOpen] = useState(false);
  const stored = node.data.config.review_form;
  const form =
    stored && typeof stored === "object" && Array.isArray((stored as ReviewForm).sections)
      ? (stored as ReviewForm)
      : null;
  const blocks = form ? form.sections.flatMap((s) => s.components) : [];
  const questions = blocks.filter((b) => BLOCKS[b.type]?.kind === "ask").length;
  return (
    <section className="space-y-2">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-zinc-500">Review gate</h3>
      {form ? (
        <div className="rounded-lg border border-amber-200 dark:border-amber-900/50 bg-amber-50/70 dark:bg-amber-950/20 p-3">
          <p className="text-sm font-medium text-zinc-900 dark:text-zinc-50">{form.title}</p>
          <p className="text-xs text-zinc-600 dark:text-zinc-400">
            v{form.version} · {form.sections.length} section{form.sections.length === 1 ? "" : "s"} ·{" "}
            {questions} question{questions === 1 ? "" : "s"} ·{" "}
            {form.layout === "document" ? "form beside the document" : "form only"}
            {form.approveWhen.length ? ` · ${form.approveWhen.length} approval rule${form.approveWhen.length === 1 ? "" : "s"}` : ""}
          </p>
        </div>
      ) : (
        <p className="text-sm text-zinc-600 dark:text-zinc-400 leading-relaxed">
          Without a gate the reviewer sees the plain sign-off: a name, a note
          and Approve or Reject. Design a gate to show them the evidence and
          ask the questions that must be answered first.
        </p>
      )}
      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="inline-flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-md bg-amber-600 hover:bg-amber-700 text-white"
        >
          {form ? <Pencil size={14} aria-hidden /> : null}
          {form ? "Edit the review gate" : "Design a review gate"}
        </button>
        {form ? (
          <button
            type="button"
            onClick={() => onConfigField(node.id, "review_form", undefined)}
            className="inline-flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300"
          >
            <Trash2 size={14} aria-hidden />
            Remove gate
          </button>
        ) : null}
      </div>
      <p className="text-[11px] text-zinc-500">Save the workflow afterwards to keep the gate.</p>
      {open ? (
        <GateBuilder
          initial={form}
          example={exampleForm}
          onClose={() => setOpen(false)}
          onSave={(next) => {
            onConfigField(node.id, "review_form", next);
            setOpen(false);
          }}
        />
      ) : null}
    </section>
  );
}

function DocumentHandlerConfig({
  node,
  onConfigChange,
}: {
  node: FlowNode;
  onConfigChange: (nodeId: string, key: string, value: string | null) => void;
}) {
  const path = (node.data.config.path as string | undefined) ?? "";
  const filename = (node.data.config.filename as string | undefined) ?? "";
  const [pathDraft, setPathDraft] = useState(path);
  const [files, setFiles] = useState<DocumentEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => setPathDraft(path), [path]);

  useEffect(() => {
    if (!path.trim()) {
      setFiles([]);
      setError(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .listDocuments(path)
      .then((res) => {
        if (!cancelled) setFiles(res.files);
      })
      .catch((err) => {
        if (cancelled) return;
        setFiles([]);
        setError(err instanceof Error ? err.message : "Failed to list files.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [path]);

  const commitPath = () => {
    const trimmed = pathDraft.trim();
    if (trimmed !== path) onConfigChange(node.id, "path", trimmed || null);
  };

  const pickFile = (next: string | null) => {
    onConfigChange(node.id, "filename", next);
  };

  // If the saved filename is no longer in the folder, surface it so the
  // user knows the binding is stale.
  const savedFilenameMissing =
    filename !== "" && files.length > 0 && !files.some((f) => f.name === filename);

  const totalBytes = files.reduce((sum, f) => sum + f.size, 0);
  const selectedSize = filename
    ? files.find((f) => f.name === filename)?.size
    : undefined;

  return (
    <section className="space-y-3">
      <h3 className="text-xs uppercase tracking-wide text-zinc-500">
        Document source
      </h3>
      <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
        Absolute directory path
        <input
          value={pathDraft}
          onChange={(e) => setPathDraft(e.target.value)}
          onBlur={commitPath}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              commitPath();
              (e.target as HTMLInputElement).blur();
            }
          }}
          placeholder="C:\\path\\to\\documents"
          className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm font-mono text-zinc-900 dark:text-zinc-50"
        />
        <span className="block mt-1 text-[11px] text-zinc-500 normal-case tracking-normal">
          Filesystem path on the backend host. Supported file types:{" "}
          <code>.txt</code>, <code>.md</code>, <code>.pdf</code>,{" "}
          <code>.docx</code>.
        </span>
      </label>

      {loading ? (
        <p className="text-[11px] text-zinc-500">Listing files…</p>
      ) : error ? (
        <p className="text-[11px] text-red-700 dark:text-red-300">{error}</p>
      ) : !path ? null : files.length === 0 ? (
        <p className="text-[11px] text-zinc-500">
          No supported files in that directory.
        </p>
      ) : (
        <div className="rounded-md border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900">
          <header className="px-3 py-2 border-b border-zinc-200 dark:border-zinc-800 flex items-baseline justify-between gap-3">
            <p className="text-[11px] uppercase tracking-wide text-zinc-500">
              Load on run
            </p>
            <p className="text-[11px] text-zinc-500">
              {filename ? (
                <>
                  1 of {files.length} file{files.length === 1 ? "" : "s"}
                  {selectedSize !== undefined
                    ? ` · ${(selectedSize / 1024).toFixed(1)} KB`
                    : null}
                </>
              ) : (
                <>
                  All {files.length} file{files.length === 1 ? "" : "s"} ·{" "}
                  {(totalBytes / 1024).toFixed(1)} KB
                </>
              )}
            </p>
          </header>
          <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
            <li>
              <button
                type="button"
                onClick={() => pickFile(null)}
                className="w-full px-3 py-1.5 flex items-center gap-2 text-left hover:bg-zinc-100 dark:hover:bg-zinc-800"
              >
                <FileRadio active={!filename} />
                <span className="text-xs text-zinc-700 dark:text-zinc-300 italic">
                  Load all files (combined)
                </span>
              </button>
            </li>
            {files.map((f) => {
              const active = f.name === filename;
              return (
                <li key={f.name}>
                  <button
                    type="button"
                    onClick={() => pickFile(f.name)}
                    className="w-full px-3 py-1.5 flex items-center gap-2 text-left hover:bg-zinc-100 dark:hover:bg-zinc-800"
                  >
                    <FileRadio active={active} />
                    <span className="flex-1 text-[11px] font-mono text-zinc-700 dark:text-zinc-300 truncate">
                      {f.name}
                    </span>
                    <span className="text-[11px] text-zinc-500 tabular-nums shrink-0">
                      {(f.size / 1024).toFixed(1)} KB
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
          {savedFilenameMissing ? (
            <p className="px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300 border-t border-zinc-200 dark:border-zinc-800">
              Selected file <code>{filename}</code> is no longer in this
              folder. Pick another (or &quot;Load all files&quot;) before
              running.
            </p>
          ) : null}
        </div>
      )}
    </section>
  );
}

function FileRadio({ active }: { active: boolean }) {
  return (
    <span
      className={`inline-block w-3 h-3 rounded-full border ${
        active
          ? "border-brand-600 bg-brand-600 dark:border-brand-300 dark:bg-brand-300"
          : "border-zinc-400 dark:border-zinc-600"
      }`}
      aria-hidden
    />
  );
}

function ValidatorConfig({
  node,
  primitives,
  onConfigField,
}: {
  node: FlowNode;
  primitives: RulePrimitive[];
  onConfigField: (nodeId: string, key: string, value: unknown) => void;
}) {
  const rules = useMemo<RuleInstance[]>(() => {
    const stored = node.data.config.rules;
    return Array.isArray(stored) ? (stored as RuleInstance[]) : [];
  }, [node.data.config.rules]);

  const primitivesByType = useMemo(
    () => new Map(primitives.map((p) => [p.type, p])),
    [primitives],
  );

  const commit = (next: RuleInstance[]) => {
    onConfigField(node.id, "rules", next);
  };

  const addRule = () => {
    const id = `rule_${Date.now().toString(36)}_${Math.random()
      .toString(36)
      .slice(2, 5)}`;
    const defaultType = primitives[0]?.type ?? "text_contains";
    commit([
      ...rules,
      { id, type: defaultType, target: "", value: "", name: "" },
    ]);
  };

  const updateRule = (i: number, patch: Partial<RuleInstance>) => {
    commit(rules.map((r, idx) => (idx === i ? { ...r, ...patch } : r)));
  };

  const removeRule = (i: number) => commit(rules.filter((_, idx) => idx !== i));

  const moveRule = (i: number, delta: number) => {
    const target = i + delta;
    if (target < 0 || target >= rules.length) return;
    const next = [...rules];
    const [item] = next.splice(i, 1);
    next.splice(target, 0, item);
    commit(next);
  };

  return (
    <section className="space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="text-xs uppercase tracking-wide text-zinc-500">
          Rules ({rules.length})
        </h3>
        <button
          type="button"
          onClick={addRule}
          disabled={primitives.length === 0}
          className="text-xs px-2 py-1 rounded-md border border-zinc-300 dark:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-50"
        >
          + Add rule
        </button>
      </div>

      {rules.length === 0 ? (
        <p className="text-[11px] text-zinc-500 italic">
          No rules yet. Add one to start validating run state.
        </p>
      ) : (
        <div className="space-y-2">
          {rules.map((rule, i) => (
            <RuleCard
              key={rule.id ?? i}
              rule={rule}
              index={i}
              total={rules.length}
              primitive={primitivesByType.get(rule.type) ?? null}
              primitives={primitives}
              onChange={(patch) => updateRule(i, patch)}
              onDelete={() => removeRule(i)}
              onMove={(delta) => moveRule(i, delta)}
            />
          ))}
        </div>
      )}

      <p className="text-[11px] text-zinc-500 leading-relaxed">
        Rules are generic primitives. <code>target</code> is the run-state
        field to check (e.g. <code>clauses</code>, <code>document_text</code>,
        <code>clauses_list</code>). The Validator&apos;s pass-rate becomes the
        run&apos;s confidence.
      </p>
    </section>
  );
}

function RuleCard({
  rule,
  index,
  total,
  primitive,
  primitives,
  onChange,
  onDelete,
  onMove,
}: {
  rule: RuleInstance;
  index: number;
  total: number;
  primitive: RulePrimitive | null;
  primitives: RulePrimitive[];
  onChange: (patch: Partial<RuleInstance>) => void;
  onDelete: () => void;
  onMove: (delta: number) => void;
}) {
  const params = new Set<RulePrimitiveParam>(primitive?.params ?? []);

  return (
    <div className="rounded-md border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900 p-3 space-y-2">
      <div className="flex items-center justify-between gap-2">
        <input
          value={rule.name ?? ""}
          onChange={(e) => onChange({ name: e.target.value })}
          placeholder={primitive?.name ?? "Rule name"}
          className="flex-1 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-sm font-medium"
        />
        <div className="flex items-center gap-1 text-zinc-500">
          <button
            type="button"
            onClick={() => onMove(-1)}
            disabled={index === 0}
            className="px-1 py-0.5 hover:text-zinc-900 dark:hover:text-zinc-50 disabled:opacity-30"
            aria-label="Move up"
          >
            ↑
          </button>
          <button
            type="button"
            onClick={() => onMove(1)}
            disabled={index === total - 1}
            className="px-1 py-0.5 hover:text-zinc-900 dark:hover:text-zinc-50 disabled:opacity-30"
            aria-label="Move down"
          >
            ↓
          </button>
          <button
            type="button"
            onClick={onDelete}
            className="px-1 py-0.5 hover:text-red-700 dark:hover:text-red-400"
            aria-label="Delete"
          >
            ✕
          </button>
        </div>
      </div>

      <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
        Primitive
        <select
          value={rule.type}
          onChange={(e) => onChange({ type: e.target.value })}
          className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
        >
          {primitives.map((p) => (
            <option key={p.type} value={p.type}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      {primitive ? (
        <p className="text-[11px] text-zinc-500 leading-relaxed">
          {primitive.description}
        </p>
      ) : (
        <p className="text-[11px] text-red-700 dark:text-red-300">
          Unknown primitive: <code>{rule.type}</code>
        </p>
      )}

      {params.has("target") ? (
        <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
          Target field
          <input
            value={rule.target ?? ""}
            onChange={(e) => onChange({ target: e.target.value })}
            placeholder="state key, e.g. clauses"
            className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs font-mono"
          />
        </label>
      ) : null}

      {params.has("value") ? (
        <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
          Value
          <input
            value={rule.value ?? ""}
            onChange={(e) => onChange({ value: e.target.value })}
            className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
          />
        </label>
      ) : null}

      {params.has("values") ? (
        <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
          Values (comma-separated)
          <input
            value={rule.values ?? ""}
            onChange={(e) => onChange({ values: e.target.value })}
            className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
          />
        </label>
      ) : null}

      {params.has("pattern") ? (
        <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
          Pattern (regex)
          <input
            value={rule.pattern ?? ""}
            onChange={(e) => onChange({ pattern: e.target.value })}
            placeholder="\\bword\\b"
            className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs font-mono"
          />
        </label>
      ) : null}

      {params.has("bound") ? (
        <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
          Bound
          <input
            type="number"
            value={rule.bound ?? ""}
            onChange={(e) => onChange({ bound: e.target.value })}
            className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs tabular-nums"
          />
        </label>
      ) : null}

      {params.has("case_sensitive") ? (
        <label className="flex items-center gap-2 text-[11px] uppercase tracking-wide text-zinc-500">
          <input
            type="checkbox"
            checked={Boolean(rule.case_sensitive)}
            onChange={(e) => onChange({ case_sensitive: e.target.checked })}
          />
          Case-sensitive
        </label>
      ) : null}

      <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
        Failure reason (optional)
        <input
          value={rule.reason_on_fail ?? ""}
          onChange={(e) => onChange({ reason_on_fail: e.target.value })}
          placeholder="Shown in trace when the rule fails"
          className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
        />
      </label>
    </div>
  );
}

function _thresholdValue(stored: unknown, fallback: number): number {
  if (typeof stored === "number") return stored;
  if (typeof stored === "string") {
    const n = Number(stored);
    return Number.isFinite(n) ? n : fallback;
  }
  return fallback;
}

function ThresholdSlider({
  value,
  onChange,
}: {
  value: number;
  onChange: (next: number) => void;
}) {
  return (
    <div className="flex items-center gap-3">
      <input
        type="range"
        min={0}
        max={1}
        step={0.05}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="flex-1 accent-zinc-900 dark:accent-zinc-50"
      />
      <input
        type="number"
        min={0}
        max={1}
        step={0.05}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="w-20 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-sm tabular-nums"
      />
    </div>
  );
}

function RulesThresholdConfig({
  node,
  onConfigChange,
}: {
  node: FlowNode;
  onConfigChange: (nodeId: string, key: string, value: string | null) => void;
}) {
  const threshold = _thresholdValue(node.data.config.threshold, 0.8);
  const commit = (v: number) => {
    const clamped = Math.max(0, Math.min(1, v));
    onConfigChange(node.id, "threshold", String(clamped));
  };

  return (
    <section className="space-y-3">
      <h3 className="text-xs uppercase tracking-wide text-zinc-500">
        Validation threshold
      </h3>
      <ThresholdSlider value={threshold} onChange={commit} />
      <p className="text-[11px] text-zinc-500 leading-relaxed">
        Compares the upstream Validator&apos;s rule pass-rate (
        <code>validation_score</code>) against this threshold. Below the bar
        the run is flagged <code>needs_review</code>. Source: deterministic
        rules — no AI.
      </p>
    </section>
  );
}

function AiConfidenceFilterConfig({
  node,
  upstreamClassifier,
  onConfigChange,
  onConfigField,
}: {
  node: FlowNode;
  upstreamClassifier: Task | null;
  onConfigChange: (nodeId: string, key: string, value: string | null) => void;
  onConfigField: (nodeId: string, key: string, value: unknown) => void;
}) {
  const threshold = _thresholdValue(node.data.config.threshold, 0.7);
  const rawCandidates = node.data.config.candidates;
  const currentCandidates = Array.isArray(rawCandidates)
    ? (rawCandidates as string[])
    : [];
  const candidatesText =
    currentCandidates.length > 0
      ? currentCandidates.join(", ")
      : "eligible, not_eligible";

  const commitThreshold = (v: number) => {
    const clamped = Math.max(0, Math.min(1, v));
    onConfigChange(node.id, "threshold", String(clamped));
  };
  const commitCandidates = (raw: string) => {
    const list = raw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    onConfigField(node.id, "candidates", list);
  };
  const applyUpstreamLabels = () => {
    if (!upstreamClassifier) return;
    onConfigField(
      node.id,
      "candidates",
      [...upstreamClassifier.labels],
    );
  };

  const labelsMatchUpstream =
    upstreamClassifier !== null &&
    currentCandidates.length > 0 &&
    currentCandidates.length === upstreamClassifier.labels.length &&
    currentCandidates.every((c, i) => c === upstreamClassifier.labels[i]);

  return (
    <section className="space-y-3">
      <h3 className="text-xs uppercase tracking-wide text-zinc-500">
        AI confidence threshold
      </h3>
      <ThresholdSlider value={threshold} onChange={commitThreshold} />

      {upstreamClassifier ? (
        <div className="rounded-md border border-indigo-200 dark:border-indigo-900 bg-indigo-50 dark:bg-indigo-950/30 p-3 space-y-2">
          <p className="text-[11px] text-indigo-900 dark:text-indigo-200">
            Upstream classifier:{" "}
            <span className="font-mono">{upstreamClassifier.id}</span> with{" "}
            {upstreamClassifier.labels.length} label
            {upstreamClassifier.labels.length === 1 ? "" : "s"} (
            {upstreamClassifier.labels.join(", ") || "—"}).
          </p>
          {!labelsMatchUpstream && upstreamClassifier.labels.length > 0 ? (
            <button
              type="button"
              onClick={applyUpstreamLabels}
              className="text-xs px-2 py-1 rounded-md bg-indigo-600 text-white hover:bg-indigo-700"
            >
              Use upstream labels
            </button>
          ) : (
            <p className="text-[11px] text-indigo-700 dark:text-indigo-300">
              Candidates match the classifier&apos;s labels.
            </p>
          )}
        </div>
      ) : (
        <p className="text-[11px] text-zinc-500 leading-relaxed">
          No classifier task found upstream. AI confidence still works — fill in
          the candidate verdicts manually below.
        </p>
      )}

      <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
        Candidate verdicts (comma-separated)
        <input
          key={candidatesText}
          defaultValue={candidatesText}
          onBlur={(e) => commitCandidates(e.target.value)}
          placeholder="eligible, not_eligible"
          className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-xs font-mono"
        />
      </label>
      <p className="text-[11px] text-zinc-500 leading-relaxed">
        Probes Ollama with a one-token constrained prompt and captures{" "}
        <code>top_logprobs</code> for the listed verdicts. Confidence is the
        softmax over those candidates&apos; logprobs — an actual model
        probability, not a self-report. Below the threshold the run is flagged{" "}
        <code>needs_review</code>.
      </p>
    </section>
  );
}

function NodeLabelConfig({
  node,
  onLabelChange,
}: {
  node: FlowNode;
  onLabelChange: (nodeId: string, label: string) => void;
}) {
  const [draft, setDraft] = useState(node.data.label);
  useEffect(() => setDraft(node.data.label), [node.data.label]);

  const commit = () => {
    const trimmed = draft.trim();
    if (trimmed && trimmed !== node.data.label) {
      onLabelChange(node.id, trimmed);
    } else if (!trimmed) {
      setDraft(node.data.label); // reject empty rename
    }
  };

  return (
    <section className="space-y-1">
      <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
        Display name
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              commit();
              (e.target as HTMLInputElement).blur();
            }
          }}
          className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm font-medium"
        />
        <span className="block mt-1 text-[11px] text-zinc-500 normal-case tracking-normal">
          Cosmetic name shown on the canvas and in the audit trail. Renaming
          doesn&apos;t change behaviour.
        </span>
      </label>
    </section>
  );
}

function pinnedTaskVersion(raw: unknown): number | null {
  if (typeof raw === "number" && Number.isInteger(raw)) return raw;
  if (typeof raw === "string" && /^\d+$/.test(raw.trim())) return Number(raw.trim());
  return null;
}

function TaskVersionPin({
  task,
  pinned,
  onPin,
}: {
  task: Task;
  pinned: number | null;
  onPin: (version: number | null) => void;
}) {
  const latest = task.publishedVersion;
  const box = "rounded-md border px-2.5 py-2 text-[11px] leading-relaxed";
  if (latest === null) {
    return (
      <p className={`${box} border-amber-300 dark:border-amber-900 bg-amber-50 dark:bg-amber-950/30 text-amber-900 dark:text-amber-200`}>
        This task has never been published, so the step can run in test runs
        only.
      </p>
    );
  }
  if (pinned === null) {
    return (
      <div className={`${box} border-zinc-200 dark:border-zinc-800 text-zinc-600 dark:text-zinc-400 flex flex-wrap items-center gap-2`}>
        <span>Follows the latest published version (v{latest}).</span>
        <button
          type="button"
          onClick={() => onPin(latest)}
          className="text-brand-600 dark:text-brand-300 font-medium"
        >
          Pin to v{latest}
        </button>
      </div>
    );
  }
  if (pinned < latest) {
    return (
      <div className={`${box} border-amber-300 dark:border-amber-900 bg-amber-50 dark:bg-amber-950/30 text-amber-900 dark:text-amber-200 flex flex-wrap items-center gap-2`}>
        <span>
          Uses task v{pinned}. v{latest} is published. A bound adapter must be
          trained for the version the step uses.
        </span>
        <button
          type="button"
          onClick={() => onPin(latest)}
          className="inline-flex items-center gap-1 font-medium text-brand-700 dark:text-brand-300"
        >
          <RefreshCw size={12} aria-hidden />
          Update to v{latest}
        </button>
      </div>
    );
  }
  return (
    <p className={`${box} border-zinc-200 dark:border-zinc-800 text-zinc-600 dark:text-zinc-400`}>
      Pinned to task v{pinned}
      {pinned === latest ? ", the latest" : ""}.
    </p>
  );
}

function AiTaskBindingConfig({
  node,
  aiTasks,
  onConfigField,
  onConfigChange,
}: {
  node: FlowNode;
  aiTasks: Task[];
  onConfigField: (nodeId: string, key: string, value: unknown) => void;
  onConfigChange: (nodeId: string, key: string, value: string | null) => void;
}) {
  const kind = node.data.nodeType; // "classifier" | "generator"
  const taskId =
    typeof node.data.config.task_id === "string"
      ? (node.data.config.task_id as string)
      : "";
  // Archived tasks leave the palette, except the one this node already uses.
  const offered = aiTasks.filter((t) => !t.archivedAt || t.id === taskId);
  const compatibleTasks = offered.filter((t) => t.kind === kind);
  const otherTasks = offered.filter((t) => t.kind !== kind);
  const boundTask = aiTasks.find((t) => t.id === taskId) ?? null;

  const explicitSlot =
    typeof node.data.config.output_slot === "string"
      ? (node.data.config.output_slot as string)
      : "";
  const [slotDraft, setSlotDraft] = useState(explicitSlot);
  useEffect(() => setSlotDraft(explicitSlot), [explicitSlot]);
  const effectiveSlot =
    explicitSlot.trim() || slugifySlot(node.data.label) || node.id;

  const commitSlot = () => {
    const trimmed = slotDraft.trim();
    if (trimmed === explicitSlot) return;
    onConfigChange(node.id, "output_slot", trimmed || null);
  };

  return (
    <section className="space-y-3">
      <h3 className="text-xs uppercase tracking-wide text-zinc-500">
        Task binding ({kind})
      </h3>
      <select
        value={taskId}
        onChange={(e) => {
          const next = aiTasks.find((t) => t.id === e.target.value) ?? null;
          onConfigField(node.id, "task_id", next ? next.id : null);
          // Pin the version the analyst picked; a later publish does not
          // change this step until someone updates it here.
          onConfigField(node.id, "task_version", next?.publishedVersion ?? null);
        }}
        className="block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm"
      >
        <option value="">(no task — pick one)</option>
        {compatibleTasks.length > 0 ? (
          <optgroup label={`Matching ${kind} tasks`}>
            {compatibleTasks.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </optgroup>
        ) : null}
        {otherTasks.length > 0 ? (
          <optgroup label="Other tasks (kind mismatch)">
            {otherTasks.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name} · {t.kind}
              </option>
            ))}
          </optgroup>
        ) : null}
      </select>
      {boundTask ? (
        <>
          <p className="text-[11px] text-zinc-500 leading-relaxed">
            {boundTask.description}
          </p>
          <TaskVersionPin
            task={boundTask}
            pinned={pinnedTaskVersion(node.data.config.task_version)}
            onPin={(v) => onConfigField(node.id, "task_version", v)}
          />
        </>
      ) : (
        <p className="text-[11px] text-amber-700 dark:text-amber-300">
          Pick a Task — the node can&apos;t run without one.
        </p>
      )}

      <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
        Output slot (optional)
        <input
          value={slotDraft}
          onChange={(e) => setSlotDraft(e.target.value)}
          onBlur={commitSlot}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              commitSlot();
              (e.target as HTMLInputElement).blur();
            }
          }}
          placeholder={slugifySlot(node.data.label) || node.id}
          className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm font-mono"
        />
        <span className="block mt-1 text-[11px] text-zinc-500 normal-case tracking-normal">
          Run-state key this node writes to (read by downstream prompts as{" "}
          <code>{`{${effectiveSlot}}`}</code> and by the Transformer node).
          Defaults to the slugified display name; pin it explicitly if you
          plan to rename the node later.
        </span>
      </label>
    </section>
  );
}

function TransformerConfig({
  node,
  onConfigChange,
}: {
  node: FlowNode;
  onConfigChange: (nodeId: string, key: string, value: string | null) => void;
}) {
  const format = (node.data.config.format as string | undefined) ?? "json";
  const sourceField =
    (node.data.config.source_field as string | undefined) ?? "";
  const outputPath = (node.data.config.output_path as string | undefined) ?? "";

  const [sourceDraft, setSourceDraft] = useState(sourceField);
  const [pathDraft, setPathDraft] = useState(outputPath);

  useEffect(() => setSourceDraft(sourceField), [sourceField]);
  useEffect(() => setPathDraft(outputPath), [outputPath]);

  const commitSource = () => {
    const trimmed = sourceDraft.trim();
    if (trimmed !== sourceField) {
      onConfigChange(node.id, "source_field", trimmed || null);
    }
  };
  const commitPath = () => {
    const trimmed = pathDraft.trim();
    if (trimmed !== outputPath) {
      onConfigChange(node.id, "output_path", trimmed || null);
    }
  };

  return (
    <section className="space-y-3">
      <h3 className="text-xs uppercase tracking-wide text-zinc-500">
        Transformer
      </h3>

      <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
        Output format
        <select
          value={format}
          onChange={(e) => onConfigChange(node.id, "format", e.target.value)}
          className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm"
        >
          <option value="json">JSON</option>
          <option value="csv">CSV (table)</option>
          <option value="markdown">Markdown</option>
        </select>
      </label>

      <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
        Source state field
        <input
          value={sourceDraft}
          onChange={(e) => setSourceDraft(e.target.value)}
          onBlur={commitSource}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              commitSource();
              (e.target as HTMLInputElement).blur();
            }
          }}
          placeholder="e.g. clauses_list, mrel_decision, validation_result"
          className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm font-mono"
        />
        <span className="block mt-1 text-[11px] text-zinc-500 normal-case tracking-normal">
          Name of the run-state slot to render. Common slots:{" "}
          <code>clauses</code>, <code>clauses_list</code>,{" "}
          <code>mrel_decision</code>, <code>instrument_classification</code>,{" "}
          <code>validation_result</code>, <code>document_text</code>.
        </span>
      </label>

      <label className="block text-[11px] uppercase tracking-wide text-zinc-500">
        Save copy to directory (optional)
        <input
          value={pathDraft}
          onChange={(e) => setPathDraft(e.target.value)}
          onBlur={commitPath}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              commitPath();
              (e.target as HTMLInputElement).blur();
            }
          }}
          placeholder="C:\\path\\to\\artifacts (leave blank to skip)"
          className="mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm font-mono"
        />
        <span className="block mt-1 text-[11px] text-zinc-500 normal-case tracking-normal">
          Filesystem path on the backend host. Filename is{" "}
          <code>{`{run_id}_{node_id}.{ext}`}</code>. Always available for
          download from the run page regardless of this setting.
        </span>
      </label>
    </section>
  );
}

function AdapterBindingConfig({
  node,
  adapters,
  aiTasks,
  onAdapterChange,
}: {
  node: FlowNode;
  adapters: Adapter[];
  aiTasks: Task[];
  onAdapterChange: (nodeId: string, adapterId: string | null) => void;
}) {
  const taskId =
    typeof node.data.config.task_id === "string"
      ? (node.data.config.task_id as string)
      : "";
  const boundTask = aiTasks.find((t) => t.id === taskId) ?? null;
  const compatible = taskId
    ? adapters.filter((a) => a.taskType === taskId)
    : [];
  const incompatible = taskId
    ? adapters.filter((a) => a.taskType !== taskId)
    : adapters;

  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs uppercase tracking-wide text-zinc-500">
          Adapter binding
        </h3>
        <TaskChip task={boundTask} taskType={taskId || node.data.nodeType} />
      </div>
      {!taskId ? (
        <p className="text-[11px] text-zinc-500 italic">
          Pick a Task above first — adapters are filtered by their declared
          task type.
        </p>
      ) : null}
      <select
        value={node.data.adapterId ?? ""}
        onChange={(e) => onAdapterChange(node.id, e.target.value || null)}
        className="block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm"
        disabled={!taskId}
      >
        <option value="">(no adapter)</option>
        {compatible.length > 0 ? (
          <optgroup label={`Matching ${taskId}`}>
            {compatible.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name} v{a.version} · {a.baseModel}
              </option>
            ))}
          </optgroup>
        ) : null}
        {incompatible.length > 0 ? (
          <optgroup label="Other adapters (task-type mismatch)">
            {incompatible.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name} v{a.version} · {a.taskType}
              </option>
            ))}
          </optgroup>
        ) : null}
      </select>
      {node.data.adapterId ? (
        <button
          type="button"
          onClick={() => onAdapterChange(node.id, null)}
          className="text-[11px] text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50 underline"
        >
          Detach adapter
        </button>
      ) : null}
      <p className="text-[11px] text-zinc-500 leading-relaxed">
        The bound adapter&apos;s base model is used at run time. If it
        isn&apos;t installed in Ollama, the executor falls back to an
        available model and the trace records a warning.
      </p>
    </section>
  );
}

function FailureOntologyBindingConfig({
  node,
  ontologies,
  onChange,
}: {
  node: FlowNode;
  ontologies: FailureOntology[];
  onChange: (nodeId: string, ontologyId: string | null, scope: string[]) => void;
}) {
  const boundId = node.data.failureOntologyId;
  const ontology = ontologies.find((o) => o.id === boundId) ?? null;
  const scope = node.data.failureModeScope;
  // A project layer offers its generic categories and the project's own
  // branches (those hanging off a generic mode, or top-level).
  const everyMode = ontology ? allModes(ontology) : [];
  const genericIds = new Set((ontology?.inheritedModes ?? []).map((m) => m.id));
  const genericCategories = (ontology?.inheritedModes ?? []).filter((m) => m.parentId === null);
  const ownBranches = ontology
    ? ontology.modes.filter((m) => m.parentId === null || genericIds.has(m.parentId))
    : [];
  const offered = new Set([...genericCategories, ...ownBranches].map((m) => m.id));
  // Anything scoped that isn't offered above (a deeper mode) still shows,
  // so it can be seen and removed.
  const extra = everyMode.filter((m) => scope.includes(m.id) && !offered.has(m.id));
  const chipGroups: { title: string | null; modes: typeof everyMode }[] = ontology?.extendsId
    ? [
        { title: "Generic", modes: genericCategories },
        { title: "This project", modes: [...ownBranches, ...extra] },
      ]
    : [{ title: null, modes: [...ownBranches, ...extra] }];

  const toggle = (modeId: string) => {
    const next = scope.includes(modeId)
      ? scope.filter((m) => m !== modeId)
      : [...scope, modeId];
    onChange(node.id, boundId, next);
  };

  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs uppercase tracking-wide text-zinc-500">
          Failure ontology
        </h3>
        <a
          href="/failure-ontologies"
          target="_blank"
          rel="noreferrer"
          className="text-[11px] text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50 underline"
        >
          Edit ontologies ↗
        </a>
      </div>
      <select
        value={boundId ?? ""}
        onChange={(e) => onChange(node.id, e.target.value || null, [])}
        className="block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm"
      >
        <option value="">(none — reviewers can&apos;t tag this step)</option>
        {ontologies.map((o) => (
          <option key={o.id} value={o.id}>
            {o.name} v{o.version}
          </option>
        ))}
      </select>
      {boundId && !ontology ? (
        <p className="text-[11px] text-red-700 dark:text-red-300">
          Bound to {boundId}, which no longer exists. Pick another or clear it.
        </p>
      ) : null}
      {ontology ? (
        <div className="space-y-1">
          <p className="text-[11px] text-zinc-500">
            Which branches can this step fail in? None ticked = the whole tree.
          </p>
          {chipGroups.map((group) => (
            <div key={group.title ?? "all"} className="space-y-1">
              {group.title ? (
                <p className="text-[10px] uppercase tracking-wide text-zinc-400">{group.title}</p>
              ) : null}
              <div className="flex flex-wrap gap-1.5">
                {group.modes.map((c) => {
                  const on = scope.includes(c.id);
                  return (
                    <button
                      key={c.id}
                      type="button"
                      onClick={() => toggle(c.id)}
                      className={`text-xs px-2 py-1 rounded-full border transition-colors ${
                        on
                          ? "bg-brand-600 text-white border-brand-600 dark:bg-brand-300 dark:text-zinc-950 dark:border-brand-300"
                          : "border-zinc-300 dark:border-zinc-700 text-zinc-600 dark:text-zinc-400 hover:border-zinc-500"
                      }`}
                    >
                      {c.label}
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      ) : null}
      <p className="text-[11px] text-zinc-500 leading-relaxed">
        At Human Review, the reviewer can tag this step with these failure
        modes. Tags go into the run&apos;s audit record and are counted on
        the ontology map.
      </p>
    </section>
  );
}

const FIELD_CLASS =
  "mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm";
const LABEL_CLASS = "block text-[11px] uppercase tracking-wide text-zinc-500";
const HINT_CLASS =
  "block mt-1 text-[11px] text-zinc-500 normal-case tracking-normal";

/** Text input that saves on blur or Enter. Remounts when the stored value changes. */
function CommitInput({
  value,
  onCommit,
  placeholder,
  mono = false,
}: {
  value: string;
  onCommit: (next: string | null) => void;
  placeholder?: string;
  mono?: boolean;
}) {
  return (
    <input
      key={value}
      defaultValue={value}
      onBlur={(e) => {
        const next = e.target.value.trim();
        if (next !== value) onCommit(next || null);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          (e.target as HTMLInputElement).blur();
        }
      }}
      placeholder={placeholder}
      className={`${FIELD_CLASS}${mono ? " font-mono" : ""}`}
    />
  );
}

const ROUTER_OPERATORS: { value: string; label: string; needsValue: boolean }[] = [
  { value: "equals", label: "is equal to", needsValue: true },
  { value: "not_equals", label: "is not equal to", needsValue: true },
  { value: "contains", label: "contains", needsValue: true },
  { value: "gte", label: "is at least (number)", needsValue: true },
  { value: "lt", label: "is below (number)", needsValue: true },
  { value: "is_true", label: "is true", needsValue: false },
  { value: "is_false", label: "is false", needsValue: false },
  { value: "exists", label: "has a value", needsValue: false },
];

function RouterConfig({
  node,
  outgoing,
  onConfigChange,
}: {
  node: FlowNode;
  outgoing: { id: string; label: string }[];
  onConfigChange: (nodeId: string, key: string, value: string | null) => void;
}) {
  const cfg = node.data.config;
  const field = typeof cfg.field === "string" ? cfg.field : "";
  const operator = typeof cfg.operator === "string" ? cfg.operator : "gte";
  const value = cfg.value == null ? "" : String(cfg.value);
  const yes = typeof cfg.true_target === "string" ? cfg.true_target : "";
  const no = typeof cfg.false_target === "string" ? cfg.false_target : "";
  const needsValue =
    ROUTER_OPERATORS.find((o) => o.value === operator)?.needsValue ?? true;

  return (
    <section className="space-y-3">
      <h3 className="text-xs uppercase tracking-wide text-zinc-500">Router</h3>
      <label className={LABEL_CLASS}>
        Field to check
        <CommitInput
          value={field}
          mono
          placeholder="e.g. ai_confidence, mrel_decision, validation_result.score"
          onCommit={(v) => onConfigChange(node.id, "field", v)}
        />
        <span className={HINT_CLASS}>
          The name of an earlier result. Use a dot to look inside one.
        </span>
      </label>
      <div className="grid grid-cols-2 gap-3">
        <label className={LABEL_CLASS}>
          Check
          <select
            value={operator}
            onChange={(e) => onConfigChange(node.id, "operator", e.target.value)}
            className={FIELD_CLASS}
          >
            {ROUTER_OPERATORS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
        {needsValue ? (
          <label className={LABEL_CLASS}>
            Value
            <CommitInput
              value={value}
              placeholder="e.g. 0.9 or not eligible"
              onCommit={(v) => onConfigChange(node.id, "value", v)}
            />
          </label>
        ) : null}
      </div>
      {outgoing.length === 0 ? (
        <p className="text-sm text-amber-700 dark:text-amber-400">
          Connect this Router to the steps it can send the run to, then pick
          the yes and no paths here.
        </p>
      ) : (
        <div className="grid grid-cols-2 gap-3">
          <label className={LABEL_CLASS}>
            Yes path
            <select
              value={yes}
              onChange={(e) =>
                onConfigChange(node.id, "true_target", e.target.value || null)
              }
              className={FIELD_CLASS}
            >
              <option value="">Choose a step…</option>
              {outgoing.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.label}
                </option>
              ))}
            </select>
          </label>
          <label className={LABEL_CLASS}>
            No path
            <select
              value={no}
              onChange={(e) =>
                onConfigChange(node.id, "false_target", e.target.value || null)
              }
              className={FIELD_CLASS}
            >
              <option value="">End here when the answer is no</option>
              {outgoing.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.label}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
    </section>
  );
}

function DecisionOutputConfig({
  node,
  aiSlots,
  onConfigChange,
}: {
  node: FlowNode;
  aiSlots: string[];
  onConfigChange: (nodeId: string, key: string, value: string | null) => void;
}) {
  const cfg = node.data.config;
  const from = typeof cfg.decision_from === "string" ? cfg.decision_from : "auto";
  const slot = typeof cfg.slot === "string" ? cfg.slot : "";
  return (
    <section className="space-y-3">
      <h3 className="text-xs uppercase tracking-wide text-zinc-500">
        Decision Output
      </h3>
      <label className={LABEL_CLASS}>
        Decide from
        <select
          value={from}
          onChange={(e) => onConfigChange(node.id, "decision_from", e.target.value)}
          className={FIELD_CLASS}
        >
          <option value="auto">Auto (rules, then measured confidence, then last AI answer)</option>
          <option value="validation">Validator rules</option>
          <option value="ai_confidence">Measured AI confidence</option>
          <option value="ai_output">One AI output</option>
        </select>
      </label>
      {from === "ai_output" ? (
        <label className={LABEL_CLASS}>
          AI output
          <select
            value={slot}
            onChange={(e) => onConfigChange(node.id, "slot", e.target.value || null)}
            className={FIELD_CLASS}
          >
            <option value="">Choose the output of an AI step…</option>
            {aiSlots.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <span className={HINT_CLASS}>
            The first line of that answer becomes the decision. It has no
            measured confidence.
          </span>
        </label>
      ) : null}
    </section>
  );
}

function ReportGeneratorConfig({
  node,
  onConfigChange,
}: {
  node: FlowNode;
  onConfigChange: (nodeId: string, key: string, value: string | null) => void;
}) {
  const cfg = node.data.config;
  const title = typeof cfg.title === "string" ? cfg.title : "";
  const outputPath = typeof cfg.output_path === "string" ? cfg.output_path : "";
  const includePrompts = cfg.include_prompts === "true" || cfg.include_prompts === true;
  return (
    <section className="space-y-3">
      <h3 className="text-xs uppercase tracking-wide text-zinc-500">
        Report Generator
      </h3>
      <label className={LABEL_CLASS}>
        Title
        <CommitInput
          value={title}
          placeholder="Leave empty to use the workflow name"
          onCommit={(v) => onConfigChange(node.id, "title", v)}
        />
      </label>
      <label className="flex items-center gap-2 text-sm text-zinc-700 dark:text-zinc-300">
        <input
          type="checkbox"
          checked={includePrompts}
          onChange={(e) =>
            onConfigChange(node.id, "include_prompts", e.target.checked ? "true" : null)
          }
        />
        Include the exact prompts sent to the model
      </label>
      <label className={LABEL_CLASS}>
        Save copy to folder (optional)
        <CommitInput
          value={outputPath}
          mono
          placeholder="C:\\Reports\\MREL (leave blank to skip)"
          onCommit={(v) => onConfigChange(node.id, "output_path", v)}
        />
        <span className={HINT_CLASS}>
          A folder on the backend machine. The report can always be
          downloaded from the run page.
        </span>
      </label>
    </section>
  );
}
