"use client";

import { Trash2 } from "lucide-react";
import "@xyflow/react/dist/style.css";

import { createContext, useCallback, useContext, useMemo, useState } from "react";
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
  allModes,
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
 *
 * On a project layer the generic layer's modes are drawn too, with a
 * dashed border: they can be moved around the canvas and given project
 * sub-modes, but not renamed, re-parented or deleted. Double-click a
 * bubble to rename it in place (Enter keeps it, Escape cancels).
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
  // From the pinned generic layer: read-only here.
  inherited: boolean;
};
type RootData = { kind: "root"; label: string };

// Inline rename, shared with the node components. ROOT_ID edits the
// ontology's name.
type InlineEdit = {
  editingId: string | null;
  commit: (id: string, label: string) => void;
  cancel: () => void;
};
const InlineEditContext = createContext<InlineEdit>({
  editingId: null,
  commit: () => {},
  cancel: () => {},
});

function InlineLabel({ id, label, className }: { id: string; label: string; className: string }) {
  const { editingId, commit, cancel } = useContext(InlineEditContext);
  if (editingId !== id) return <p className={className}>{label}</p>;
  return (
    <input
      autoFocus
      defaultValue={label}
      onFocus={(e) => e.currentTarget.select()}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === "Enter") commit(id, e.currentTarget.value);
        else if (e.key === "Escape") cancel();
      }}
      onBlur={(e) => commit(id, e.currentTarget.value)}
      aria-label="Rename"
      // nodrag/nopan: let the cursor select text instead of moving the map.
      className={`nodrag nopan w-full min-w-[8rem] rounded bg-white dark:bg-zinc-900 border border-brand-500 px-1 py-0.5 text-center outline-none ${className}`}
    />
  );
}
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

