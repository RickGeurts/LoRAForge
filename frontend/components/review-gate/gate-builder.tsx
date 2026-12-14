"use client";

import { useMemo, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  CircleAlert,
  CircleCheck,
  Copy,
  Eye,
  FileText,
  LayoutList,
  Plus,
  Redo2,
  Search,
  Trash2,
  Undo2,
} from "lucide-react";

import type {
  GateCondition,
  GateOperator,
  ReviewAnswer,
  ReviewBlock,
  ReviewBlockType,
  ReviewClause,
  ReviewForm,
} from "@/lib/api";
import {
  BLOCKS,
  OPERATORS,
  RUN_FIELDS,
  allBlocks,
  conditionText,
  evaluateForm,
  formAdvice,
  isAsk,
  labelColour,
  newBlock,
  newId,
  niceLabel,
  type BlockSetting,
} from "@/lib/review-gate";
import { BlockView, type BlockContext } from "@/components/review-gate/blocks";
import { GateForm } from "@/components/review-gate/review-screen";

// Labels the Clause Extractor writes. A builder can type others.
export const CLAUSE_LABELS = [
  "status",
  "subordination",
  "ranking",
  "security",
  "call_option",
  "maturity",
  "write_down",
  "governing_law",
  "issuer",
];

// Illustrative run state for the builder's preview only. It is never
// sent anywhere and never reaches a run.
const SAMPLE_FACTS: Record<string, unknown> = {
  ai_verdict: "not_eligible",
  ai_confidence: 0.62,
  mrel_decision: "not_eligible: the notes are secured by a pledge (Condition 5.2).",
  validation_result: {
    score: 0.75,
    failed: 1,
    rules: [
      { id: "r1", name: "Subordination clause present", status: "pass", reason: "Found in Condition 4.2" },
      { id: "r2", name: "Maturity at least 1 year", status: "pass", reason: "Maturity 15 March 2031" },
      { id: "r3", name: "No security interest", status: "fail", reason: '"pledge" found in Condition 5.2' },
      { id: "r4", name: "Governing law named", status: "pass", reason: "Dutch law, Condition 9" },
    ],
  },
};
const SAMPLE_CLAUSES: ReviewClause[] = [
  ["status", "4.2", 12, "The Notes constitute direct, unsecured and subordinated obligations of the Issuer…"],
  ["security", "5.2", 14, "The obligations of the Issuer are secured by a pledge over the Issuer's receivables…"],
  ["call_option", "4.3", 13, "The Issuer may redeem the Notes at its option on any Interest Payment Date on or after 15 March 2026…"],
].map(([type, section, page, text], i) => ({
  index: i,
  anchor: `tier2_2031.pdf p.${page} §${section}`,
  section: `§${section}`,
  title: null,
  type: String(type),
  tags: null,
  page: Number(page),
  sourceFile: "tier2_2031.pdf",
  documentIndex: 0,
  start: null,
  end: null,
  text: String(text),
  highlighted: true,
}));

const field =
  "w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2.5 py-1.5 text-sm text-zinc-900 dark:text-zinc-50 focus:outline-none focus:ring-2 focus:ring-violet-500/30";
const small = "text-[11px] font-medium uppercase tracking-wide text-zinc-500";

type Selection = { kind: "form" } | { kind: "section"; id: string } | { kind: "block"; id: string };

function emptyForm(): ReviewForm {
  return {
    id: newId("gate"),
    version: 1,
    title: "Review",
    intro: "",
    layout: "form",
    document: { labels: [], allowRelabel: true, allowAdd: true, requireAll: true },
    sections: [{ id: newId("s"), title: "Your decision", components: [] }],
    approveWhen: [],
  };
}

/**
 * Full-screen builder for a Human Review node's review gate. Blocks are
 * picked from a library, arranged in sections, and given rules in plain
 * words. "Try it" shows the reviewer's screen with sample data.
 */
