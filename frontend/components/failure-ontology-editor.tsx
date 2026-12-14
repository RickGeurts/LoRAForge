"use client";

import { Trash2 } from "lucide-react";
import "@xyflow/react/dist/style.css";

import { useCallback, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Background,
  Controls,
  Handle,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
  type NodeTypes,
} from "@xyflow/react";

import {
  api,
  type FailureMode,
  type FailureOntology,
  type FailureOntologyStats,
  type Workflow,
} from "@/lib/api";

/**
 * Mind-map editor for a failure ontology.
 *
 * The centre node is the ontology itself; every mode hangs off it or off
 * another mode, so the canvas is always one tree. Drag from a node's
 * bottom dot onto another node to make it the parent. The tree is the
 * vocabulary a reviewer uses at Human Review to say what went wrong, so
 * mode ids stay fixed once created — renaming a mode keeps past tags
 * pointing at the same thing.
 */

const ROOT_ID = "__ontology__";

// Each top-level category and everything under it share a colour, so a
// cluster on the map reads as one family of failures.
const BRANCH_TONES = [
  "border-orange-400 bg-orange-50 dark:bg-orange-950/40",
  "border-emerald-400 bg-emerald-50 dark:bg-emerald-950/40",
  "border-yellow-400 bg-yellow-50 dark:bg-yellow-950/40",
  "border-sky-400 bg-sky-50 dark:bg-sky-950/40",
  "border-violet-400 bg-violet-50 dark:bg-violet-950/40",
  "border-rose-400 bg-rose-50 dark:bg-rose-950/40",
];

type ModeData = {
  kind: "mode";
  label: string;
  description: string;
  parentId: string | null;
  tone: string;
  count: number;
  isCategory: boolean;
};
type RootData = { kind: "root"; label: string };
type MapNode = Node<ModeData, "mode"> | Node<RootData, "root">;

const hiddenHandle = {
  top: "50%",
  left: "50%",
  opacity: 0,
  width: 1,
  height: 1,
  minWidth: 1,
  minHeight: 1,
  border: 0,
  pointerEvents: "none" as const,
};

function CentreHandles() {
  return (
    <>
      <Handle id="in" type="target" position={Position.Top} style={hiddenHandle} />
      <Handle
        id="c"
        type="source"
        position={Position.Top}
        style={hiddenHandle}
        isConnectable={false}
      />
      <Handle
        id="drag"
        type="source"
        position={Position.Bottom}
        className="!w-2.5 !h-2.5 !bg-zinc-400 hover:!bg-zinc-700"
        title="Drag onto another node to make it the parent"
      />
    </>
  );
}

function ModeNode({ data, selected }: NodeProps<Node<ModeData, "mode">>) {
  return (
    <div
      className={[
        "rounded-lg border-2 px-3 py-2 shadow-sm text-center max-w-[190px]",
        data.tone,
        data.isCategory ? "font-semibold" : "",
        selected ? "ring-2 ring-zinc-900 dark:ring-zinc-100" : "",
      ].join(" ")}
    >
      <CentreHandles />
      <p className="text-sm text-zinc-900 dark:text-zinc-50 leading-tight">
        {data.label}
      </p>
      {data.count > 0 ? (
        <span
          className="mt-1 inline-block text-[10px] px-1.5 rounded-full bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950"
          title="Times reviewers tagged this mode"
        >
          {data.count}× tagged
        </span>
      ) : null}
    </div>
  );
}

function RootNode({ data, selected }: NodeProps<Node<RootData, "root">>) {
  return (
    <div
      className={[
        "rounded-xl border-2 border-zinc-800 dark:border-zinc-200 bg-white dark:bg-zinc-900 px-4 py-3 shadow max-w-[220px] text-center",
        selected ? "ring-2 ring-offset-2 ring-zinc-900 dark:ring-zinc-100" : "",
      ].join(" ")}
    >
      <CentreHandles />
      <p className="text-base font-semibold text-zinc-900 dark:text-zinc-50 leading-tight">
        {data.label}
      </p>
    </div>
  );
}

const NODE_TYPES: NodeTypes = { mode: ModeNode, root: RootNode };

// ---------------------------------------------------------------------
// Tree helpers
// ---------------------------------------------------------------------

type ModeNodeT = Node<ModeData, "mode">;

function isMode(n: MapNode): n is ModeNodeT {
  return n.type === "mode";
}

