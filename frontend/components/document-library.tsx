"use client";

import { useCallback, useEffect, useState } from "react";

import { api, type DocumentPage, type DocumentRow } from "@/lib/api";

const PAGE_SIZE = 100;

function scoreTone(score: number): string {
  if (score >= 0.7)
    return "bg-emerald-100 text-emerald-900 dark:bg-emerald-950/50 dark:text-emerald-200";
  if (score >= 0.4)
    return "bg-amber-100 text-amber-900 dark:bg-amber-950/50 dark:text-amber-200";
  return "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300";
}

const OUT_OF_SCOPE = new Set(["Covered bond", "Securitisation", "Deposits"]);

function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * The document database: every candidate from every crawl, in one place.
 *
 * Built for volume. Filters narrow the set, and a decision can be applied
 * to the whole filtered set in one call rather than to a hand-ticked
 * list — reviewing a thousand documents one card at a time is not a
 * workflow anyone completes.
 */
export function DocumentLibrary({ initial }: { initial: DocumentPage }) {
  const [data, setData] = useState<DocumentPage>(initial);
  const [status, setStatus] = useState<string>("pending");
  const [sourceId, setSourceId] = useState<string>("");
  const [instrument, setInstrument] = useState<string>("");
  const [q, setQ] = useState("");
  const [minScore, setMinScore] = useState<string>("");
  const [maxScore, setMaxScore] = useState<string>("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [reviewer, setReviewer] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const filters = useCallback(
    () => ({
      status: status || undefined,
      sourceId: sourceId || undefined,
      instrument: instrument || undefined,
      q: q.trim() || undefined,
      minScore: minScore === "" ? undefined : Number(minScore),
      maxScore: maxScore === "" ? undefined : Number(maxScore),
    }),
    [status, sourceId, instrument, q, minScore, maxScore],
  );

  const load = useCallback(
    async (nextOffset = offset) => {
      try {
        const page = await api.documents({
          ...filters(),
          limit: PAGE_SIZE,
          offset: nextOffset,
        });
        setData(page);
      } catch (err) {
        setMessage(err instanceof Error ? err.message : "Could not load.");
      }
    },
    [filters, offset],
  );

  useEffect(() => {
    setOffset(0);
    setSelected(new Set());
    void load(0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status, sourceId, instrument, minScore, maxScore]);

  const decide = async (
    decision: "approved" | "rejected",
    scope: "selected" | "filtered",
  ) => {
    const who = reviewer.trim();
    if (!who) {
      setMessage("Enter your name — decisions are recorded against it.");
      return;
    }
    const count = scope === "selected" ? selected.size : data.total;
    if (count === 0) return;
    if (
      !window.confirm(
        `${decision === "approved" ? "Approve" : "Reject"} ${count} document(s)?` +
          (decision === "approved"
            ? " Approved documents are copied into the crawled-documents library."
            : ""),
      )
    ) {
      return;
    }

    setBusy(true);
    setMessage(null);
    try {
      const result =
        scope === "selected"
          ? await api.decideDocuments({
              decision,
              reviewer: who,
              note: note.trim(),
              ids: [...selected],
            })
          : await api.decideDocuments({
              decision,
              reviewer: who,
              note: note.trim(),
              filter: filters(),
              expectedCount: data.total,
            });
      setSelected(new Set());
      setMessage(`${result.decided} document(s) marked ${result.decision}.`);
      await load(0);
      setOffset(0);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not save.");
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

  const pageIds = data.items.map((i) => i.id);
  const allOnPageSelected =
    pageIds.length > 0 && pageIds.every((id) => selected.has(id));

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-4">
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1">
            <span className="text-[11px] uppercase tracking-wide text-zinc-500">
              Status
            </span>
            <select
              value={status}
              onChange={(e) => setStatus(e.target.value)}
              className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
            >
              <option value="">any</option>
              {["pending", "skipped", "approved", "rejected"].map((s) => (
                <option key={s} value={s}>
                  {s} ({data.counts[s] ?? 0})
                </option>
              ))}
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-[11px] uppercase tracking-wide text-zinc-500">
              Bank
            </span>
            <select
              value={sourceId}
              onChange={(e) => setSourceId(e.target.value)}
              className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs max-w-48"
            >
              <option value="">all</option>
              {data.sources.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-[11px] uppercase tracking-wide text-zinc-500">
              Instrument
            </span>
            <select
              value={instrument}
              onChange={(e) => setInstrument(e.target.value)}
              className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs max-w-56"
            >
              <option value="">any</option>
              {Object.entries(data.instruments)
                .sort((a, b) => b[1] - a[1])
                .map(([name, n]) => (
                  <option key={name} value={name}>
                    {name} ({n})
                  </option>
                ))}
            </select>
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-[11px] uppercase tracking-wide text-zinc-500">
              Score
            </span>
            <div className="flex items-center gap-1">
              <input
                value={minScore}
                onChange={(e) => setMinScore(e.target.value)}
                placeholder="min"
                className="w-14 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
              />
              <span className="text-zinc-400">–</span>
              <input
                value={maxScore}
                onChange={(e) => setMaxScore(e.target.value)}
                placeholder="max"
                className="w-14 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
              />
            </div>
          </label>

          <label className="flex flex-col gap-1 flex-1 min-w-40">
            <span className="text-[11px] uppercase tracking-wide text-zinc-500">
              Filename / URL
            </span>
            <div className="flex gap-1">
              <input
                value={q}
                onChange={(e) => setQ(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void load(0);
                }}
                placeholder="e.g. base-prospectus"
                className="flex-1 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
              />
              <button
                type="button"
                onClick={() => void load(0)}
                className="text-xs px-2 py-1 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900"
              >
                Go
              </button>
            </div>
          </label>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-zinc-200 dark:border-zinc-800 pt-3">
          <input
            value={reviewer}
            onChange={(e) => setReviewer(e.target.value)}
            placeholder="Your name"
            className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs w-32"
          />
          <input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Reason (becomes the training rationale)"
            className="flex-1 min-w-48 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
          />
          <button
            type="button"
            disabled={busy || selected.size === 0}
            onClick={() => decide("approved", "selected")}
            className="text-xs px-2.5 py-1 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white disabled:opacity-50"
          >
            Approve {selected.size || ""}
          </button>
          <button
            type="button"
            disabled={busy || selected.size === 0}
            onClick={() => decide("rejected", "selected")}
            className="text-xs px-2.5 py-1 rounded-md border border-red-300 dark:border-red-900/60 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50"
          >
            Reject {selected.size || ""}
          </button>
        </div>

        <div className="mt-2 flex flex-wrap items-center gap-2">
          <span className="text-xs text-zinc-500">
            {data.total} match this filter
          </span>
          <button
            type="button"
            disabled={busy || data.total === 0}
            onClick={() => decide("approved", "filtered")}
            className="text-xs px-2 py-1 rounded-md border border-emerald-300 dark:border-emerald-900/60 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-50 dark:hover:bg-emerald-950/40 disabled:opacity-50"
          >
            Approve all {data.total}
          </button>
          <button
            type="button"
            disabled={busy || data.total === 0}
            onClick={() => decide("rejected", "filtered")}
            className="text-xs px-2 py-1 rounded-md border border-red-300 dark:border-red-900/60 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50"
          >
            Reject all {data.total}
          </button>
        </div>

        {message ? (
          <p className="mt-2 text-sm text-zinc-700 dark:text-zinc-300">
            {message}
          </p>
        ) : null}
      </div>

      <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 overflow-hidden">
        <header className="px-4 py-2 border-b border-zinc-200 dark:border-zinc-800 flex items-center gap-3">
          <input
            type="checkbox"
            checked={allOnPageSelected}
            onChange={() =>
              setSelected((prev) => {
                const next = new Set(prev);
                if (allOnPageSelected) pageIds.forEach((id) => next.delete(id));
                else pageIds.forEach((id) => next.add(id));
                return next;
              })
            }
            aria-label="Select all on this page"
          />
          <span className="text-xs text-zinc-500">
            showing {data.items.length === 0 ? 0 : offset + 1}–
            {offset + data.items.length} of {data.total}
          </span>
          <span className="flex-1" />
          <button
            type="button"
            disabled={offset === 0}
            onClick={() => {
              const next = Math.max(0, offset - PAGE_SIZE);
              setOffset(next);
              void load(next);
            }}
            className="text-xs px-2 py-0.5 rounded text-zinc-600 dark:text-zinc-400 disabled:opacity-40"
          >
            ← prev
          </button>
          <button
            type="button"
            disabled={offset + PAGE_SIZE >= data.total}
            onClick={() => {
              const next = offset + PAGE_SIZE;
              setOffset(next);
              void load(next);
            }}
            className="text-xs px-2 py-0.5 rounded text-zinc-600 dark:text-zinc-400 disabled:opacity-40"
          >
            next →
          </button>
        </header>

        {data.items.length === 0 ? (
          <p className="px-5 py-10 text-sm text-zinc-500 text-center">
            No documents match this filter.
          </p>
        ) : (
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-900">
            {data.items.map((d: DocumentRow) => (
              <li
                key={d.id}
                className="px-4 py-2 flex items-start gap-3 hover:bg-zinc-50 dark:hover:bg-zinc-900/50"
              >
                <input
                  type="checkbox"
                  checked={selected.has(d.id)}
                  onChange={() => toggle(d.id)}
                  className="mt-1"
                  aria-label={`Select ${d.filename}`}
                />
                <span
                  className={`shrink-0 text-[11px] px-1.5 py-0.5 rounded-full mt-0.5 ${scoreTone(d.score)}`}
                >
                  {Math.round(d.score * 100)}%
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-baseline gap-2">
                    <a
                      href={api.candidateDownloadUrl(d.id)}
                      target="_blank"
                      rel="noreferrer noopener"
                      className="text-sm text-zinc-900 dark:text-zinc-50 truncate hover:underline"
                      title={d.url}
                    >
                      {d.filename}
                    </a>
                    <span className="text-[11px] text-zinc-500 shrink-0">
                      {d.sourceName}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1 mt-0.5">
                    {d.instrumentClasses.map((c) => (
                      <span
                        key={c}
                        className={`text-[10px] px-1.5 py-0.5 rounded ${
                          OUT_OF_SCOPE.has(c)
                            ? "bg-red-100 text-red-800 dark:bg-red-950/50 dark:text-red-300"
                            : "bg-sky-100 text-sky-900 dark:bg-sky-950/50 dark:text-sky-200"
                        }`}
                      >
                        {c}
                      </span>
                    ))}
                    <span className="text-[11px] text-zinc-500">
                      {d.pageCount ? `${d.pageCount}p · ` : ""}
                      {formatBytes(d.byteSize)}
                      {d.status !== "pending" ? ` · ${d.status}` : ""}
                      {d.reviewer ? ` by ${d.reviewer}` : ""}
                    </span>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