export function GateBuilder({
  initial,
  example,
  onSave,
  onClose,
}: {
  initial: ReviewForm | null;
  example: () => ReviewForm;
  onSave: (form: ReviewForm) => void;
  onClose: () => void;
}) {
  const [form, setFormRaw] = useState<ReviewForm>(() => structuredClone(initial ?? emptyForm()));
  const [past, setPast] = useState<string[]>([]);
  const [future, setFuture] = useState<string[]>([]);
  const [sel, setSel] = useState<Selection>({ kind: "form" });
  const [mode, setMode] = useState<"design" | "try">("design");
  const [query, setQuery] = useState("");
  const [drag, setDrag] = useState<{ type?: ReviewBlockType; move?: string } | null>(null);
  const [dropAt, setDropAt] = useState<string | null>(null);
  const original = useMemo(() => JSON.stringify(initial), [initial]);

  const setForm = (next: ReviewForm) => {
    setPast((p) => [...p.slice(-99), JSON.stringify(form)]);
    setFuture([]);
    setFormRaw(next);
  };
  const edit = (fn: (draft: ReviewForm) => void) => {
    const draft = structuredClone(form);
    fn(draft);
    setForm(draft);
  };
  const undo = () => {
    if (!past.length) return;
    setFuture((f) => [JSON.stringify(form), ...f]);
    setFormRaw(JSON.parse(past[past.length - 1]));
    setPast((p) => p.slice(0, -1));
  };
  const redo = () => {
    if (!future.length) return;
    setPast((p) => [...p, JSON.stringify(form)]);
    setFormRaw(JSON.parse(future[0]));
    setFuture((f) => f.slice(1));
  };

  const advice = formAdvice(form);
  const problems = advice.filter((a) => a.bad);

  const locate = (draft: ReviewForm, id: string) => {
    for (const s of draft.sections) {
      const i = s.components.findIndex((c) => c.id === id);
      if (i >= 0) return { section: s, index: i };
    }
    return null;
  };

  const insertBlock = (type: ReviewBlockType, sectionId?: string, index?: number) => {
    const block = newBlock(type);
    edit((d) => {
      let section = d.sections.find((s) => s.id === sectionId);
      if (!section && sel.kind === "block") section = locate(d, sel.id)?.section;
      if (!section && sel.kind === "section") section = d.sections.find((s) => s.id === sel.id);
      if (!section) section = d.sections[d.sections.length - 1];
      if (!section) {
        section = { id: newId("s"), title: "Section", components: [] };
        d.sections.push(section);
      }
      let at = index ?? section.components.length;
      if (index === undefined && sel.kind === "block") {
        const here = section.components.findIndex((c) => c.id === sel.id);
        if (here >= 0) at = here + 1;
      }
      section.components.splice(at, 0, block);
    });
    setSel({ kind: "block", id: block.id });
  };

  const moveBlockTo = (id: string, sectionId: string, index: number) =>
    edit((d) => {
      const from = locate(d, id);
      const to = d.sections.find((s) => s.id === sectionId);
      if (!from || !to) return;
      const [block] = from.section.components.splice(from.index, 1);
      const at = from.section === to && from.index < index ? index - 1 : index;
      to.components.splice(at, 0, block);
    });

  const onDrop = (sectionId: string, index: number) => {
    if (drag?.type) insertBlock(drag.type, sectionId, index);
    else if (drag?.move) moveBlockTo(drag.move, sectionId, index);
    setDrag(null);
    setDropAt(null);
  };

  const save = () => {
    const changed = JSON.stringify(form) !== original;
    const out = structuredClone(form);
    // A changed form is a new version; the record names the version.
    if (initial && changed) out.version = (Number(initial.version) || 1) + 1;
    onSave(out);
  };

  // ---- Preview context (sample data) ----
  const [answers, setAnswers] = useState<Record<string, ReviewAnswer>>({});
  const [tags, setTags] = useState<Set<string>>(new Set());
  const previewCtx: BlockContext = {
    facts: SAMPLE_FACTS,
    clauses: SAMPLE_CLAUSES,
    clauseSources: SAMPLE_CLAUSES.map((c) => c.anchor),
    taggableSteps: [],
    tags,
    toggleTag: (k) =>
      setTags((prev) => {
        const n = new Set(prev);
        if (n.has(k)) n.delete(k);
        else n.add(k);
        return n;
      }),
  };
  const preview = evaluateForm(form, SAMPLE_FACTS, answers, {
    clauseSources: previewCtx.clauseSources,
    highlighted: SAMPLE_CLAUSES,
    judged: new Set(),
  });

  const selectedBlock =
    sel.kind === "block" ? allBlocks(form).find((b) => b.id === sel.id) ?? null : null;
  const selectedSection = sel.kind === "section" ? form.sections.find((s) => s.id === sel.id) ?? null : null;

  return (
    <div className="fixed inset-0 z-[60] flex flex-col bg-zinc-100 dark:bg-zinc-900" role="dialog" aria-label="Review gate builder">
      {/* Top bar */}
      <div className="flex items-center gap-3 border-b border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 px-4 py-2.5">
        <div className="min-w-0">
          <p className="text-sm font-semibold text-zinc-900 dark:text-zinc-50 truncate">Review gate: {form.title || "untitled"}</p>
          <p className="text-[11px] text-zinc-500">
            v{form.version} · {allBlocks(form).length} blocks · {form.layout === "document" ? "form + document" : "form only"}
          </p>
        </div>
        <div className="ml-4 inline-flex rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm p-0.5 text-sm">
          {(["design", "try"] as const).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              aria-pressed={mode === m}
              className={`px-3 py-1 rounded-md ${mode === m ? "bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950" : "text-zinc-600 dark:text-zinc-400"}`}
            >
              {m === "design" ? "Design" : "Try it"}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1">
          <button type="button" onClick={undo} disabled={!past.length} className="p-1.5 rounded text-zinc-600 disabled:opacity-30" aria-label="Undo">
            <Undo2 size={16} />
          </button>
          <button type="button" onClick={redo} disabled={!future.length} className="p-1.5 rounded text-zinc-600 disabled:opacity-30" aria-label="Redo">
            <Redo2 size={16} />
          </button>
        </div>
        <button
          type="button"
          onClick={() => setSel({ kind: "form" })}
          className={`inline-flex items-center gap-1.5 text-sm ${problems.length ? "text-amber-700 dark:text-amber-400" : "text-emerald-700 dark:text-emerald-400"}`}
        >
          {problems.length ? <CircleAlert size={15} /> : <CircleCheck size={15} />}
          {problems.length ? `${problems.length} thing${problems.length === 1 ? "" : "s"} to fix` : "Ready to use"}
        </button>
        <div className="ml-auto flex items-center gap-2">
          {!initial && allBlocks(form).length === 0 ? (
            <button
              type="button"
              onClick={() => setForm(example())}
              className="text-sm px-3 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300"
            >
              Start from the MREL example
            </button>
          ) : null}
          <button type="button" onClick={onClose} className="text-sm px-3 py-1.5 rounded-md text-zinc-600 dark:text-zinc-400">
            Cancel
          </button>
          <button
            type="button"
            onClick={save}
            className="text-sm px-3.5 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950"
          >
            Use this gate
          </button>
        </div>
      </div>

      {mode === "try" ? (
        <div className="flex-1 min-h-0 overflow-auto">
          <div className="mx-auto max-w-2xl p-6">
            <p className="mb-4 rounded-md bg-sky-50 dark:bg-sky-950/30 border border-sky-200 dark:border-sky-900/50 px-3 py-2 text-xs text-sky-900 dark:text-sky-200">
              Preview with sample data. In a real run the reviewer sees the run&apos;s own results
              {form.layout === "document" ? ", with the document pane on the right" : ""}.
            </p>
            <h1 className="text-lg font-semibold text-zinc-900 dark:text-zinc-50">{form.title}</h1>
            {form.intro ? <p className="text-sm text-zinc-600 dark:text-zinc-400 mb-4">{form.intro}</p> : null}
            <GateForm
              form={form}
              ctx={previewCtx}
              answers={answers}
              setAnswer={(id, next) =>
                setAnswers((prev) => {
                  const out = { ...prev };
                  if (next === undefined) delete out[id];
                  else out[id] = next;
                  return out;
                })
              }
              visible={preview.visible}
            />
            <div className="mt-6 rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 p-3">
              <p className="text-xs font-semibold text-zinc-700 dark:text-zinc-300">Before Approve, the reviewer still needs to</p>
              <ul className="mt-1.5 space-y-1 text-sm">
                {preview.needs.length === 0 ? <li className="text-zinc-500">Nothing: Approve is open straight away.</li> : null}
                {preview.needs.map((n, i) => (
                  <li key={i} className={`flex items-center gap-1.5 ${n.done ? "text-zinc-400 line-through" : "text-zinc-800 dark:text-zinc-200"}`}>
                    {n.done ? <CircleCheck size={14} className="text-emerald-600" /> : <CircleAlert size={14} className="text-amber-600" />}
                    {n.text}
                  </li>
                ))}
              </ul>
              <button type="button" onClick={() => setAnswers({})} className="mt-2 text-xs text-zinc-500 underline">
                Clear answers
              </button>
            </div>
          </div>
        </div>
      ) : (
        <div className="flex-1 min-h-0 grid grid-cols-[15rem_1fr_20rem]">
          {/* Library */}
          <div className="overflow-auto border-r border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-3">
            <label className="relative block">
              <Search size={14} className="absolute left-2 top-2.5 text-zinc-400" />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Find a block"
                className={`${field} pl-7`}
              />
            </label>
            {(["show", "ask"] as const).map((kind) => {
              const items = (Object.keys(BLOCKS) as ReviewBlockType[]).filter(
                (t) =>
                  BLOCKS[t].kind === kind &&
                  (!query || `${BLOCKS[t].name} ${BLOCKS[t].blurb}`.toLowerCase().includes(query.toLowerCase())),
              );
              if (!items.length) return null;
              return (
                <div key={kind} className="mt-4">
                  <p className={`text-[11px] font-semibold uppercase tracking-wide ${kind === "show" ? "text-sky-700 dark:text-sky-400" : "text-violet-700 dark:text-violet-400"}`}>
                    {kind === "show" ? "Show evidence" : "Ask the reviewer"}
                  </p>
                  <div className="mt-1.5 space-y-1">
                    {items.map((t) => (
                      <button
                        key={t}
                        type="button"
                        draggable
                        onDragStart={() => setDrag({ type: t })}
                        onDragEnd={() => {
                          setDrag(null);
                          setDropAt(null);
                        }}
                        onClick={() => insertBlock(t)}
                        title={BLOCKS[t].what}
                        className={`w-full text-left rounded-md border px-2.5 py-1.5 transition-colors ${
                          kind === "show"
                            ? "border-sky-100 dark:border-sky-950 hover:border-sky-400 hover:bg-sky-50 dark:hover:bg-sky-950/40"
                            : "border-violet-100 dark:border-violet-950 hover:border-violet-400 hover:bg-violet-50 dark:hover:bg-violet-950/40"
                        }`}
                      >
                        <span className="block text-sm font-medium text-zinc-900 dark:text-zinc-50">{BLOCKS[t].name}</span>
                        <span className="block text-[11px] text-zinc-500">{BLOCKS[t].blurb}</span>
                      </button>
                    ))}
                  </div>
                </div>
              );
            })}
            <p className="mt-4 text-[11px] text-zinc-500 leading-relaxed">
              Click a block to add it after the selected one, or drag it to a place in the form.
            </p>
          </div>

          {/* Canvas */}
          <div className="overflow-auto p-6" onClick={() => setSel({ kind: "form" })}>
            <div className="mx-auto max-w-2xl" onClick={(e) => e.stopPropagation()}>
              <button
                type="button"
                onClick={() => setSel({ kind: "form" })}
                className={`w-full text-left rounded-xl border bg-white dark:bg-zinc-950 p-4 ${sel.kind === "form" ? "border-zinc-900 dark:border-zinc-100" : "border-zinc-200 dark:border-zinc-800"}`}
              >
                <p className="text-lg font-semibold text-zinc-900 dark:text-zinc-50">{form.title || "Untitled gate"}</p>
                <p className="text-sm text-zinc-500">{form.intro || "Add a short instruction in the gate settings."}</p>
                <p className="mt-2 inline-flex items-center gap-1.5 text-[11px] text-zinc-500">
                  {form.layout === "document" ? <FileText size={12} /> : <LayoutList size={12} />}
                  {form.layout === "document"
                    ? `Form beside the document · highlights ${form.document?.labels.length ? form.document.labels.map(niceLabel).join(", ") : "every clause"}`
                    : "Form only"}
                </p>
              </button>

              {form.sections.map((section, si) => (
                <div
                  key={section.id}
                  className={`mt-4 rounded-xl border p-3 ${sel.kind === "section" && sel.id === section.id ? "border-zinc-900 dark:border-zinc-100 bg-white/70 dark:bg-zinc-950/70" : "border-transparent"}`}
                >
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setSel({ kind: "section", id: section.id })}
                      className="flex items-center gap-2 text-left"
                    >
                      <span className="h-5 w-5 rounded-full bg-brand-600 dark:bg-brand-300 text-white dark:text-zinc-950 grid place-items-center text-[10px]">
                        {si + 1}
                      </span>
                      <span className="text-xs font-semibold uppercase tracking-wide text-zinc-600 dark:text-zinc-400">{section.title || "Untitled section"}</span>
                    </button>
                    {sel.kind === "section" && sel.id === section.id ? (
                      <span className="ml-auto flex gap-1">
                        <IconBtn label="Move section up" disabled={si === 0} onClick={() => edit((d) => { const [s] = d.sections.splice(si, 1); d.sections.splice(si - 1, 0, s); })}>
                          <ArrowUp size={14} />
                        </IconBtn>
                        <IconBtn label="Move section down" disabled={si === form.sections.length - 1} onClick={() => edit((d) => { const [s] = d.sections.splice(si, 1); d.sections.splice(si + 1, 0, s); })}>
                          <ArrowDown size={14} />
                        </IconBtn>
                        <IconBtn label="Delete section" onClick={() => { edit((d) => { d.sections.splice(si, 1); }); setSel({ kind: "form" }); }}>
                          <Trash2 size={14} />
                        </IconBtn>
                      </span>
                    ) : null}
                  </div>
                  <div className="mt-1">
                    {section.components.map((b, bi) => (
                      <div key={b.id}>
                        <DropZone
                          active={!!drag}
                          over={dropAt === `${section.id}:${bi}`}
                          onOver={() => setDropAt(`${section.id}:${bi}`)}
                          onDrop={() => onDrop(section.id, bi)}
                        />
                        <CanvasBlock
                          block={b}
                          form={form}
                          ctx={previewCtx}
                          selected={sel.kind === "block" && sel.id === b.id}
                          visibleNow={preview.visible.has(b.id)}
                          onSelect={() => setSel({ kind: "block", id: b.id })}
                          onDragStart={() => setDrag({ move: b.id })}
                          onDragEnd={() => {
                            setDrag(null);
                            setDropAt(null);
                          }}
                          onMove={(dir) =>
                            edit((d) => {
                              const loc = locate(d, b.id)!;
                              const to = loc.index + dir;
                              if (to < 0 || to >= loc.section.components.length) return;
                              const [x] = loc.section.components.splice(loc.index, 1);
                              loc.section.components.splice(to, 0, x);
                            })
                          }
                          onDuplicate={() => {
                            const copy = { ...structuredClone(b), id: newId(b.type) };
                            edit((d) => {
                              const loc = locate(d, b.id)!;
                              loc.section.components.splice(loc.index + 1, 0, copy);
                            });
                            setSel({ kind: "block", id: copy.id });
                          }}
                          onDelete={() => {
                            edit((d) => {
                              const loc = locate(d, b.id)!;
                              loc.section.components.splice(loc.index, 1);
                            });
                            setSel({ kind: "section", id: section.id });
                          }}
                        />
                      </div>
                    ))}
                    {section.components.length === 0 ? (
                      <div
                        onDragOver={(e) => {
                          e.preventDefault();
                          setDropAt(`${section.id}:0`);
                        }}
                        onDrop={() => onDrop(section.id, 0)}
                        className={`mt-1 rounded-lg border-2 border-dashed p-5 text-center text-sm ${dropAt === `${section.id}:0` ? "border-violet-500 bg-violet-50 dark:bg-violet-950/30" : "border-zinc-300 dark:border-zinc-700 text-zinc-500"}`}
                      >
                        Drag a block here, or select this section and click a block.
                      </div>
                    ) : (
                      <DropZone
                        active={!!drag}
                        over={dropAt === `${section.id}:${section.components.length}`}
                        onOver={() => setDropAt(`${section.id}:${section.components.length}`)}
                        onDrop={() => onDrop(section.id, section.components.length)}
                      />
                    )}
                  </div>
                </div>
              ))}
              <button
                type="button"
                onClick={() => {
                  const id = newId("s");
                  edit((d) => {
                    d.sections.push({ id, title: "New section", components: [] });
                  });
                  setSel({ kind: "section", id });
                }}
                className="mt-4 w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-dashed border-zinc-300 dark:border-zinc-700 py-2.5 text-sm text-zinc-600 dark:text-zinc-400 hover:border-zinc-500"
              >
                <Plus size={15} /> Add a section
              </button>
            </div>
          </div>

          {/* Settings */}
          <div className="overflow-auto border-l border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-4">
            {selectedBlock ? (
              <BlockSettings
                key={selectedBlock.id}
                block={selectedBlock}
                form={form}
                onChange={(patch) =>
                  edit((d) => {
                    const loc = locate(d, selectedBlock.id);
                    if (loc) loc.section.components[loc.index] = { ...loc.section.components[loc.index], ...patch };
                  })
                }
              />
            ) : selectedSection ? (
              <div className="space-y-3">
                <p className="text-sm font-semibold text-zinc-900 dark:text-zinc-50">Section</p>
                <label className="block">
                  <span className={small}>Title</span>
                  <input
                    className={`${field} mt-1`}
                    value={selectedSection.title}
                    onChange={(e) =>
                      edit((d) => {
                        const s = d.sections.find((x) => x.id === selectedSection.id);
                        if (s) s.title = e.target.value;
                      })
                    }
                  />
                </label>
                <p className="text-xs text-zinc-500">
                  Sections group blocks under a numbered heading. Click a block in the library to add it here.
                </p>
              </div>
            ) : (
              <GateSettings form={form} edit={edit} advice={advice} />
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function IconBtn({ label, onClick, disabled, children }: { label: string; onClick: () => void; disabled?: boolean; children: React.ReactNode }) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={(e) => {
        e.stopPropagation();
        onClick();
      }}
      className="p-1 rounded text-zinc-600 dark:text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-30"
    >
      {children}
    </button>
  );
}

function DropZone({ active, over, onOver, onDrop }: { active: boolean; over: boolean; onOver: () => void; onDrop: () => void }) {
  return (
    <div
      onDragOver={(e) => {
        if (!active) return;
        e.preventDefault();
        onOver();
      }}
      onDrop={onDrop}
      className={`transition-all ${active ? "h-3" : "h-1.5"} ${over ? "h-8 my-1 rounded-md border-2 border-dashed border-violet-500 bg-violet-50 dark:bg-violet-950/30" : ""}`}
    />
  );
}

function CanvasBlock({
  block,
  form,
  ctx,
  selected,
  visibleNow,
  onSelect,
  onDragStart,
  onDragEnd,
  onMove,
  onDuplicate,
  onDelete,
}: {
  block: ReviewBlock;
  form: ReviewForm;
  ctx: BlockContext;
  selected: boolean;
  visibleNow: boolean;
  onSelect: () => void;
  onDragStart: () => void;
  onDragEnd: () => void;
  onMove: (dir: -1 | 1) => void;
  onDuplicate: () => void;
  onDelete: () => void;
}) {
  const spec = BLOCKS[block.type];
  const ask = spec.kind === "ask";
  return (
    <div
      draggable
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      onClick={onSelect}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === "Enter") onSelect();
      }}
      aria-label={`${spec.name}: ${block.label}`}
      className={`group relative rounded-lg border bg-white dark:bg-zinc-950 p-3 border-l-[3px] cursor-pointer ${ask ? "border-l-violet-500" : "border-l-sky-500"} ${
        selected ? "border-zinc-900 dark:border-zinc-100 shadow-sm" : "border-zinc-200 dark:border-zinc-800 hover:border-zinc-400"
      } ${block.showIf?.source && !visibleNow ? "opacity-60" : ""}`}
    >
      <div className="mb-2 flex flex-wrap items-center gap-1.5">
        <span className={`text-[10px] font-medium px-1.5 py-0.5 rounded ${ask ? "bg-violet-50 text-violet-700 dark:bg-violet-950/40 dark:text-violet-300" : "bg-sky-50 text-sky-700 dark:bg-sky-950/40 dark:text-sky-300"}`}>
          {spec.name}
        </span>
        {block.showIf?.source ? (
          <span className="inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300" title={visibleNow ? "Shown for the sample run" : "Hidden for the sample run"}>
            <Eye size={11} /> Only when {conditionText(block.showIf, form)}
          </span>
        ) : null}
        {selected ? (
          <span className="ml-auto flex gap-0.5">
            <IconBtn label="Move up" onClick={() => onMove(-1)}>
              <ArrowUp size={14} />
            </IconBtn>
            <IconBtn label="Move down" onClick={() => onMove(1)}>
              <ArrowDown size={14} />
            </IconBtn>
            <IconBtn label="Duplicate" onClick={onDuplicate}>
              <Copy size={14} />
            </IconBtn>
            <IconBtn label="Remove block" onClick={onDelete}>
              <Trash2 size={14} />
            </IconBtn>
          </span>
        ) : null}
      </div>
      <div inert className="pointer-events-none">
        <BlockView block={block} ctx={ctx} answer={undefined} setAnswer={() => undefined} />
      </div>
    </div>
  );
}

function ConditionEditor({
  value,
  onChange,
  form,
  beforeId,
  emptyText,
}: {
  value: GateCondition | null | undefined;
  onChange: (next: GateCondition | null) => void;
  form: ReviewForm;
  beforeId?: string;
  emptyText: string;
}) {
  const blocks = allBlocks(form);
  const limit = beforeId ? blocks.findIndex((b) => b.id === beforeId) : blocks.length;
  const questions = blocks.filter((b, i) => isAsk(b) && i < limit && b.type !== "tags");
  const source = value?.source ?? "";
  const op = OPERATORS.find((o) => o.op === value?.op) ?? OPERATORS[0];
  const known = source === "" || questions.some((q) => `answer:${q.id}` === source) || RUN_FIELDS.some((f) => `run:${f.path}` === source);
  const target = source.startsWith("answer:") ? blocks.find((b) => `answer:${b.id}` === source) : null;
  const valueChoices =
    target?.type === "yesno" ? ["yes", "no"] : target?.type === "override" || target?.type === "choice" ? lines(target.options) : null;
  return (
    <div className="space-y-1.5">
      <select
        className={field}
        value={known ? source : "__custom"}
        onChange={(e) => {
          const v = e.target.value;
          if (!v) return onChange(null);
          if (v === "__custom") return onChange({ source: "run:", op: value?.op ?? "equals", value: value?.value ?? "" });
          const isYesNo = blocks.find((b) => `answer:${b.id}` === v)?.type === "yesno";
          onChange({ source: v, op: isYesNo ? "equals" : value?.op ?? "exists", value: isYesNo ? "no" : value?.value ?? "" });
        }}
      >
        <option value="">{emptyText}</option>
        {questions.length ? (
          <optgroup label="An earlier answer">
            {questions.map((q) => (
              <option key={q.id} value={`answer:${q.id}`}>
                {q.label || q.id}
              </option>
            ))}
          </optgroup>
        ) : null}
        <optgroup label="A result of the run">
          {RUN_FIELDS.map((f) => (
            <option key={f.path} value={`run:${f.path}`}>
              {f.label}
            </option>
          ))}
          <option value="__custom">Another value (type its name)…</option>
        </optgroup>
      </select>
      {source ? (
        <>
          {!known || source === "run:" ? (
            <input
              className={`${field} font-mono text-xs`}
              placeholder="e.g. mrel_decision or validation_result.score"
              value={source.slice(4)}
              onChange={(e) => onChange({ ...value!, source: `run:${e.target.value.trim()}` })}
            />
          ) : null}
          <div className="flex gap-1.5">
            <select
              className={`${field} w-auto`}
              value={op.op}
              onChange={(e) => onChange({ ...value!, op: e.target.value as GateOperator })}
            >
              {OPERATORS.map((o) => (
                <option key={o.op} value={o.op}>
                  {o.words}
                </option>
              ))}
            </select>
            {op.needsValue ? (
              valueChoices?.length ? (
                <select className={field} value={value?.value ?? ""} onChange={(e) => onChange({ ...value!, value: e.target.value })}>
                  <option value="">Choose…</option>
                  {valueChoices.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  className={field}
                  value={value?.value ?? ""}
                  placeholder={op.op === "gte" || op.op === "lt" ? "0.8 = 80%" : "value"}
                  onChange={(e) => onChange({ ...value!, value: e.target.value })}
                />
              )
            ) : null}
          </div>
        </>
      ) : null}
    </div>
  );
}

function lines(v: unknown) {
  return String(v ?? "")
    .split("\n")
    .map((x) => x.trim())
    .filter(Boolean);
}

function Setting({ s, block, onChange }: { s: BlockSetting; block: ReviewBlock; onChange: (patch: Partial<ReviewBlock>) => void }) {
  const v = (block as Record<string, unknown>)[s.key];
  switch (s.kind) {
    case "lines":
    case "area":
      return (
        <label className="block">
          <span className={small}>{s.label}</span>
          <textarea className={`${field} mt-1 min-h-20`} value={String(v ?? "")} onChange={(e) => onChange({ [s.key]: e.target.value })} />
        </label>
      );
    case "text":
      return (
        <label className="block">
          <span className={small}>{s.label}</span>
          <input className={`${field} mt-1`} value={String(v ?? "")} onChange={(e) => onChange({ [s.key]: e.target.value })} />
        </label>
      );
    case "number":
      return (
        <label className="block">
          <span className={small}>{s.label}</span>
          <input type="number" min={0} className={`${field} mt-1`} value={Number(v ?? 0)} onChange={(e) => onChange({ [s.key]: Number(e.target.value) })} />
        </label>
      );
    case "percent":
      return (
        <label className="block">
          <span className={small}>
            {s.label}: {Math.round(Number(v ?? 0) * 100)}%
          </span>
          <input type="range" min={0} max={100} className="mt-1 w-full accent-violet-600" value={Math.round(Number(v ?? 0) * 100)} onChange={(e) => onChange({ [s.key]: Number(e.target.value) / 100 })} />
        </label>
      );
    case "bool":
      return (
        <label className="flex items-center gap-2 text-sm text-zinc-800 dark:text-zinc-200">
          <input type="checkbox" className="accent-violet-600" checked={!!v} onChange={(e) => onChange({ [s.key]: e.target.checked })} />
          {s.label}
        </label>
      );
    case "reasonOn":
      return (
        <label className="block">
          <span className={small}>{s.label}</span>
          <select className={`${field} mt-1`} value={String(v ?? "no")} onChange={(e) => onChange({ reasonOn: e.target.value as ReviewBlock["reasonOn"] })}>
            <option value="no">No</option>
            <option value="yes">Yes</option>
            <option value="never">Never</option>
          </select>
        </label>
      );
    case "field":
      return (
        <label className="block">
          <span className={small}>{s.label}</span>
          <input list="gate-run-fields" className={`${field} mt-1 font-mono text-xs`} value={String(v ?? "")} placeholder="e.g. ai_confidence or mrel_decision" onChange={(e) => onChange({ field: e.target.value.trim() })} />
          <datalist id="gate-run-fields">
            {RUN_FIELDS.map((f) => (
              <option key={f.path} value={f.path}>
                {f.label}
              </option>
            ))}
            <option value="mrel_decision">Classifier output slot (MREL template)</option>
          </datalist>
          <span className="text-[11px] text-zinc-500">The name of a value a step writes, such as an AI step&apos;s output slot.</span>
        </label>
      );
    case "labels":
      return (
        <div>
          <span className={small}>{s.label}</span>
          <LabelChips value={block.types ?? []} onChange={(types) => onChange({ types })} />
        </div>
      );
  }
}

function LabelChips({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const [extra, setExtra] = useState("");
  const all = [...new Set([...CLAUSE_LABELS, ...value])];
  return (
    <div className="mt-1">
      <div className="flex flex-wrap gap-1.5">
        {all.map((l) => {
          const on = value.includes(l);
          return (
            <button
              key={l}
              type="button"
              aria-pressed={on}
              onClick={() => onChange(on ? value.filter((x) => x !== l) : [...value, l])}
              className={`inline-flex items-center gap-1 text-xs px-2 py-0.5 rounded-full border ${on ? "text-white" : "text-zinc-700 dark:text-zinc-300 border-zinc-300 dark:border-zinc-700"}`}
              style={on ? { background: labelColour(l), borderColor: labelColour(l) } : undefined}
            >
              {!on ? <span className="h-2 w-2 rounded-full" style={{ background: labelColour(l) }} /> : null}
              {niceLabel(l)}
            </button>
          );
        })}
      </div>
      <div className="mt-1.5 flex gap-1.5">
        <input className={`${field} text-xs`} value={extra} onChange={(e) => setExtra(e.target.value)} placeholder="Another label" />
        <button
          type="button"
          disabled={!extra.trim()}
          onClick={() => {
            onChange([...new Set([...value, extra.trim()])]);
            setExtra("");
          }}
          className="text-xs px-2 rounded-md border border-zinc-300 dark:border-zinc-700 disabled:opacity-40"
        >
          Add
        </button>
      </div>
    </div>
  );
}

function BlockSettings({ block, form, onChange }: { block: ReviewBlock; form: ReviewForm; onChange: (patch: Partial<ReviewBlock>) => void }) {
  const spec = BLOCKS[block.type];
  const ask = spec.kind === "ask";
  return (
    <div className="space-y-4">
      <div>
        <p className={`text-[11px] font-semibold uppercase tracking-wide ${ask ? "text-violet-700 dark:text-violet-400" : "text-sky-700 dark:text-sky-400"}`}>
          {ask ? "Ask the reviewer" : "Show evidence"}
        </p>
        <p className="text-sm font-semibold text-zinc-900 dark:text-zinc-50">{spec.name}</p>
        <p className="mt-1 text-xs text-zinc-600 dark:text-zinc-400 leading-relaxed">{spec.what}</p>
      </div>
      <label className="block">
        <span className={small}>{ask ? "Question" : "Heading"}</span>
        <input className={`${field} mt-1`} value={block.label} onChange={(e) => onChange({ label: e.target.value })} />
      </label>
      {block.type !== "instruction" ? (
        <label className="block">
          <span className={small}>Help text (optional)</span>
          <input className={`${field} mt-1`} value={block.help ?? ""} onChange={(e) => onChange({ help: e.target.value || undefined })} />
        </label>
      ) : null}
      {ask && block.type !== "override" ? (
        <label className="flex items-center gap-2 text-sm text-zinc-800 dark:text-zinc-200">
          <input type="checkbox" className="accent-violet-600" checked={!!block.required} onChange={(e) => onChange({ required: e.target.checked })} />
          Required before Approve
        </label>
      ) : null}
      {spec.settings.map((s) => (
        <Setting key={s.key} s={s} block={block} onChange={onChange} />
      ))}
      <div className="border-t border-zinc-200 dark:border-zinc-800 pt-3">
        <p className={small}>Show this block</p>
        <div className="mt-1">
          <ConditionEditor
            value={block.showIf}
            onChange={(c) => onChange({ showIf: c })}
            form={form}
            beforeId={block.id}
            emptyText="Always"
          />
        </div>
        {block.showIf?.source ? (
          <p className="mt-1.5 text-[11px] text-zinc-500">
            Only when {conditionText(block.showIf, form)}. When hidden, its answer is not asked and not recorded.
          </p>
        ) : null}
      </div>
    </div>
  );
}

function GateSettings({
  form,
  edit,
  advice,
}: {
  form: ReviewForm;
  edit: (fn: (d: ReviewForm) => void) => void;
  advice: { bad: boolean; text: string }[];
}) {
  const doc = form.document ?? { labels: [], allowRelabel: true, allowAdd: true, requireAll: true };
  const setDoc = (patch: Partial<typeof doc>) =>
    edit((d) => {
      d.document = { ...doc, ...patch };
    });
  return (
    <div className="space-y-4">
      <p className="text-sm font-semibold text-zinc-900 dark:text-zinc-50">Gate settings</p>
      <ul className="space-y-1">
        {advice.map((a, i) => (
          <li key={i} className={`flex gap-1.5 text-xs ${a.bad ? "text-amber-800 dark:text-amber-300" : "text-emerald-700 dark:text-emerald-400"}`}>
            {a.bad ? <CircleAlert size={13} className="shrink-0 mt-0.5" /> : <CircleCheck size={13} className="shrink-0 mt-0.5" />}
            {a.text}
          </li>
        ))}
      </ul>
      <label className="block">
        <span className={small}>Title</span>
        <input className={`${field} mt-1`} value={form.title} onChange={(e) => edit((d) => void (d.title = e.target.value))} />
      </label>
      <label className="block">
        <span className={small}>Instruction at the top</span>
        <textarea className={`${field} mt-1 min-h-14`} value={form.intro ?? ""} onChange={(e) => edit((d) => void (d.intro = e.target.value))} />
      </label>

      <div>
        <span className={small}>Layout</span>
        <div className="mt-1 grid grid-cols-2 gap-2">
          {(
            [
              ["form", "Form only", "Questions and evidence in one column.", LayoutList],
              ["document", "Form + document", "The document beside the form, with clauses highlighted.", FileText],
            ] as const
          ).map(([value, name, text, Icon]) => (
            <button
              key={value}
              type="button"
              aria-pressed={form.layout === value}
              onClick={() =>
                edit((d) => {
                  d.layout = value;
                  if (value === "document" && !d.document) d.document = { ...doc };
                })
              }
              className={`text-left rounded-lg border p-2.5 ${form.layout === value ? "border-zinc-900 dark:border-zinc-100 bg-zinc-50 dark:bg-zinc-900" : "border-zinc-200 dark:border-zinc-800"}`}
            >
              <Icon size={16} className="text-zinc-600 dark:text-zinc-400" />
              <span className="mt-1 block text-sm font-medium text-zinc-900 dark:text-zinc-50">{name}</span>
              <span className="block text-[11px] text-zinc-500 leading-snug">{text}</span>
            </button>
          ))}
        </div>
      </div>

      {form.layout === "document" ? (
        <div className="space-y-2.5 rounded-lg border border-sky-200 dark:border-sky-900/50 bg-sky-50/60 dark:bg-sky-950/20 p-3">
          <p className="text-xs font-semibold text-sky-900 dark:text-sky-200">Document pane</p>
          <div>
            <span className="text-[11px] text-zinc-600 dark:text-zinc-400">Highlight clauses with these labels (none = all)</span>
            <LabelChips value={doc.labels} onChange={(labels) => setDoc({ labels })} />
          </div>
          {(
            [
              ["requireAll", "The reviewer must judge every highlighted clause"],
              ["allowRelabel", "The reviewer may change a clause's label"],
              ["allowAdd", "The reviewer may add a clause the model missed"],
            ] as const
          ).map(([key, text]) => (
            <label key={key} className="flex items-start gap-2 text-sm text-zinc-800 dark:text-zinc-200">
              <input type="checkbox" className="mt-0.5 accent-sky-600" checked={!!doc[key]} onChange={(e) => setDoc({ [key]: e.target.checked })} />
              {text}
            </label>
          ))}
          <p className="text-[11px] text-zinc-500 leading-snug">
            The pane shows the run&apos;s own text, and only when its hash matches what the run read.
          </p>
        </div>
      ) : null}

      <div>
        <span className={small}>Approve only when</span>
        <p className="text-[11px] text-zinc-500">Extra rules the server checks before it accepts Approve.</p>
        <div className="mt-1.5 space-y-2">
          {form.approveWhen.map((r, i) => (
            <div key={i} className="rounded-md border border-zinc-200 dark:border-zinc-800 p-2">
              <ConditionEditor
                value={r}
                form={form}
                emptyText="(remove this rule)"
                onChange={(c) =>
                  edit((d) => {
                    if (c) d.approveWhen[i] = c;
                    else d.approveWhen.splice(i, 1);
                  })
                }
              />
            </div>
          ))}
          <button
            type="button"
            onClick={() => edit((d) => void d.approveWhen.push({ source: "run:ai_confidence", op: "gte", value: "0.5" }))}
            className="inline-flex items-center gap-1 text-xs text-zinc-700 dark:text-zinc-300"
          >
            <Plus size={13} /> Add a rule
          </button>
        </div>
      </div>
      <p className="text-[11px] text-zinc-500 border-t border-zinc-200 dark:border-zinc-800 pt-3">
        The gate is saved in this Human Review node. Each run keeps the version it ran with, and the record stores the
        form&apos;s hash.
      </p>
    </div>
  );
}