function childrenOf(nodes: ModeNodeT[]): Map<string | null, ModeNodeT[]> {
  const out = new Map<string | null, ModeNodeT[]>();
  for (const n of nodes) {
    const list = out.get(n.data.parentId) ?? [];
    list.push(n);
    out.set(n.data.parentId, list);
  }
  return out;
}

function subtreeIds(rootId: string, nodes: ModeNodeT[]): Set<string> {
  const kids = childrenOf(nodes);
  const out = new Set<string>();
  const stack = [rootId];
  while (stack.length) {
    const id = stack.pop()!;
    if (out.has(id)) continue;
    out.add(id);
    for (const c of kids.get(id) ?? []) stack.push(c.id);
  }
  return out;
}

/** Top-level ancestor of each mode, for colouring by branch. */
function branchOf(nodes: ModeNodeT[]): Map<string, string> {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const out = new Map<string, string>();
  for (const n of nodes) {
    let cur = n;
    const seen = new Set<string>();
    while (cur.data.parentId && byId.has(cur.data.parentId) && !seen.has(cur.id)) {
      seen.add(cur.id);
      cur = byId.get(cur.data.parentId)!;
    }
    out.set(n.id, cur.id);
  }
  return out;
}

/**
 * Radial mind-map layout: the ontology in the centre, categories on the
 * first ring, each subtree in its own wedge sized by how many leaves it has.
 */
function radialLayout(nodes: ModeNodeT[]): Map<string, { x: number; y: number }> {
  const kids = childrenOf(nodes);
  const leaves = new Map<string | null, number>();
  const countLeaves = (id: string | null): number => {
    const c = kids.get(id) ?? [];
    const n = c.length === 0 ? 1 : c.reduce((s, k) => s + countLeaves(k.id), 0);
    leaves.set(id, n);
    return n;
  };
  countLeaves(null);
  const pos = new Map<string, { x: number; y: number }>();
  const place = (id: string | null, from: number, to: number, depth: number) => {
    const c = kids.get(id) ?? [];
    const total = c.reduce((s, k) => s + (leaves.get(k.id) ?? 1), 0) || 1;
    let start = from;
    for (const k of c) {
      const span = ((to - from) * (leaves.get(k.id) ?? 1)) / total;
      const angle = start + span / 2;
      const radius = 230 * (depth + 1) + (depth > 0 ? 40 : 0);
      pos.set(k.id, {
        x: Math.cos(angle) * radius - 80,
        y: Math.sin(angle) * radius - 20,
      });
      place(k.id, start, start + span, depth + 1);
      start += span;
    }
  };
  place(null, -Math.PI / 2, (3 * Math.PI) / 2, 0);
  return pos;
}

function decorate(nodes: MapNode[], counts: Map<string, number>): MapNode[] {
  const modes = nodes.filter(isMode);
  const branch = branchOf(modes);
  const categories = modes.filter((m) => m.data.parentId === null).map((m) => m.id);
  return nodes.map((n) => {
    if (!isMode(n)) return n;
    const idx = categories.indexOf(branch.get(n.id) ?? n.id);
    return {
      ...n,
      data: {
        ...n.data,
        isCategory: n.data.parentId === null,
        tone: BRANCH_TONES[(idx < 0 ? 0 : idx) % BRANCH_TONES.length],
        count: counts.get(n.id) ?? 0,
      },
    };
  });
}

function toNodes(ontology: FailureOntology, counts: Map<string, number>): MapNode[] {
  const modes: ModeNodeT[] = ontology.modes.map((m) => ({
    id: m.id,
    type: "mode",
    position: m.position ?? { x: 0, y: 0 },
    data: {
      kind: "mode",
      label: m.label,
      description: m.description,
      parentId: m.parentId,
      tone: BRANCH_TONES[0],
      count: 0,
      isCategory: m.parentId === null,
    },
  }));
  if (ontology.modes.some((m) => !m.position)) {
    const pos = radialLayout(modes);
    for (const m of modes) m.position = pos.get(m.id) ?? m.position;
  }
  const root: Node<RootData, "root"> = {
    id: ROOT_ID,
    type: "root",
    position: { x: -100, y: -24 },
    data: { kind: "root", label: ontology.name },
  };
  return decorate([root, ...modes], counts);
}

function newModeId(label: string, taken: Set<string>): string {
  const base =
    label
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 32) || "mode";
  let id = base;
  let i = 2;
  while (taken.has(id)) id = `${base}_${i++}`;
  return id;
}

// ---------------------------------------------------------------------
// Editor
// ---------------------------------------------------------------------

