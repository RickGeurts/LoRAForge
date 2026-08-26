"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";

import {
  api,
  type Candidate,
  type CrawlEvent,
  type CrawlRun,
} from "@/lib/api";

const POLL_MS = 1500;

const EVENT_TONE: Record<string, string> = {
  start: "text-zinc-500",
  scorer: "text-sky-700 dark:text-sky-300",
  robots: "text-zinc-500",
  links: "text-zinc-500",
  document: "text-emerald-700 dark:text-emerald-300",
  duplicate: "text-zinc-500",
  skipped: "text-zinc-500",
  limit: "text-amber-700 dark:text-amber-300",
  blocked: "text-amber-700 dark:text-amber-300",
  error: "text-red-700 dark:text-red-300",
  stopped: "text-amber-700 dark:text-amber-300",
  done: "text-emerald-700 dark:text-emerald-300",
};

// Classes the scorer reports when a document is disqualified rather than
// matched. Rendered red so "why is this here?" answers itself.
const OUT_OF_SCOPE_CLASSES = new Set([
  "Covered bond",
  "Securitisation",
  "Deposits",
]);

function scoreTone(score: number): string {
  if (score >= 0.7)
    return "bg-emerald-100 text-emerald-900 dark:bg-emerald-950/50 dark:text-emerald-200";
  if (score >= 0.4)
    return "bg-amber-100 text-amber-900 dark:bg-amber-950/50 dark:text-amber-200";
  return "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300";
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function EventLog({ events }: { events: CrawlEvent[] }) {
  const endRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "nearest" });
  }, [events.length]);

  return (
    <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 overflow-hidden">
      <header className="px-5 py-3 border-b border-zinc-200 dark:border-zinc-800 flex items-baseline justify-between">
        <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
          Activity
        </h2>
        <span className="text-xs text-zinc-500">
          {events.length} event{events.length === 1 ? "" : "s"}
        </span>
      </header>
      <ol className="max-h-80 overflow-y-auto divide-y divide-zinc-100 dark:divide-zinc-900">
        {events.map((e, i) => (
          <li key={i} className="px-5 py-2">
            <div className="flex items-baseline gap-2">
              <span className="text-[10px] font-mono uppercase text-zinc-400 w-16 shrink-0">
                {e.kind}
              </span>
              <p
                className={`text-sm ${EVENT_TONE[e.kind] ?? "text-zinc-700 dark:text-zinc-300"}`}
              >
                {e.message}
              </p>
            </div>
            {e.url ? (
              <p className="mt-0.5 ml-18 pl-[4.5rem] text-[11px] font-mono text-zinc-500 truncate">
                {e.url}
              </p>
            ) : null}
          </li>
        ))}
        <div ref={endRef} />
      </ol>
    </div>
  );
}

