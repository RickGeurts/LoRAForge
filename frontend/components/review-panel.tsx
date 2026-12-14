"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import {
  api,
  type FailureMode,
  type FailureOntology,
  type ReviewDecisionValue,
  type TraceStatus,
} from "@/lib/api";

export type TaggableStep = {
  nodeId: string;
  label: string;
  status: TraceStatus;
  ontology: FailureOntology;
  // Top-level branches this step can fail in; empty = whole tree.
  scope: string[];
};

/** Modes offered for a step: its scoped branches, grouped by category. */
export function groupedModes(step: TaggableStep): { category: FailureMode; modes: FailureMode[] }[] {
  const { modes } = step.ontology;
  const byParent = new Map<string | null, FailureMode[]>();
  for (const m of modes) {
    const list = byParent.get(m.parentId) ?? [];
    list.push(m);
    byParent.set(m.parentId, list);
  }
  const byId = new Map(modes.map((m) => [m.id, m]));
  const scoped = new Set(step.scope);
  // A scoped branch that sits inside another scoped branch is already
  // listed under it.
  const insideAnother = (m: FailureMode) => {
    let cur = m.parentId ? byId.get(m.parentId) : undefined;
    const seen = new Set<string>();
    while (cur && !seen.has(cur.id)) {
      if (scoped.has(cur.id)) return true;
      seen.add(cur.id);
      cur = cur.parentId ? byId.get(cur.parentId) : undefined;
    }
    return false;
  };
  const roots = step.scope.length
    ? modes.filter((m) => scoped.has(m.id) && !insideAnother(m))
    : modes.filter((m) => m.parentId === null);
  return roots.map((category) => {
    const out: FailureMode[] = [];
    const stack = [...(byParent.get(category.id) ?? [])].reverse();
    while (stack.length) {
      const m = stack.pop()!;
      out.push(m);
      stack.push(...[...(byParent.get(m.id) ?? [])].reverse());
    }
    return { category, modes: out };
  });
}

/**
 * Sign-off control for a run parked at a Human Review node.
 *
 * Approving resumes the run from the node after the review point;
 * rejecting terminates it. Both decisions are written into the run's
 * audit trail with the reviewer's name, note, and timestamp, so the
 * reviewer name is required rather than defaulted here — an unattributed
 * regulatory sign-off isn't worth recording.
 */
