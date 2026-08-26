"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";

import {
  api,
  type DiscoveryRun,
  type Institution,
  type SourceCandidate,
} from "@/lib/api";

const POLL_MS = 2000;

function scoreTone(score: number): string {
  if (score >= 0.7)
    return "bg-emerald-100 text-emerald-900 dark:bg-emerald-950/50 dark:text-emerald-200";
  if (score >= 0.4)
    return "bg-amber-100 text-amber-900 dark:bg-amber-950/50 dark:text-amber-200";
  return "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300";
}

/**
 * The source-discovery loop: import the bank universe, sweep those banks'
 * sites for their debt-IR page, and review what the sweep proposes.
 *
 * Approving a page registers it as a CrawlSource — this screen decides
 * *where* the document crawler is allowed to look, which is why nothing
 * here registers anything without a human verdict.
 */
export function DiscoveryView({
  initialInstitutions,
  initialRun,
}: {
  initialInstitutions: Institution[];
  initialRun: DiscoveryRun | null;
}) {
  const [institutions, setInstitutions] =
    useState<Institution[]>(initialInstitutions);
  const [run, setRun] = useState<DiscoveryRun | null>(initialRun);
  const [candidates, setCandidates] = useState<SourceCandidate[]>([]);
  const [importText, setImportText] = useState("");
  const [reviewer, setReviewer] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [showImport, setShowImport] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  // Per-candidate corrections: the reviewer knows a better page than the
  // one proposed, and supplying it teaches more than a bare rejection.
  const [alternatives, setAlternatives] = useState<Record<string, string>>({});

  const live = run?.status === "queued" || run?.status === "running";

  const refresh = useCallback(async () => {
    try {
      const [insts, runs] = await Promise.all([
        api.institutions(),
        api.discoveryRuns(),
      ]);
      setInstitutions(insts);
      const latest = [...runs].sort((a, b) =>
        b.startedAt.localeCompare(a.startedAt),
      )[0];
      setRun(latest ?? null);
      setCandidates(
        latest ? await api.sourceCandidates({ runId: latest.id }) : [],
      );
    } catch {
      // Transient poll failures aren't worth interrupting the view.
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!live) return;
    const t = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(t);
  }, [live, refresh]);

  const resolved = institutions.filter((i) => i.domain || i.seedUrl);
  const unresolved = institutions.filter((i) => !i.domain && !i.seedUrl);
  const sourced = institutions.filter((i) => i.sourceId);
  const pending = candidates.filter((c) => c.status === "pending");
  const decided = candidates.filter((c) => c.status !== "pending");

  const doImport = async () => {
    if (!importText.trim()) return;
    setBusy(true);
    setMessage(null);
    try {
      const added = await api.importInstitutions(importText);
      setImportText("");
      setShowImport(false);
      setMessage(`Imported ${added.length} institution(s).`);
      await refresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Import failed.");
    }
    setBusy(false);
  };

  const startSweep = async () => {
    setBusy(true);
    setMessage(null);
    try {
      await api.startDiscovery({ maxPagesPerSite: 40, maxDepth: 2 });
      await refresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not start sweep.");
    }
    setBusy(false);
  };

  const stopSweep = async () => {
    if (!run) return;
    setBusy(true);
    try {
      await api.stopDiscovery(run.id);
      await refresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not stop.");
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

  /** The common shape of a sweep: one right page per bank, plus
   *  near-misses from the same site. Selecting the top-scoring
   *  candidate per institution turns that into two clicks. */
  const selectBestPerBank = () => {
    const best = new Map<string, SourceCandidate>();
    for (const c of pending) {
      const cur = best.get(c.institutionId);
      if (!cur || c.score > cur.score) best.set(c.institutionId, c);
    }
    setSelected(new Set([...best.values()].map((c) => c.id)));
  };

  const selectRest = () => {
    const best = new Map<string, SourceCandidate>();
    for (const c of pending) {
      const cur = best.get(c.institutionId);
      if (!cur || c.score > cur.score) best.set(c.institutionId, c);
    }
    const bestIds = new Set([...best.values()].map((c) => c.id));
    setSelected(new Set(pending.filter((c) => !bestIds.has(c.id)).map((c) => c.id)));
  };

  const decideSelected = async (decision: "approved" | "rejected") => {
    const who = reviewer.trim();
    if (!who) {
      setMessage("Enter your name — decisions are recorded against it.");
      return;
    }
    const ids = [...selected];
    if (ids.length === 0) return;
    if (!window.confirm(`${decision === "approved" ? "Approve" : "Reject"} ${ids.length} page(s)?`)) return;
    setBusy(true);
    setMessage(null);
    try {
      const r = await api.decideSourceCandidates(ids, {
        decision,
        reviewer: who,
        maxDepth: 2,
        maxPages: 300,
      });
      setSelected(new Set());
      setMessage(
        `${r.decided} page(s) ${r.decision}` +
          (r.sourcesCreated ? `; ${r.sourcesCreated} crawl source(s) registered.` : "."),
      );
      await refresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not save.");
    }
    setBusy(false);
  };

  const decide = async (
    candidate: SourceCandidate,
    decision: "approved" | "rejected",
    alternativeUrl?: string,
  ) => {
    const who = reviewer.trim();
    if (!who) {
      setMessage("Enter your name — decisions are recorded against it.");
      return;
    }
    setBusy(true);
    setMessage(null);
    try {
      const updated = await api.decideSourceCandidate(candidate.id, {
        decision,
        reviewer: who,
        alternativeUrl: alternativeUrl?.trim() || undefined,
      });
      setMessage(
        alternativeUrl
          ? `Using ${updated.url} instead (scored ${Math.round(
              updated.score * 100,
            )}%). Both pages went to training data — the rejected one as a negative, this one as the positive.`
          : decision === "approved"
            ? `Registered ${updated.institutionName} as a crawl source.`
            : `Rejected ${updated.url}.`,
      );
      setAlternatives((prev) => ({ ...prev, [candidate.id]: "" }));
      await refresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not save.");
    }
    setBusy(false);
  };

  return (
    <div className="space-y-5">
      <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-5">
        <div className="flex items-baseline justify-between gap-3">
          <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
            Bank universe
          </h2>
          <button
            type="button"
            onClick={() => setShowImport((v) => !v)}
            className="text-xs px-2.5 py-1 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900"
          >
            {showImport ? "Cancel" : "Import"}
          </button>
        </div>

        <dl className="mt-3 grid grid-cols-2 sm:grid-cols-4 gap-4 text-sm">
          {[
            ["Institutions", institutions.length],
            ["With a domain", resolved.length],
            ["Unresolved", unresolved.length],
            ["Sourced", sourced.length],
          ].map(([label, value]) => (
            <div key={String(label)}>
              <dt className="text-xs uppercase tracking-wide text-zinc-500">
                {label}
              </dt>
              <dd className="text-zinc-900 dark:text-zinc-50 tabular-nums">
                {value}
              </dd>
            </div>
          ))}
        </dl>

        {unresolved.length > 0 ? (
          <p className="mt-3 text-xs text-amber-800 dark:text-amber-300">
            {unresolved.length} institution(s) have no website on record and
            cannot be swept. They are kept in the registry so the gap in
            coverage stays visible.
          </p>
        ) : null}

        {showImport ? (
          <div className="mt-4 space-y-2">
            <textarea
              value={importText}
              onChange={(e) => setImportText(e.target.value)}
              rows={6}
              placeholder={
                "One per line — either a URL:\n" +
                "https://www.bank.com/investor-relations/debt-investors\n" +
                "or name,country,domain:\n" +
                "Example Bank N.V.,NL,examplebank.com"
              }
              className="w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1.5 text-xs font-mono"
            />
            <button
              type="button"
              onClick={doImport}
              disabled={busy || !importText.trim()}
              className="text-sm px-3 py-1.5 rounded-md bg-zinc-900 dark:bg-zinc-50 text-white dark:text-zinc-900 hover:opacity-90 disabled:opacity-50"
            >
              {busy ? "Importing…" : "Import"}
            </button>
          </div>
        ) : null}
      </div>

      <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-5">
        <div className="flex items-baseline justify-between gap-3">
          <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
            Discovery sweep
          </h2>
          <div className="flex items-center gap-2">
            {live ? (
              <button
                type="button"
                onClick={stopSweep}
                disabled={busy || run?.stopRequested}
                className="text-xs px-2.5 py-1 rounded-md border border-amber-300 dark:border-amber-900/60 text-amber-800 dark:text-amber-300 hover:bg-amber-50 dark:hover:bg-amber-950/40 disabled:opacity-50"
              >
                {run?.stopRequested ? "Stopping…" : "Stop"}
              </button>
            ) : (
              <button
                type="button"
                onClick={startSweep}
                disabled={busy || resolved.length === 0}
                className="text-xs px-2.5 py-1 rounded-md bg-zinc-900 dark:bg-zinc-50 text-white dark:text-zinc-900 hover:opacity-90 disabled:opacity-50"
              >
                Sweep for debt-IR pages
              </button>
            )}
          </div>
        </div>

        {run ? (
          <>
            <div className="mt-3 h-2 rounded-full bg-zinc-100 dark:bg-zinc-900 overflow-hidden">
              <div
                className={`h-full transition-all duration-500 ${
                  run.status === "failed" ? "bg-red-500" : "bg-emerald-500"
                }`}
                style={{ width: `${Math.round(run.progress * 100)}%` }}
              />
            </div>
            <p className="mt-2 text-xs text-zinc-600 dark:text-zinc-400">
              {run.status} · {run.institutionsDone}/{run.institutionsTotal}{" "}
              institutions · {run.pagesVisited} pages · {run.candidatesFound}{" "}
              candidate page(s)
            </p>
            {run.events.length > 0 ? (
              <ol className="mt-3 max-h-52 overflow-y-auto text-xs space-y-1">
                {run.events.slice(-40).map((e, i) => (
                  <li key={i} className="flex gap-2">
                    <span className="text-[10px] font-mono uppercase text-zinc-400 w-20 shrink-0">
                      {e.kind}
                    </span>
                    <span className="text-zinc-700 dark:text-zinc-300">
                      {e.message}
                    </span>
                  </li>
                ))}
              </ol>
            ) : null}
          </>
        ) : (
          <p className="mt-2 text-sm text-zinc-500">
            No sweep yet. Import institutions with a website, then sweep to
            find each bank&apos;s debt-investor page.
          </p>
        )}
      </div>

      <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 overflow-hidden">
        <header className="px-5 py-3 border-b border-zinc-200 dark:border-zinc-800">
          <div className="flex items-baseline justify-between gap-3">
            <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
              Candidate sources
            </h2>
            <span className="text-xs text-zinc-500">
              {pending.length} awaiting you · {decided.length} decided
            </span>
          </div>
          <p className="mt-1 text-xs text-zinc-500">
            Approving registers the page as a crawl source, with its allowlist
            pinned to that host. Every verdict is kept in{" "}
            <Link
              href="/datasets/ds_ir_page_relevance"
              className="underline hover:text-zinc-900 dark:hover:text-zinc-50"
            >
              the IR-page feedback dataset
            </Link>{" "}
            to train the classifier that ranks the next sweep.
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <input
              value={reviewer}
              onChange={(e) => setReviewer(e.target.value)}
              placeholder="Your name"
              className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 text-xs w-32"
            />
            <button
              type="button"
              onClick={selectBestPerBank}
              disabled={pending.length === 0}
              className="text-xs px-2 py-1 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900 disabled:opacity-50"
            >
              Select best per bank
            </button>
            <button
              type="button"
              onClick={selectRest}
              disabled={pending.length === 0}
              className="text-xs px-2 py-1 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900 disabled:opacity-50"
            >
              Select the rest
            </button>
            <button
              type="button"
              onClick={() => setSelected(new Set())}
              disabled={selected.size === 0}
              className="text-xs px-2 py-1 rounded-md text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50 disabled:opacity-50"
            >
              Clear
            </button>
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
          {message ? (
            <p className="mt-2 text-sm text-zinc-700 dark:text-zinc-300">
              {message}
            </p>
          ) : null}
        </header>

        {candidates.length === 0 ? (
          <p className="px-5 py-10 text-sm text-zinc-500 text-center">
            {live
              ? "Nothing proposed yet — pages appear as the sweep visits each bank."
              : "No candidate pages."}
          </p>
        ) : (
          <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
            {[...pending, ...decided].map((c) => (
              <li key={c.id} className="px-5 py-4 flex items-start gap-3">
                {c.status === "pending" ? (
                  <input
                    type="checkbox"
                    checked={selected.has(c.id)}
                    onChange={() => toggle(c.id)}
                    className="mt-1.5"
                    aria-label={`Select ${c.url}`}
                  />
                ) : (
                  <span className="w-3.5" />
                )}
                <div className="min-w-0 flex-1">
                <div className="flex items-baseline justify-between gap-3">
                  <p className="text-sm text-zinc-900 dark:text-zinc-50 truncate">
                    {c.institutionName}
                    {c.title ? (
                      <span className="text-zinc-500"> — {c.title}</span>
                    ) : null}
                  </p>
                  <span
                    className={`shrink-0 text-xs px-2 py-0.5 rounded-full ${scoreTone(c.score)}`}
                  >
                    {Math.round(c.score * 100)}%
                  </span>
                </div>
                <a
                  href={c.url}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="mt-0.5 block text-[11px] font-mono text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200 truncate"
                >
                  {c.url}
                </a>
                {c.signals.length > 0 ? (
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {c.signals.map((s) => (
                      <span
                        key={s}
                        className="text-[10px] px-1.5 py-0.5 rounded bg-sky-100 text-sky-900 dark:bg-sky-950/50 dark:text-sky-200"
                      >
                        {s}
                      </span>
                    ))}
                  </div>
                ) : null}
                <p className="mt-1.5 text-xs text-zinc-600 dark:text-zinc-400">
                  {c.pdfLinkCount} PDF link{c.pdfLinkCount === 1 ? "" : "s"} ·
                  scored by {c.scoredBy}
                </p>

                {c.status === "pending" ? (
                  <div className="mt-3 space-y-2">
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => decide(c, "approved")}
                        className="text-xs px-2.5 py-1 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white disabled:opacity-50"
                      >
                        Approve as source
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => decide(c, "rejected")}
                        className="text-xs px-2.5 py-1 rounded-md border border-red-300 dark:border-red-900/60 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50"
                      >
                        Reject
                      </button>
                    </div>
                    <div className="flex items-center gap-2">
                      <input
                        value={alternatives[c.id] ?? ""}
                        onChange={(e) =>
                          setAlternatives((prev) => ({
                            ...prev,
                            [c.id]: e.target.value,
                          }))
                        }
                        placeholder="Know a better page for this bank? paste its URL"
                        className="flex-1 min-w-40 rounded-md border border-sky-300 dark:border-sky-900/60 bg-white dark:bg-zinc-950 px-2 py-1 text-xs"
                      />
                      <button
                        type="button"
                        disabled={busy || !(alternatives[c.id] ?? "").trim()}
                        onClick={() => decide(c, "rejected", alternatives[c.id])}
                        className="shrink-0 text-xs px-2.5 py-1 rounded-md bg-sky-600 hover:bg-sky-700 text-white disabled:opacity-50"
                      >
                        Use this instead
                      </button>
                    </div>
                  </div>
                ) : (
                  <p
                    className={`mt-2 text-sm ${
                      c.status === "approved"
                        ? "text-emerald-700 dark:text-emerald-300"
                        : "text-red-700 dark:text-red-300"
                    }`}
                  >
                    {c.status === "approved" ? "Approved" : "Rejected"} by{" "}
                    {c.reviewer}
                    {c.supersededByUrl ? (
                      <span className="block text-[11px] text-sky-700 dark:text-sky-300 mt-0.5">
                        replaced with {c.supersededByUrl}
                      </span>
                    ) : null}
                    {c.suppliedByReviewer ? (
                      <span className="block text-[11px] text-sky-700 dark:text-sky-300 mt-0.5">
                        supplied by the reviewer
                      </span>
                    ) : null}
                    {c.createdSourceId ? (
                      <span className="text-zinc-500">
                        {" "}
                        · source {c.createdSourceId}
                      </span>
                    ) : null}
                  </p>
                )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