function CandidateCard({
  candidate,
  selected,
  onToggle,
  onDecide,
  busy,
}: {
  candidate: Candidate;
  selected: boolean;
  onToggle: () => void;
  onDecide: (decision: "approved" | "rejected", note: string) => void;
  busy: boolean;
}) {
  const [note, setNote] = useState("");
  const [expanded, setExpanded] = useState(false);
  const decided =
    candidate.status === "approved" || candidate.status === "rejected";
  // A skipped document still gets the full action row: the whole point of
  // keeping it is that a reviewer can rescue a false negative.
  const outOfScope = OUT_OF_SCOPE_CLASSES;

  return (
    <li className="px-5 py-4">
      <div className="flex items-start gap-3">
        {!decided ? (
          <input
            type="checkbox"
            checked={selected}
            onChange={onToggle}
            className="mt-1.5"
            aria-label={`Select ${candidate.filename}`}
          />
        ) : (
          <span className="w-3.5" />
        )}
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline justify-between gap-3">
            <p className="text-sm text-zinc-900 dark:text-zinc-50 truncate">
              {candidate.filename}
            </p>
            <span
              className={`shrink-0 text-xs px-2 py-0.5 rounded-full ${scoreTone(candidate.score)}`}
            >
              {Math.round(candidate.score * 100)}%
            </span>
          </div>

          <a
            href={candidate.url}
            target="_blank"
            rel="noreferrer noopener"
            className="mt-0.5 block text-[11px] font-mono text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200 truncate"
          >
            {candidate.url}
          </a>

          {candidate.instrumentClasses.length > 0 ? (
            <div className="mt-1.5 flex flex-wrap gap-1">
              {candidate.instrumentClasses.map((cls) => (
                <span
                  key={cls}
                  className={`text-[10px] px-1.5 py-0.5 rounded ${
                    outOfScope.has(cls)
                      ? "bg-red-100 text-red-800 dark:bg-red-950/50 dark:text-red-300"
                      : "bg-sky-100 text-sky-900 dark:bg-sky-950/50 dark:text-sky-200"
                  }`}
                >
                  {cls}
                </span>
              ))}
            </div>
          ) : null}

          <p className="mt-1.5 text-xs text-zinc-600 dark:text-zinc-400">
            {candidate.pageCount ? `${candidate.pageCount} pages · ` : ""}
            {formatBytes(candidate.byteSize)} · scored by {candidate.scoredBy}
          </p>
          <p className="mt-1 text-sm text-zinc-700 dark:text-zinc-300">
            {candidate.reasoning}
          </p>

          {candidate.textSnippet ? (
            <>
              <button
                type="button"
                onClick={() => setExpanded((v) => !v)}
                className="mt-2 text-[11px] text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50 underline"
              >
                {expanded ? "Hide extract" : "Show extract"}
              </button>
              {expanded ? (
                <pre className="mt-1.5 text-[11px] font-mono whitespace-pre-wrap bg-zinc-50 dark:bg-zinc-900 rounded p-3 max-h-56 overflow-y-auto text-zinc-700 dark:text-zinc-300">
                  {candidate.textSnippet}
                </pre>
              ) : null}
            </>
          ) : null}

          {decided ? (
            <p
              className={`mt-2 text-sm ${
                candidate.status === "approved"
                  ? "text-emerald-700 dark:text-emerald-300"
                  : "text-red-700 dark:text-red-300"
              }`}
            >
              {candidate.status === "approved" ? "Approved" : "Rejected"} by{" "}
              {candidate.reviewer}
              {candidate.decisionNote ? ` — ${candidate.decisionNote}` : ""}
              {candidate.storedPath ? (
                <span className="block text-[11px] font-mono text-zinc-500 mt-0.5">
                  saved to {candidate.storedPath}
                </span>
              ) : null}
            </p>
          ) : (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <a
                href={api.candidateDownloadUrl(candidate.id)}
                target="_blank"
                rel="noreferrer noopener"
                className="text-xs px-2.5 py-1 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900"
              >
                Open PDF
              </a>
              <input
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="Why (optional — becomes training rationale)"
                className="flex-1 min-w-40 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
              />
              <button
                type="button"
                disabled={busy}
                onClick={() => onDecide("approved", note)}
                className="text-xs px-2.5 py-1 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white disabled:opacity-50"
              >
                Approve
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => onDecide("rejected", note)}
                className="text-xs px-2.5 py-1 rounded-md border border-red-300 dark:border-red-900/60 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50"
              >
                Reject
              </button>
            </div>
          )}
        </div>
      </div>
    </li>
  );
}

/**
 * Live crawl view: progress, activity log, and the review queue.
 *
 * Polls while the crawl is running and stops once it settles — an idle
 * page shouldn't keep hitting the backend. Candidates are re-fetched on
 * each tick so documents appear in the queue as they are found, which is
 * what makes "following along" mean anything.
 */
