"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { api, type ReviewDecisionValue } from "@/lib/api";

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
  runId,
  nodeLabel,
  pendingNodeCount,
}: {
  runId: string;
  nodeLabel: string;
  pendingNodeCount: number;
}) {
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
      await api.reviewRun(runId, { decision, reviewer: who, note: note.trim() });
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

      {error ? (
        <p className="mt-3 text-sm text-red-700 dark:text-red-300">{error}</p>
      ) : null}

      <div className="mt-4 flex items-center gap-2">
        <button
          type="button"
          onClick={() => submit("approved")}
          disabled={busy}
          className="text-sm px-3 py-1.5 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white disabled:opacity-50 transition-colors"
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
