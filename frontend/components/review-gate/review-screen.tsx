"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { CircleCheck, CircleDashed, ShieldCheck, TriangleAlert } from "lucide-react";

import { api, ApiError, type ReviewAnswer, type ReviewClause, type ReviewContext, type ReviewForm } from "@/lib/api";
import { BLOCKS, evaluateForm, isAsk } from "@/lib/review-gate";
import type { TaggableStep } from "@/components/review-panel";
import { BlockView, type BlockContext } from "@/components/review-gate/blocks";
import { DocumentPane, type AddedDraft, type Judgement } from "@/components/review-gate/document-pane";

/** The gate's sections and blocks, as the reviewer (or a preview) sees them. */
export function GateForm({
  form,
  ctx,
  answers,
  setAnswer,
  visible,
  disabled,
  highlightIds,
}: {
  form: ReviewForm;
  ctx: BlockContext;
  answers: Record<string, ReviewAnswer>;
  setAnswer: (id: string, next: ReviewAnswer | undefined) => void;
  visible: Set<string>;
  disabled?: boolean;
  highlightIds?: Set<string>;
}) {
  return (
    <div className="space-y-5">
      {form.sections.map((section, si) => {
        const blocks = section.components.filter((b) => visible.has(b.id));
        if (!blocks.length) return null;
        return (
          <section key={section.id}>
            <h2 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-zinc-500">
              <span className="h-5 w-5 rounded-full bg-brand-600 dark:bg-brand-300 text-white dark:text-zinc-950 grid place-items-center text-[10px]">
                {si + 1}
              </span>
              {section.title}
            </h2>
            <div className="mt-2 space-y-2.5">
              {blocks.map((b) => (
                <div
                  key={b.id}
                  id={`block-${b.id}`}
                  className={`rounded-lg border bg-white dark:bg-zinc-950 p-3.5 border-l-[3px] ${
                    highlightIds?.has(b.id)
                      ? "border-amber-400 ring-2 ring-amber-300/60"
                      : "border-zinc-200 dark:border-zinc-800"
                  } ${BLOCKS[b.type]?.kind === "ask" ? "border-l-violet-500" : "border-l-sky-500"}`}
                >
                  <BlockView
                    block={b}
                    ctx={ctx}
                    answer={answers[b.id]}
                    setAnswer={(next) => setAnswer(b.id, next)}
                    disabled={disabled}
                  />
                </div>
              ))}
            </div>
          </section>
        );
      })}
    </div>
  );
}

function errorItems(err: unknown): string[] {
  if (err instanceof ApiError && err.detail && typeof err.detail === "object") {
    const d = err.detail as { message?: string; missing?: string[]; problems?: string[] };
    return [...(d.missing ?? []), ...(d.problems ?? [])];
  }
  return [];
}

/**
 * The reviewer's screen for a Human Review node with a review gate.
 * The form on the left, the document on the right (when the builder
 * chose that layout), and one sign-off bar that says what is still
 * needed. The server checks everything again on Approve.
 */