export function CrawlLiveView({ initialRun }: { initialRun: CrawlRun }) {
  const [run, setRun] = useState<CrawlRun>(initialRun);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [reviewer, setReviewer] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showSkipped, setShowSkipped] = useState(false);

  const live = run.status === "queued" || run.status === "running";

  const refresh = useCallback(async () => {
    try {
      const [nextRun, nextCandidates] = await Promise.all([
        api.crawlRun(run.id),
        api.candidates({ runId: run.id }),
      ]);
      setRun(nextRun);
      setCandidates(nextCandidates);
    } catch {
      // A transient failure while polling isn't worth interrupting the
      // view over; the next tick will pick it up.
    }
  }, [run.id]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(timer);
  }, [live, refresh]);

  const pending = candidates.filter((c) => c.status === "pending");
  const skipped = candidates.filter((c) => c.status === "skipped");
  const decided = candidates.filter(
    (c) => c.status === "approved" || c.status === "rejected",
  );

  const requireReviewer = (): string | null => {
    const who = reviewer.trim();
    if (!who) {
      setError("Enter your name — decisions are recorded against it.");
      return null;
    }
    return who;
  };

  const decideOne = async (
    id: string,
    decision: "approved" | "rejected",
    note: string,
  ) => {
    const who = requireReviewer();
    if (!who) return;
    setError(null);
    setBusy(true);
    try {
      await api.decideCandidate(id, { decision, reviewer: who, note });
      await refresh();
      setSelected((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save decision.");
    }
    setBusy(false);
  };

  const decideSelected = async (decision: "approved" | "rejected") => {
    const who = requireReviewer();
    if (!who) return;
    const ids = [...selected];
    if (ids.length === 0) return;
    if (
      decision === "rejected" &&
      !window.confirm(`Reject ${ids.length} selected document(s)?`)
    ) {
      return;
    }
    setError(null);
    setBusy(true);
    try {
      await api.decideCandidates(ids, { decision, reviewer: who });
      setSelected(new Set());
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save decisions.");
    }
    setBusy(false);
  };

  // Re-sorts the existing queue against the current taxonomy (or a newly
  // trained adapter) without re-downloading anything.
  const rescore = async () => {
    setError(null);
    setBusy(true);
    try {
      const result = await api.rescoreCandidates(run.id);
      await refresh();
      setError(
        `Re-scored ${result.rescored} document(s) with ${result.scoredBy}: ` +
          `${result.queued} queued, ${result.skipped} below the floor.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not re-score.");
    }
    setBusy(false);
  };

  const stop = async () => {
    setBusy(true);
    try {
      await api.stopCrawl(run.id);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not stop the crawl.");
    }
    setBusy(false);
  };

  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const selectBelow = (threshold: number) =>
    setSelected(
      new Set(pending.filter((c) => c.score < threshold).map((c) => c.id)),
    );

  return (
    <div className="space-y-5">
      <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-5">
        <div className="flex items-baseline justify-between gap-3">
          <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
            {run.sourceName}
          </h2>
          <div className="flex items-center gap-3">
            <span className="text-xs text-zinc-500">{run.status}</span>
            {live ? (
              <button
                type="button"
                onClick={stop}
                disabled={busy || run.stopRequested}
                className="text-xs px-2.5 py-1 rounded-md border border-amber-300 dark:border-amber-900/60 text-amber-800 dark:text-amber-300 hover:bg-amber-50 dark:hover:bg-amber-950/40 disabled:opacity-50"
              >
                {run.stopRequested ? "Stopping…" : "Stop crawl"}
              </button>
            ) : null}
          </div>
        </div>

        <div className="mt-3 h-2 rounded-full bg-zinc-100 dark:bg-zinc-900 overflow-hidden">
          <div
            className={`h-full transition-all duration-500 ${
              run.status === "failed"
                ? "bg-red-500"
                : run.status === "stopped"
                  ? "bg-amber-500"
                  : "bg-emerald-500"
            }`}
            style={{ width: `${Math.round(run.progress * 100)}%` }}
          />
        </div>

        <dl className="mt-4 grid grid-cols-2 sm:grid-cols-4 gap-4 text-sm">
          <div>
            <dt className="text-xs uppercase tracking-wide text-zinc-500">
              Pages visited
            </dt>
            <dd className="text-zinc-900 dark:text-zinc-50 tabular-nums">
              {run.pagesVisited}
            </dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-zinc-500">
              Queued
            </dt>
            <dd className="text-zinc-900 dark:text-zinc-50 tabular-nums">
              {run.pagesQueued}
            </dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-zinc-500">
              Documents found
            </dt>
            <dd className="text-zinc-900 dark:text-zinc-50 tabular-nums">
              {run.candidatesFound}
            </dd>
          </div>
          <div>
            <dt className="text-xs uppercase tracking-wide text-zinc-500">
              Downloaded
            </dt>
            <dd className="text-zinc-900 dark:text-zinc-50 tabular-nums">
              {formatBytes(run.bytesDownloaded)}
            </dd>
          </div>
        </dl>

        {run.error ? (
          <p className="mt-3 text-sm text-red-700 dark:text-red-300">
            {run.error}
          </p>
        ) : null}
      </div>

      <EventLog events={run.events} />

      <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 overflow-hidden">
        <header className="px-5 py-3 border-b border-zinc-200 dark:border-zinc-800">
          <div className="flex items-baseline justify-between gap-3">
            <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
              Review queue
            </h2>
            <span className="text-xs text-zinc-500">
              {pending.length} awaiting you · {decided.length} decided
              {skipped.length > 0 ? ` · ${skipped.length} skipped` : ""}
            </span>
          </div>
          <p className="mt-1 text-xs text-zinc-500">
            Nothing here has entered a dataset. Approving copies the PDF into
            the crawled-documents library; every decision is recorded in{" "}
            <Link
              href="/datasets/ds_spider_relevance"
              className="underline hover:text-zinc-900 dark:hover:text-zinc-50"
            >
              the relevance feedback dataset
            </Link>{" "}
            to train the classifier that scores future crawls.
            {skipped.length > 0 ? (
              <>
                {" "}
                {skipped.length} document{skipped.length === 1 ? " was" : "s were"}{" "}
                scored below this source&apos;s relevance floor and kept out of
                the queue — reveal them below if you want to check for a false
                negative.
              </>
            ) : null}
          </p>

          <div className="mt-3 flex flex-wrap items-center gap-2">
            <input
              value={reviewer}
              onChange={(e) => setReviewer(e.target.value)}
              placeholder="Your name"
              className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs w-40"
            />
            <button
              type="button"
              onClick={() => selectBelow(0.4)}
              disabled={pending.length === 0}
              className="text-xs px-2 py-1 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900 disabled:opacity-50"
            >
              Select scoring under 40%
            </button>
            <button
              type="button"
              onClick={() => setSelected(new Set())}
              disabled={selected.size === 0}
              className="text-xs px-2 py-1 rounded-md text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50 disabled:opacity-50"
            >
              Clear selection
            </button>
            <button
              type="button"
              onClick={rescore}
              disabled={busy || candidates.length === 0}
              className="text-xs px-2 py-1 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900 disabled:opacity-50"
              title="Re-score undecided documents against the current taxonomy or trained adapter. Approved and rejected documents are left alone."
            >
              Re-score queue
            </button>
            {skipped.length > 0 ? (
              <button
                type="button"
                onClick={() => setShowSkipped((v) => !v)}
                className="text-xs px-2 py-1 rounded-md text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50 underline"
              >
                {showSkipped ? "Hide" : "Show"} {skipped.length} below the floor
              </button>
            ) : null}
            <span className="flex-1" />
            <button
              type="button"
              onClick={() => decideSelected("approved")}
              disabled={busy || selected.size === 0}
              className="text-xs px-2.5 py-1 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white disabled:opacity-50"
            >
              Approve {selected.size || ""}
            </button>
            <button
              type="button"
              onClick={() => decideSelected("rejected")}
              disabled={busy || selected.size === 0}
              className="text-xs px-2.5 py-1 rounded-md border border-red-300 dark:border-red-900/60 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50"
            >
              Reject {selected.size || ""}
            </button>
          </div>

          {error ? (
            <p className="mt-2 text-sm text-red-700 dark:text-red-300">
              {error}
            </p>
          ) : null}
        </header>

        {candidates.length === 0 ? (
          <p className="px-5 py-10 text-sm text-zinc-500 text-center">
            {live
              ? "Nothing found yet — documents appear here as the spider finds them."
              : "This crawl found no documents."}
          </p>
        ) : (
          <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
            {[...pending, ...(showSkipped ? skipped : []), ...decided].map((candidate) => (
              <CandidateCard
                key={candidate.id}
                candidate={candidate}
                selected={selected.has(candidate.id)}
                onToggle={() => toggle(candidate.id)}
                onDecide={(decision, note) =>
                  decideOne(candidate.id, decision, note)
                }
                busy={busy}
              />
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