function ModeNode({ id, data, selected }: NodeProps<Node<ModeData, "mode">>) {
  return (
    <div
      className={[
        "rounded-lg border-2 px-3 py-2 shadow-sm text-center max-w-[190px]",
        data.tone,
        data.inherited ? "border-dashed opacity-90" : "",
        data.isCategory ? "font-semibold" : "",
        selected ? "ring-2 ring-zinc-900 dark:ring-zinc-100" : "",
      ].join(" ")}
      title={data.inherited ? "Generic mode: shared by every project, read-only here" : undefined}
    >
      <CentreHandles />
      {data.inherited ? (
        <p className="text-[9px] uppercase tracking-wide text-zinc-500 leading-none mb-0.5">
          generic
        </p>
      ) : null}
      <InlineLabel
        id={id}
        label={data.label}
        className="text-sm text-zinc-900 dark:text-zinc-50 leading-tight"
      />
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
      <InlineLabel
        id={ROOT_ID}
        label={data.label}
        className="text-base font-semibold text-zinc-900 dark:text-zinc-50 leading-tight"
      />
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
  const totalLeaves = countLeaves(null);
  // Leaves sit far enough out that neighbouring bubbles don't overlap:
  // about 150px of arc each (two layers make a big tree).
  const leafRadius = (150 * totalLeaves) / (2 * Math.PI);
  const pos = new Map<string, { x: number; y: number }>();
  const place = (id: string | null, from: number, to: number, depth: number) => {
    const c = kids.get(id) ?? [];
    const total = c.reduce((s, k) => s + (leaves.get(k.id) ?? 1), 0) || 1;
    let start = from;
    for (const k of c) {
      const span = ((to - from) * (leaves.get(k.id) ?? 1)) / total;
      const angle = start + span / 2;
      const ring = 230 * (depth + 1) + (depth > 0 ? 40 : 0);
      const isLeaf = (kids.get(k.id) ?? []).length === 0;
      const radius = isLeaf ? Math.max(ring, leafRadius) : ring;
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

function modeNode(m: FailureMode, inherited: boolean): ModeNodeT {
  return {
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
      inherited,
    },
  };
}

function toNodes(ontology: FailureOntology, counts: Map<string, number>): MapNode[] {
  const inheritedIds = new Set((ontology.inheritedModes ?? []).map((m) => m.id));
  const every = allModes(ontology);
  const modes: ModeNodeT[] = every.map((m) => modeNode(m, inheritedIds.has(m.id)));
  if (every.some((m) => !m.position)) {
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
  // Shared standalone ontologies this one could build on.
  generics?: FailureOntology[];
  projectNames?: Record<string, string>;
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
  generics = [],
  projectNames = {},
}: {
  ontology: FailureOntology;
  stats: FailureOntologyStats | null;
  workflows: Workflow[];
  generics?: FailureOntology[];
  projectNames?: Record<string, string>;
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
  // The generic layer this one builds on, and the pinned version.
  const [extendsId, setExtendsId] = useState<string | null>(ontology.extendsId ?? null);
  const [extendsVersion, setExtendsVersion] = useState<string | null>(
    ontology.extendsVersion ?? null,
  );
  const [baseBusy, setBaseBusy] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const isGeneric = (ontology.extendedBy ?? []).length > 0;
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
      if (all.find((n) => n.id === child)?.data.inherited) {
        setMessage({
          tone: "err",
          text: "Generic modes stay where the generic layer puts them. Add a project sub-mode under one instead.",
        });
        return;
      }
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
          inherited: false,
        },
      };
      update((ns) => [...ns, node]);
      setSelectedId(id);
    },
    [nodes, update],
  );

  const removeSubtree = useCallback(
    (id: string) => {
      if (nodes.find((n) => n.id === id && isMode(n) && n.data.inherited)) return;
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
          n.id === id && isMode(n) && !n.data.inherited
            ? { ...n, data: { ...n.data, [field]: value } }
            : n,
        ),
      );
    },
    [update],
  );

  const inlineEdit: InlineEdit = useMemo(
    () => ({
      editingId,
      commit: (id, label) => {
        setEditingId(null);
        const next = label.trim();
        if (!next) return; // an empty label would not save; keep the old one
        if (id === ROOT_ID) {
          if (next !== name) {
            setName(next);
            setDirty(true);
          }
          return;
        }
        const current = nodes.find((n) => n.id === id);
        if (current && isMode(current) && current.data.label !== next) {
          setModeField(id, "label", next);
        }
      },
      cancel: () => setEditingId(null),
    }),
    [editingId, name, nodes, setModeField],
  );

  const onNodeDoubleClick = useCallback(
    (id: string) => {
      const n = nodes.find((x) => x.id === id);
      if (n && isMode(n) && n.data.inherited) {
        setMessage({
          tone: "err",
          text: "Generic modes are renamed in the generic layer, not in a project layer.",
        });
        return;
      }
      setSelectedId(id);
      setEditingId(id);
    },
    [nodes],
  );

  /**
   * Build on another generic layer, move the pin, or detach. Swaps the
   * dashed generic bubbles for that version's modes, keeping where they
   * were drawn when the id is unchanged.
   */
  const applyBase = useCallback(
    async (baseId: string | null, baseVersion: string | null) => {
      setBaseBusy(true);
      try {
        let baseModes: FailureMode[] = [];
        let pinned: string | null = null;
        if (baseId) {
          const base = baseVersion
            ? await api.failureOntologyVersion(baseId, baseVersion)
            : await api.failureOntology(baseId);
          baseModes = base.modes;
          pinned = base.version;
        }
        const ids = new Set(baseModes.map((m) => m.id));
        setNodes((ns) => {
          const old = new Map(ns.filter(isMode).map((n) => [n.id, n]));
          const own = ns.filter((n) => !(isMode(n) && n.data.inherited));
          const clash = own.filter((n) => ids.has(n.id));
          if (clash.length) {
            setMessage({
              tone: "err",
              text: `This project uses mode id(s) the generic layer also has: ${clash
                .map((n) => n.id)
                .join(", ")}. Saving will be refused until they differ.`,
            });
          }
          // Own modes hanging off a generic mode that is gone move up to
          // the top level rather than float without a parent.
          const kept = own.map((n) =>
            isMode(n) &&
            n.data.parentId &&
            !ids.has(n.data.parentId) &&
            old.get(n.data.parentId)?.data.inherited
              ? { ...n, data: { ...n.data, parentId: null } }
              : n,
          );
          const added = baseModes.map((m) => {
            const prev = old.get(m.id);
            return modeNode({ ...m, position: prev?.position ?? m.position ?? null }, true);
          });
          const merged = [...kept, ...added];
          const unplaced = added.filter((n) => !old.has(n.id));
          if (unplaced.length) {
            const pos = radialLayout(merged.filter(isMode));
            for (const n of unplaced) n.position = pos.get(n.id) ?? n.position;
          }
          return decorate(merged, counts);
        });
        setExtendsId(baseId);
        setExtendsVersion(pinned);
        setDirty(true);
      } catch (e) {
        setMessage({ tone: "err", text: e instanceof Error ? e.message : "Could not load the generic layer." });
      } finally {
        setBaseBusy(false);
      }
    },
    [setNodes, counts],
  );

  const onSave = useCallback(async () => {
    const payloadModes: FailureMode[] = nodes
      .filter(isMode)
      .filter((n) => !n.data.inherited)
      .map((n) => ({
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
      const inheritedLayout = Object.fromEntries(
        nodes
          .filter(isMode)
          .filter((n) => n.data.inherited)
          .map((n) => [n.id, { x: n.position.x, y: n.position.y }]),
      );
      const saved = await api.replaceFailureOntology(ontology.id, {
        name: name.trim(),
        description: description.trim(),
        extendsId,
        extendsVersion,
        modes: payloadModes,
        inheritedLayout,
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
  }, [nodes, name, description, ontology.id, version, router, extendsId, extendsVersion]);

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
  const labelOf = useMemo(
    () => new Map(nodes.filter(isMode).map((n) => [n.id, n.data.label])),
    [nodes],
  );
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
        <InlineEditContext.Provider value={inlineEdit}>
        <ReactFlow
          nodes={displayNodes}
          edges={edges}
          onNodesChange={handleNodesChange}
          onConnect={onConnect}
          onNodeClick={(_, n) => setSelectedId(n.id)}
          onNodeDoubleClick={(_, n) => onNodeDoubleClick(n.id)}
          zoomOnDoubleClick={false}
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
        </InlineEditContext.Provider>
        <p className="absolute bottom-3 left-1/2 -translate-x-1/2 z-10 text-[11px] text-zinc-500 bg-white/80 dark:bg-zinc-950/80 rounded px-2 py-1">
          Click a node to edit it · double-click to rename it (Enter keeps it, Esc cancels) · drag a node&apos;s bottom dot onto another node to move it under that node
        </p>
      </div>

      <aside className="w-80 shrink-0 border-l border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950 overflow-y-auto p-4 space-y-5">
        {selected && isMode(selected) && selected.data.inherited ? (
          <section className="space-y-3">
            <p className="text-[11px] uppercase tracking-wide text-zinc-500">
              Generic {selected.data.parentId === null ? "category" : "failure mode"}
            </p>
            <p className="text-sm font-medium text-zinc-900 dark:text-zinc-50">
              {selected.data.label}
            </p>
            {selected.data.description ? (
              <p className="text-xs text-zinc-600 dark:text-zinc-400">{selected.data.description}</p>
            ) : null}
            <p className="text-[11px] font-mono text-zinc-500">id: {selected.id}</p>
            <p className="text-xs text-zinc-500">
              Shared by every project on this generic layer, so it can&apos;t be
              renamed, moved or deleted here. Add a sub-mode to specialise it
              for this project.
            </p>
            {selected.data.count > 0 ? (
              <p className="text-xs text-zinc-600 dark:text-zinc-400">
                Tagged {selected.data.count}× by reviewers.
              </p>
            ) : null}
            <button
              type="button"
              onClick={() => addChild(selected.id)}
              className="text-sm px-3 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 hover:bg-zinc-100 dark:hover:bg-zinc-800"
            >
              + Project sub-mode
            </button>
          </section>
        ) : selected && isMode(selected) ? (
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
              {modes.filter((m) => !m.data.inherited).length}
              {extendsId ? " own" : ""} modes · version {version}. Renaming or
              adding modes creates a new version; moving nodes doesn&apos;t.
            </p>
            <LayerControls
              ontology={ontology}
              isGeneric={isGeneric}
              extendsId={extendsId}
              extendsVersion={extendsVersion}
              generics={generics}
              busy={baseBusy}
              onApply={applyBase}
            />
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
              <ByProject stats={stats} labels={labelOf} projectNames={projectNames} />
            </>
          )}
        </section>
      </aside>
    </div>
  );
}

function LayerControls({
  ontology,
  isGeneric,
  extendsId,
  extendsVersion,
  generics,
  busy,
  onApply,
}: {
  ontology: FailureOntology;
  isGeneric: boolean;
  extendsId: string | null;
  extendsVersion: string | null;
  generics: FailureOntology[];
  busy: boolean;
  onApply: (baseId: string | null, version: string | null) => void;
}) {
  if (isGeneric) {
    const n = (ontology.extendedBy ?? []).length;
    return (
      <div className="rounded-md border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-3 space-y-1">
        <p className="text-xs font-medium text-zinc-900 dark:text-zinc-50">Generic layer</p>
        <p className="text-xs text-zinc-500">
          {n} project layer{n === 1 ? "" : "s"} build on this one. Each keeps
          the version it pinned, so edits here reach a project only when it
          moves its pin. Tags made through those layers are counted here at
          the generic mode they fall under.
        </p>
      </div>
    );
  }
  const options = generics.filter((g) => g.id !== ontology.id);
  const base = options.find((g) => g.id === extendsId);
  const latest =
    extendsId === ontology.extendsId ? ontology.extendsLatestVersion : base?.version;
  return (
    <div className="rounded-md border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-3 space-y-2">
      <p className="text-xs font-medium text-zinc-900 dark:text-zinc-50">
        {extendsId ? "Project layer" : "Standalone"}
      </p>
      {extendsId ? (
        <p className="text-xs text-zinc-500">
          Builds on <span className="font-medium">{base?.name ?? extendsId}</span>, pinned at
          v{extendsVersion}. Its modes are drawn dashed: you can add project
          sub-modes under them, but not change them.
        </p>
      ) : (
        <p className="text-xs text-zinc-500">
          Standalone. Build on a shared generic layer to tag in the same base
          vocabulary as other projects.
        </p>
      )}
      {extendsId && latest && latest !== extendsVersion ? (
        <button
          type="button"
          disabled={busy}
          onClick={() => onApply(extendsId, latest)}
          className="text-xs px-2.5 py-1 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90 disabled:opacity-50"
        >
          Move pin to v{latest}
        </button>
      ) : null}
      <label className="flex items-center gap-2 text-xs text-zinc-500">
        Build on
        <select
          value={extendsId ?? ""}
          disabled={busy}
          onChange={(e) => onApply(e.target.value || null, null)}
          className="flex-1 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-xs"
        >
          <option value="">nothing (standalone)</option>
          {options.map((g) => (
            <option key={g.id} value={g.id}>
              {g.name}
            </option>
          ))}
          {extendsId && !base ? <option value={extendsId}>{extendsId}</option> : null}
        </select>
      </label>
      <p className="text-[11px] text-zinc-500">Takes effect when you save.</p>
    </div>
  );
}

/** Tags per project, so projects can be compared in the shared vocabulary. */
function ByProject({
  stats,
  labels,
  projectNames,
}: {
  stats: FailureOntologyStats;
  labels: Map<string, string>;
  projectNames: Record<string, string>;
}) {
  const rows = stats.byProject ?? [];
  const projects = [...new Set(rows.map((r) => r.projectId ?? ""))];
  if (projects.length < 2) return null;
  return (
    <div className="space-y-1 pt-2">
      <h4 className="text-[11px] uppercase tracking-wide text-zinc-500">By project</h4>
      {projects.map((p) => {
        const mine = rows.filter((r) => (r.projectId ?? "") === p);
        const total = mine.reduce((s, r) => s + r.count, 0);
        return (
          <div key={p || "none"} className="text-xs border-t border-zinc-200 dark:border-zinc-800 pt-1">
            <p className="flex justify-between text-zinc-700 dark:text-zinc-300">
              <span>{p ? projectNames[p] ?? p : "No project"}</span>
              <span className="font-mono">{total}</span>
            </p>
            <p className="text-zinc-500">
              {mine
                .slice(0, 3)
                .map((r) => `${labels.get(r.modeId) ?? r.modeId} ${r.count}`)
                .join(" · ")}
            </p>
          </div>
        );
      })}
    </div>
  );
}