export function FailureOntologyEditor(props: {
  ontology: FailureOntology;
  stats: FailureOntologyStats | null;
  workflows: Workflow[];
}) {
  return (
    <ReactFlowProvider>
      <EditorInner {...props} />
    </ReactFlowProvider>
  );
}

function EditorInner({
  ontology,
  stats,
  workflows,
}: {
  ontology: FailureOntology;
  stats: FailureOntologyStats | null;
  workflows: Workflow[];
}) {
  const router = useRouter();
  const { fitView } = useReactFlow();
  const counts = useMemo(
    () => new Map((stats?.byMode ?? []).map((c) => [c.modeId, c.count])),
    [stats],
  );
  const [nodes, setNodes, onNodesChange] = useNodesState<MapNode>(
    toNodes(ontology, counts),
  );
  const [name, setName] = useState(ontology.name);
  const [description, setDescription] = useState(ontology.description);
  const [version, setVersion] = useState(ontology.version);
  const [selectedId, setSelectedId] = useState<string | null>(ROOT_ID);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [message, setMessage] = useState<{ tone: "ok" | "err"; text: string } | null>(
    null,
  );

  const modes = nodes.filter(isMode);

  // Edges are derived from parent links, never edited directly: a mode
  // always has exactly one parent (a mode, or the ontology itself).
  const edges: Edge[] = useMemo(
    () =>
      nodes.filter(isMode).map((n) => ({
        id: `e_${n.id}`,
        source: n.data.parentId ?? ROOT_ID,
        sourceHandle: "c",
        target: n.id,
        targetHandle: "in",
        type: "straight",
        style: { strokeWidth: 1.5 },
        deletable: false,
      })),
    [nodes],
  );

  const update = useCallback(
    (fn: (ns: MapNode[]) => MapNode[]) => {
      setNodes((ns) => decorate(fn(ns), counts));
      setDirty(true);
      setMessage(null);
    },
    [setNodes, counts],
  );

  const onConnect = useCallback(
    (conn: Connection) => {
      const parent = conn.source;
      const child = conn.target;
      if (!parent || !child || child === ROOT_ID || parent === child) return;
      const all = nodes.filter(isMode);
      if (parent !== ROOT_ID && subtreeIds(child, all).has(parent)) {
        setMessage({
          tone: "err",
          text: "A mode can't sit under one of its own sub-modes.",
        });
        return;
      }
      update((ns) =>
        ns.map((n) =>
          n.id === child && isMode(n)
            ? { ...n, data: { ...n.data, parentId: parent === ROOT_ID ? null : parent } }
            : n,
        ),
      );
    },
    [nodes, update],
  );

  const addChild = useCallback(
    (parentId: string | null) => {
      const taken = new Set(nodes.map((n) => n.id));
      const label = parentId ? "New failure mode" : "New category";
      const id = newModeId(label, taken);
      const anchor = nodes.find((n) => n.id === (parentId ?? ROOT_ID));
      const siblings = nodes.filter(
        (n) => isMode(n) && n.data.parentId === parentId,
      ).length;
      const base = anchor?.position ?? { x: 0, y: 0 };
      const angle = (siblings * Math.PI) / 4;
      const node: ModeNodeT = {
        id,
        type: "mode",
        position: {
          x: base.x + Math.cos(angle) * 220,
          y: base.y + Math.sin(angle) * 140 + 60,
        },
        data: {
          kind: "mode",
          label,
          description: "",
          parentId,
          tone: BRANCH_TONES[0],
          count: 0,
          isCategory: parentId === null,
        },
      };
      update((ns) => [...ns, node]);
      setSelectedId(id);
    },
    [nodes, update],
  );

  const removeSubtree = useCallback(
    (id: string) => {
      const doomed = subtreeIds(id, nodes.filter(isMode));
      const tagged = [...doomed].reduce((s, m) => s + (counts.get(m) ?? 0), 0);
      const msg =
        `Delete this mode${doomed.size > 1 ? ` and its ${doomed.size - 1} sub-mode(s)` : ""}?` +
        (tagged > 0
          ? ` Reviewers used ${tagged === 1 ? "it once" : `them ${tagged} times`}; ` +
            "past run records keep their own copy of the label."
          : "");
      if (!window.confirm(msg)) return;
      update((ns) => ns.filter((n) => !doomed.has(n.id)));
      setSelectedId(ROOT_ID);
    },
    [nodes, counts, update],
  );

  const relayout = useCallback(() => {
    const pos = radialLayout(nodes.filter(isMode));
    update((ns) =>
      ns.map((n) => (isMode(n) && pos.has(n.id) ? { ...n, position: pos.get(n.id)! } : n)),
    );
    window.setTimeout(() => fitView({ padding: 0.15 }), 50);
  }, [nodes, update, fitView]);

  const setModeField = useCallback(
    (id: string, field: "label" | "description", value: string) => {
      update((ns) =>
        ns.map((n) =>
          n.id === id && isMode(n) ? { ...n, data: { ...n.data, [field]: value } } : n,
        ),
      );
    },
    [update],
  );

  const onSave = useCallback(async () => {
    const payloadModes: FailureMode[] = nodes.filter(isMode).map((n) => ({
      id: n.id,
      label: n.data.label.trim(),
      description: n.data.description.trim(),
      parentId: n.data.parentId,
      position: { x: n.position.x, y: n.position.y },
    }));
    if (!name.trim()) {
      setMessage({ tone: "err", text: "Give the ontology a name." });
      return;
    }
    if (payloadModes.some((m) => !m.label)) {
      setMessage({ tone: "err", text: "Every mode needs a label." });
      return;
    }
    setSaving(true);
    try {
      const saved = await api.replaceFailureOntology(ontology.id, {
        name: name.trim(),
        description: description.trim(),
        modes: payloadModes,
      });
      const bumped = saved.version !== version;
      setVersion(saved.version);
      setDirty(false);
      setMessage({
        tone: "ok",
        text: bumped ? `Saved as version ${saved.version}.` : "Saved (layout only).",
      });
      router.refresh();
    } catch (e) {
      setMessage({ tone: "err", text: e instanceof Error ? e.message : "Save failed." });
    } finally {
      setSaving(false);
    }
  }, [nodes, name, description, ontology.id, version, router]);

  // Position changes (drags) come through onNodesChange; mark dirty so the
  // layout gets saved too, but don't re-decorate on every pixel.
  const handleNodesChange: typeof onNodesChange = useCallback(
    (changes) => {
      onNodesChange(changes);
      if (changes.some((c) => c.type === "position" && c.dragging === false)) {
        setDirty(true);
      }
    },
    [onNodesChange],
  );

  // Root label tracks the name field.
  const displayNodes = useMemo(
    () =>
      nodes.map((n) =>
        n.id === ROOT_ID
          ? { ...n, data: { kind: "root" as const, label: name || "Untitled ontology" } }
          : n,
      ) as MapNode[],
    [nodes, name],
  );

  const selected = nodes.find((n) => n.id === selectedId) ?? null;
  const usedBy = workflows.flatMap((w) =>
    w.nodes
      .filter((n) => n.failureOntologyId === ontology.id)
      .map((n) => ({ workflow: w, node: n })),
  );

  return (
    <div className="flex h-[calc(100vh-12rem)] min-h-[520px] border-t border-zinc-200 dark:border-zinc-800">
      <div className="flex-1 relative">
        <div className="absolute top-3 left-3 z-10 flex items-center gap-2">
          <button
            type="button"
            onClick={() => addChild(null)}
            className="text-sm px-3 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 hover:bg-zinc-50 dark:hover:bg-zinc-800"
          >
            + Category
          </button>
          <button
            type="button"
            onClick={relayout}
            className="text-sm px-3 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 hover:bg-zinc-50 dark:hover:bg-zinc-800"
          >
            Tidy layout
          </button>
        </div>
        <div className="absolute top-3 right-3 z-10 flex items-center gap-2">
          {message ? (
            <span
              className={`text-xs px-2 py-1 rounded max-w-md ${
                message.tone === "ok"
                  ? "bg-green-100 text-green-800 dark:bg-green-950/40 dark:text-green-300"
                  : "bg-red-100 text-red-800 dark:bg-red-950/40 dark:text-red-300"
              }`}
            >
              {message.text}
            </span>
          ) : null}
          <span className="text-xs text-zinc-500">v{version}</span>
          <button
            type="button"
            onClick={onSave}
            disabled={saving || !dirty}
            className="text-sm px-3 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90 disabled:opacity-40"
          >
            {saving ? "Saving…" : dirty ? "Save" : "Saved"}
          </button>
        </div>
        <ReactFlow
          nodes={displayNodes}
          edges={edges}
          onNodesChange={handleNodesChange}
          onConnect={onConnect}
          onNodeClick={(_, n) => setSelectedId(n.id)}
          onPaneClick={() => setSelectedId(ROOT_ID)}
          nodeTypes={NODE_TYPES}
          deleteKeyCode={null}
          fitView
          fitViewOptions={{ padding: 0.15 }}
          minZoom={0.2}
        >
          <Background gap={20} />
          <Controls />
        </ReactFlow>
        <p className="absolute bottom-3 left-1/2 -translate-x-1/2 z-10 text-[11px] text-zinc-500 bg-white/80 dark:bg-zinc-950/80 rounded px-2 py-1">
          Click a node to edit it · drag a node&apos;s bottom dot onto another node to move it under that node
        </p>
      </div>

      <aside className="w-80 shrink-0 border-l border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950 overflow-y-auto p-4 space-y-5">
        {selected && isMode(selected) ? (
          <section className="space-y-3">
            <p className="text-[11px] uppercase tracking-wide text-zinc-500">
              {selected.data.parentId === null ? "Category" : "Failure mode"}
            </p>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-zinc-500">Label</span>
              <input
                value={selected.data.label}
                onChange={(e) => setModeField(selected.id, "label", e.target.value)}
                className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-sm"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-zinc-500">
                What a reviewer means by it
              </span>
              <textarea
                value={selected.data.description}
                onChange={(e) =>
                  setModeField(selected.id, "description", e.target.value)
                }
                rows={3}
                className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-sm"
              />
            </label>
            <p className="text-[11px] font-mono text-zinc-500">id: {selected.id}</p>
            {selected.data.count > 0 ? (
              <p className="text-xs text-zinc-600 dark:text-zinc-400">
                Tagged {selected.data.count}× by reviewers.
              </p>
            ) : null}
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => addChild(selected.id)}
                className="text-sm px-3 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              >
                + Sub-mode
              </button>
              <button
                type="button"
                onClick={() => removeSubtree(selected.id)}
                className="inline-flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-md border border-red-300 dark:border-red-900 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40"
              >
                <Trash2 size={14} aria-hidden />
                Delete
              </button>
            </div>
          </section>
        ) : (
          <section className="space-y-3">
            <p className="text-[11px] uppercase tracking-wide text-zinc-500">
              Ontology
            </p>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-zinc-500">Name</span>
              <input
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  setDirty(true);
                }}
                className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-sm"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-xs text-zinc-500">Workflow context</span>
              <textarea
                value={description}
                onChange={(e) => {
                  setDescription(e.target.value);
                  setDirty(true);
                }}
                rows={3}
                className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-sm"
              />
            </label>
            <p className="text-xs text-zinc-500">
              {modes.length} modes · version {version}. Renaming or adding
              modes creates a new version; moving nodes doesn&apos;t.
            </p>
          </section>
        )}

        <section className="space-y-2">
          <h3 className="text-[11px] uppercase tracking-wide text-zinc-500">
            Bound to workflow nodes
          </h3>
          {usedBy.length === 0 ? (
            <p className="text-xs text-zinc-500">
              Not used yet. Open a workflow, double-click a node and pick this
              ontology under &ldquo;Failure ontology&rdquo;.
            </p>
          ) : (
            <ul className="space-y-1">
              {usedBy.map(({ workflow, node }) => (
                <li key={`${workflow.id}/${node.id}`} className="text-xs">
                  <a
                    href={`/workflows/${workflow.id}`}
                    className="text-zinc-700 dark:text-zinc-300 hover:underline"
                  >
                    {workflow.name} · {node.label}
                  </a>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="space-y-2">
          <h3 className="text-[11px] uppercase tracking-wide text-zinc-500">
            Where reviewers find errors
          </h3>
          {!stats || stats.totalTags === 0 ? (
            <p className="text-xs text-zinc-500">
              No review tags yet. Counts appear on the map once reviewers tag
              steps at Human Review.
            </p>
          ) : (
            <>
              <p className="text-xs text-zinc-500">
                {stats.totalTags} tag(s) across {stats.reviewedRuns} reviewed run(s).
              </p>
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-left text-zinc-500">
                    <th className="font-normal pb-1">Step</th>
                    <th className="font-normal pb-1">Mode</th>
                    <th className="font-normal pb-1 text-right">Tags</th>
                  </tr>
                </thead>
                <tbody>
                  {stats.byNode.slice(0, 12).map((r) => (
                    <tr
                      key={`${r.workflowId}/${r.nodeId}/${r.modeId}`}
                      className="border-t border-zinc-200 dark:border-zinc-800"
                    >
                      <td className="py-1 pr-2">{r.nodeLabel}</td>
                      <td className="py-1 pr-2">{r.modeLabel}</td>
                      <td className="py-1 text-right font-mono">{r.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </section>
      </aside>
    </div>
  );
}