export function ReviewPanel({
  initiator = null,
  runId,
  nodeLabel,
  pendingNodeCount,
  taggableSteps = [],
}: {
  // Who started the run. They cannot sign it off themselves.
  initiator?: string | null;
  runId: string;
  nodeLabel: string;
  pendingNodeCount: number;
  taggableSteps?: TaggableStep[];
}) {
  // "nodeId::modeId" keys of what the reviewer says went wrong.
  const [tags, setTags] = useState<Set<string>>(new Set());
  const toggleTag = (key: string) =>
    setTags((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  const router = useRouter();
  const [reviewer, setReviewer] = useState("");
  const [note, setNote] = useState("");
  const [submitting, setSubmitting] = useState<ReviewDecisionValue | null>(null);
  const [error, setError] = useState<string | null>(null);

  const submit = async (decision: ReviewDecisionValue) => {
    const who = reviewer.trim();
    if (!who) {
      setError("Enter your name — the decision is recorded against it.");
      return;
    }
    if (initiator && who.toLowerCase() === initiator.trim().toLowerCase()) {
      setError(
        `${initiator} started this run, so another person must review it.`,
      );
      return;
    }
    if (
      decision === "rejected" &&
      !window.confirm(
        `Reject this run at "${nodeLabel}"? The ${pendingNodeCount} remaining ` +
          "node(s) will not execute, and the run cannot be resumed.",
      )
    ) {
      return;
    }
    setError(null);
    setSubmitting(decision);
    try {
      await api.reviewRun(runId, {
        decision,
        reviewer: who,
        note: note.trim(),
        failureTags: [...tags].map((k) => {
          const [nodeId, modeId] = k.split("::");
          return { nodeId, modeId };
        }),
      });
      router.refresh();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Could not record the decision.",
      );
      setSubmitting(null);
    }
  };

  const busy = submitting !== null;

  return (
    <div className="rounded-lg border border-amber-300 dark:border-amber-800/60 bg-amber-50 dark:bg-amber-950/20 p-5">
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="font-medium text-amber-900 dark:text-amber-200">
          Awaiting your review
        </h2>
        <span className="text-xs text-amber-800/80 dark:text-amber-300/80">
          parked at {nodeLabel}
        </span>
      </div>
      <p className="mt-1 text-sm text-amber-900/90 dark:text-amber-200/90">
        This run stopped at a Human Review node.{" "}
        {pendingNodeCount === 0
          ? "No further nodes will run either way."
          : `${pendingNodeCount} downstream node${
              pendingNodeCount === 1 ? "" : "s"
            } will run only if you approve.`}{" "}
        Your decision is written into the audit trail below.
        {initiator
          ? ` ${initiator} started this run, so the reviewer must be someone else.`
          : ""}
      </p>

      <div className="mt-4 grid gap-3 sm:grid-cols-[minmax(0,14rem)_1fr]">
        <label className="flex flex-col gap-1">
          <span className="text-xs uppercase tracking-wide text-amber-900/80 dark:text-amber-300/80">
            Reviewer
          </span>
          <input
            value={reviewer}
            onChange={(e) => setReviewer(e.target.value)}
            disabled={busy}
            placeholder="Your name"
            className="rounded-md border border-amber-300 dark:border-amber-800/60 bg-white dark:bg-zinc-950 px-2 py-1.5 text-sm text-zinc-900 dark:text-zinc-50 disabled:opacity-50"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-xs uppercase tracking-wide text-amber-900/80 dark:text-amber-300/80">
            Note (optional)
          </span>
          <input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            disabled={busy}
            placeholder="What you checked, and what you concluded"
            className="rounded-md border border-amber-300 dark:border-amber-800/60 bg-white dark:bg-zinc-950 px-2 py-1.5 text-sm text-zinc-900 dark:text-zinc-50 disabled:opacity-50"
          />
        </label>
      </div>

      {taggableSteps.length > 0 ? (
        <div className="mt-4 space-y-2">
          <p className="text-xs uppercase tracking-wide text-amber-900/80 dark:text-amber-300/80">
            What went wrong? (optional, tag any step you disagree with)
          </p>
          {taggableSteps.map((step) => {
            const picked = [...tags].filter((k) => k.startsWith(`${step.nodeId}::`)).length;
            return (
              <details
                key={step.nodeId}
                className="rounded-md border border-amber-200 dark:border-amber-900/50 bg-white/60 dark:bg-zinc-950/40"
              >
                <summary className="cursor-pointer px-3 py-2 text-sm text-zinc-900 dark:text-zinc-50 flex items-center gap-2">
                  <span className="font-medium">{step.label}</span>
                  {step.status !== "ok" ? (
                    <span className="text-[10px] px-1.5 rounded bg-amber-200 text-amber-900 dark:bg-amber-900/60 dark:text-amber-200">
                      {step.status}
                    </span>
                  ) : null}
                  {picked > 0 ? (
                    <span className="text-[10px] px-1.5 rounded-full bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950">
                      {picked} tagged
                    </span>
                  ) : null}
                </summary>
                <div className="px-3 pb-3 space-y-2">
                  {groupedModes(step).map(({ category, modes }) => (
                    <div key={category.id}>
                      <p className="text-[11px] text-zinc-500 mb-1">{category.label}</p>
                      <div className="flex flex-wrap gap-1.5">
                        {(modes.length ? modes : [category]).map((m) => {
                          const key = `${step.nodeId}::${m.id}`;
                          const on = tags.has(key);
                          return (
                            <button
                              key={m.id}
                              type="button"
                              disabled={busy}
                              onClick={() => toggleTag(key)}
                              title={m.description || undefined}
                              className={`text-xs px-2 py-1 rounded-full border transition-colors disabled:opacity-50 ${
                                on
                                  ? "bg-amber-600 text-white border-amber-600"
                                  : "border-amber-300 dark:border-amber-800/60 text-zinc-700 dark:text-zinc-300 hover:border-amber-500"
                              }`}
                            >
                              {m.label}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  ))}
                </div>
              </details>
            );
          })}
        </div>
      ) : null}

      {error ? (
        <p className="mt-3 text-sm text-red-700 dark:text-red-300">{error}</p>
      ) : null}

      <div className="mt-4 flex items-center gap-2">
        <button
          type="button"
          onClick={() => submit("approved")}
          disabled={busy}
          className="text-sm px-3 py-1.5 rounded-md bg-brand-600 hover:bg-brand-700 text-white disabled:opacity-50 transition-colors"
        >
          {submitting === "approved" ? "Approving…" : "Approve & continue"}
        </button>
        <button
          type="button"
          onClick={() => submit("rejected")}
          disabled={busy}
          className="text-sm px-3 py-1.5 rounded-md border border-red-300 dark:border-red-900/60 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50 transition-colors"
        >
          {submitting === "rejected" ? "Rejecting…" : "Reject"}
        </button>
      </div>
    </div>
  );
}