export function ReviewScreen({
  context,
  taggableSteps,
  pendingNodeCount,
}: {
  context: ReviewContext;
  taggableSteps: TaggableStep[];
  pendingNodeCount: number;
}) {
  const form = context.form!;
  const router = useRouter();
  const [answers, setAnswers] = useState<Record<string, ReviewAnswer>>({});
  const [tags, setTags] = useState<Set<string>>(new Set());
  const [judgements, setJudgements] = useState<Map<number, Judgement>>(new Map());
  const [added, setAdded] = useState<AddedDraft[]>([]);
  const [focus, setFocus] = useState<{ clause: ReviewClause; nonce: number } | null>(null);
  const [reviewer, setReviewer] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<"approved" | "rejected" | null>(null);
  const [error, setError] = useState<{ message: string; items: string[] } | null>(null);
  const [showNeeds, setShowNeeds] = useState(false);
  const [confirmReject, setConfirmReject] = useState(false);

  const docMode = form.layout === "document";
  const highlighted = useMemo(() => context.clauses.filter((c) => c.highlighted), [context.clauses]);
  const docLabels = useMemo(
    () => [...new Set([...(form.document?.labels ?? []), ...context.labels])],
    [form.document?.labels, context.labels],
  );

  // The tags block is answered by the failure tags the reviewer sets.
  const effective = useMemo(() => {
    const out = { ...answers };
    for (const s of form.sections) {
      for (const b of s.components) {
        if (b.type === "tags") {
          if (tags.size) out[b.id] = { answer: [...tags] };
          else delete out[b.id];
        }
      }
    }
    return out;
  }, [answers, tags, form.sections]);

  const { visible, needs } = evaluateForm(form, context.facts, effective, {
    clauseSources: context.clauseSources,
    highlighted,
    judged: new Set(judgements.keys()),
  });
  const left = needs.filter((n) => !n.done);
  const leftBlocks = new Set(left.map((n) => n.blockId).filter(Boolean) as string[]);

  const ctx: BlockContext = {
    facts: context.facts,
    clauses: context.clauses,
    clauseSources: context.clauseSources,
    taggableSteps,
    tags,
    toggleTag: (key) =>
      setTags((prev) => {
        const next = new Set(prev);
        if (next.has(key)) next.delete(key);
        else next.add(key);
        return next;
      }),
    onShowClause: docMode ? (c) => setFocus({ clause: c, nonce: Date.now() }) : undefined,
  };

  const who = reviewer.trim();
  const sameAsInitiator = !!context.initiator && who.toLowerCase() === context.initiator.trim().toLowerCase();

  const submit = async (decision: "approved" | "rejected") => {
    if (!who) {
      setError({ message: "Enter your name. The decision is recorded against it.", items: [] });
      return;
    }
    if (sameAsInitiator) {
      setError({ message: `${context.initiator} started this run, so another person must review it.`, items: [] });
      return;
    }
    setError(null);
    setBusy(decision);
    // Only answers to questions that are shown now go to the server.
    const responses: Record<string, ReviewAnswer> = {};
    for (const [id, a] of Object.entries(answers)) {
      const block = form.sections.flatMap((s) => s.components).find((b) => b.id === id);
      if (!block || !isAsk(block) || block.type === "tags" || !visible.has(id)) continue;
      if (a.answer === null || a.answer === undefined || a.answer === "") continue;
      responses[id] = a;
    }
    try {
      await api.reviewRun(context.runId, {
        decision,
        reviewer: who,
        note: note.trim(),
        failureTags: [...tags].map((k) => {
          const [nodeId, modeId] = k.split("::");
          return { nodeId, modeId };
        }),
        responses,
        clauseJudgements: [...judgements.entries()].map(([index, j]) => ({ index, ...j })),
        addedClauses: added.map(({ filename, start, end, label }) => ({ filename, start, end, label })),
      });
      router.push(`/runs/${context.runId}`);
      router.refresh();
    } catch (err) {
      setError({
        message: err instanceof Error ? err.message : "Could not record the decision.",
        items: errorItems(err),
      });
      setBusy(null);
    }
  };

  const gate = (
    <GateForm
      form={form}
      ctx={ctx}
      answers={answers}
      setAnswer={(id, next) =>
        setAnswers((prev) => {
          const out = { ...prev };
          if (next === undefined) delete out[id];
          else out[id] = next;
          return out;
        })
      }
      visible={visible}
      disabled={busy !== null}
      highlightIds={showNeeds ? leftBlocks : undefined}
    />
  );

  return (
    <div className="flex h-[calc(100vh-0px)] flex-col bg-zinc-50 dark:bg-zinc-900">
      <header className="border-b border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 px-6 py-3.5">
        <div className="flex flex-wrap items-start gap-3">
          <span className="mt-0.5 h-8 w-8 rounded-lg bg-amber-100 dark:bg-amber-900/40 text-amber-700 dark:text-amber-300 grid place-items-center">
            <ShieldCheck size={17} />
          </span>
          <div className="min-w-0 flex-1">
            <h1 className="text-lg font-semibold tracking-tight text-zinc-900 dark:text-zinc-50">{form.title || "Review"}</h1>
            <p className="text-sm text-zinc-600 dark:text-zinc-400">
              {form.intro ? `${form.intro} ` : ""}Run{" "}
              <Link href={`/runs/${context.runId}`} className="font-mono underline decoration-zinc-300">
                {context.runId}
              </Link>
              , parked at {context.nodeLabel}
              {context.initiator ? `, started by ${context.initiator}` : ""}.{" "}
              {pendingNodeCount > 0
                ? `${pendingNodeCount} more step${pendingNodeCount === 1 ? " runs" : "s run"} only if you approve.`
                : ""}
            </p>
          </div>
          <span className="text-[11px] text-zinc-500 font-mono" title={`Form sha256 ${context.formHash}`}>
            form {form.id} v{form.version}
          </span>
        </div>
        {context.formProblems.length ? (
          <div className="mt-2 rounded-md border border-red-300 bg-red-50 dark:bg-red-950/30 p-2 text-sm text-red-800 dark:text-red-200">
            This review form cannot be used: {context.formProblems.join(" ")} Ask the workflow&apos;s builder to fix it.
          </div>
        ) : null}
      </header>

      <div className={`flex-1 min-h-0 ${docMode ? "grid grid-cols-1 lg:grid-cols-[minmax(22rem,28rem)_1fr]" : "overflow-auto"}`}>
        <div className={`${docMode ? "overflow-auto border-r border-zinc-200 dark:border-zinc-800" : "mx-auto max-w-2xl"} p-5`}>
          {gate}
        </div>
        {docMode ? (
          <div className="min-h-0 p-4">
            {context.documents.length ? (
              <DocumentPane
                runId={context.runId}
                documents={context.documents}
                clauses={highlighted}
                focus={focus}
                labels={docLabels}
                allowRelabel={!!form.document?.allowRelabel}
                allowAdd={!!form.document?.allowAdd}
                judgements={judgements}
                setJudgement={(index, j) =>
                  setJudgements((prev) => {
                    const next = new Map(prev);
                    if (j) next.set(index, j);
                    else next.delete(index);
                    return next;
                  })
                }
                added={added}
                setAdded={setAdded}
                disabled={busy !== null}
              />
            ) : (
              <p className="text-sm text-zinc-500">No Document Handler read a document in this run, so there is nothing to show.</p>
            )}
          </div>
        ) : null}
      </div>

      <footer className="relative border-t border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 px-6 py-3">
        {showNeeds && left.length ? (
          <div className="absolute bottom-full left-6 mb-2 w-[26rem] max-w-[calc(100vw-3rem)] rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 shadow-lg p-3">
            <p className="text-xs font-semibold text-zinc-700 dark:text-zinc-300">Still needed before Approve</p>
            <ul className="mt-1.5 space-y-1">
              {needs.map((n, i) => (
                <li key={i} className="flex items-start gap-1.5 text-sm">
                  {n.done ? (
                    <CircleCheck size={15} className="mt-0.5 shrink-0 text-emerald-600" />
                  ) : (
                    <CircleDashed size={15} className="mt-0.5 shrink-0 text-amber-600" />
                  )}
                  {n.blockId && !n.done ? (
                    <button
                      type="button"
                      className="text-left text-zinc-800 dark:text-zinc-200 hover:underline"
                      onClick={() =>
                        document.getElementById(`block-${n.blockId}`)?.scrollIntoView({ block: "center", behavior: "smooth" })
                      }
                    >
                      {n.text}
                    </button>
                  ) : (
                    <span className={n.done ? "text-zinc-500 line-through" : "text-zinc-800 dark:text-zinc-200"}>{n.text}</span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {error ? (
          <div className="mb-2 rounded-md border border-red-300 dark:border-red-900/60 bg-red-50 dark:bg-red-950/30 p-2 text-sm text-red-800 dark:text-red-200">
            {error.message}
            {error.items.length ? (
              <ul className="mt-1 list-disc pl-5">
                {error.items.map((t, i) => (
                  <li key={i}>{t}</li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
        <div className="flex flex-wrap items-center gap-3">
          <input
            value={reviewer}
            onChange={(e) => setReviewer(e.target.value)}
            placeholder="Your name"
            aria-label="Reviewer"
            disabled={busy !== null}
            className={`w-40 rounded-md border px-2.5 py-1.5 text-sm bg-white dark:bg-zinc-950 ${
              sameAsInitiator ? "border-red-400" : "border-zinc-300 dark:border-zinc-700"
            }`}
          />
          <input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Note for the record (optional)"
            aria-label="Note"
            disabled={busy !== null}
            className="min-w-0 flex-1 rounded-md border border-zinc-300 dark:border-zinc-700 px-2.5 py-1.5 text-sm bg-white dark:bg-zinc-950"
          />
          <button
            type="button"
            onClick={() => setShowNeeds(!showNeeds)}
            className={`inline-flex items-center gap-1.5 text-sm ${left.length ? "text-amber-700 dark:text-amber-400" : "text-emerald-700 dark:text-emerald-400"}`}
          >
            {left.length ? <TriangleAlert size={15} /> : <CircleCheck size={15} />}
            {left.length ? `${left.length} thing${left.length === 1 ? "" : "s"} left` : "Ready to approve"}
          </button>
          {confirmReject ? (
            <span className="inline-flex items-center gap-2 text-sm text-red-800 dark:text-red-300">
              Reject and stop the run?
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => submit("rejected")}
                className="px-3 py-1.5 rounded-md bg-red-600 text-white disabled:opacity-50"
              >
                {busy === "rejected" ? "Rejecting…" : "Yes, reject"}
              </button>
              <button type="button" onClick={() => setConfirmReject(false)} className="text-zinc-600 dark:text-zinc-400">
                Cancel
              </button>
            </span>
          ) : (
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => setConfirmReject(true)}
              className="text-sm px-3 py-1.5 rounded-md border border-red-300 dark:border-red-900/60 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50"
            >
              Reject
            </button>
          )}
          <button
            type="button"
            disabled={busy !== null || left.length > 0 || context.formProblems.length > 0}
            onClick={() => submit("approved")}
            title={left.length ? "Answer everything that is still needed first" : undefined}
            className="text-sm px-4 py-1.5 rounded-md bg-brand-600 hover:bg-brand-700 text-white disabled:bg-zinc-300 dark:disabled:bg-zinc-800 disabled:text-zinc-500 transition-colors"
          >
            {busy === "approved" ? "Approving…" : "Approve & continue"}
          </button>
        </div>
      </footer>
    </div>
  );
}
