import Link from "next/link";

import { LedgerHeadPanel } from "@/components/ledger-head";
import { PageHeader } from "@/components/page-header";
import { ProjectScopeNote } from "@/components/project-scope-note";
import { VoidRunButton } from "@/components/void-run-button";
import { getProjectScope, projectName } from "@/lib/active-project";
import { api, type LedgerHead } from "@/lib/api";

export default async function RunsPage() {
  let runs: Awaited<ReturnType<typeof api.runs>> = [];
  let error: string | null = null;
  const { projects, active } = await getProjectScope();
  try {
    runs = await api.runs(active?.id);
  } catch (e) {
    error = e instanceof Error ? e.message : "Unknown error";
  }
  const head: LedgerHead | null = error
    ? null
    : await api.ledgerHead().catch(() => null);

  return (
    <div className="flex flex-col">
      <PageHeader
        title="Runs"
        description="Auditable execution history. Each run records workflow version, adapter version, decision, confidence, sources, and timestamp. Runs are never deleted: a run that shouldn't count is voided and stays on record."
      />
      <section className="px-8 py-6 space-y-3 max-w-3xl">
        <ProjectScopeNote active={active} what="runs" />
        {head ? <LedgerHeadPanel head={head} /> : null}
        {error ? (
          <div className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900 p-4 text-sm text-amber-900 dark:text-amber-200">
            Backend unreachable — start the FastAPI server on :8001. ({error})
          </div>
        ) : runs.length === 0 ? (
          <p className="text-sm text-zinc-500">No runs yet.</p>
        ) : (
          [...runs]
            .sort((a, b) => b.startedAt.localeCompare(a.startedAt))
            .map((r) => (
              <div
                key={r.id}
                className="relative rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 hover:border-zinc-300 dark:hover:border-zinc-700 transition-colors"
              >
                <Link
                  href={`/runs/${r.id}`}
                  className="block p-5 pr-20"
                >
                  <div className="flex items-baseline gap-3">
                    <span className="font-mono text-xs text-zinc-500">
                      {r.id}
                    </span>
                    <span className="text-xs text-zinc-500">{r.status}</span>
                    {r.purpose === "test" ? (
                      <span className="text-xs px-2 py-0.5 rounded-full bg-sky-100 text-sky-900 dark:bg-sky-950/50 dark:text-sky-200">
                        test run
                      </span>
                    ) : null}
                    {r.initiator ? (
                      <span className="text-xs text-zinc-500">
                        started by {r.initiator}
                      </span>
                    ) : null}
                    {active || !r.projectId ? null : (
                      <span className="text-xs text-zinc-500">
                        · {projectName(projects, r.projectId)}
                      </span>
                    )}
                    {r.status === "awaiting_review" ? (
                      <span className="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-900 dark:bg-amber-950/50 dark:text-amber-200">
                        needs your sign-off
                      </span>
                    ) : null}
                    {r.review ? (
                      <span className="text-xs text-zinc-500">
                        {r.review.decision === "approved"
                          ? "approved"
                          : "rejected"}{" "}
                        by {r.review.reviewer}
                      </span>
                    ) : null}
                  </div>
                  {r.output ? (
                    <>
                      <p className="mt-2 text-sm text-zinc-900 dark:text-zinc-50">
                        {r.output.decision}{" "}
                        <span className="text-zinc-500">
                          {r.output.confidence === null
                            ? "(confidence not measured)"
                            : `(${Math.round(r.output.confidence * 100)}% confidence)`}
                        </span>
                      </p>
                      <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400 line-clamp-2">
                        {r.output.explanation}
                      </p>
                      <p className="mt-2 text-xs text-zinc-500">
                        {r.trace.length} step{r.trace.length === 1 ? "" : "s"} · Open run →
                      </p>
                    </>
                  ) : r.status === "awaiting_review" ? (
                    <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
                      Parked at a Human Review node after {r.trace.length} step
                      {r.trace.length === 1 ? "" : "s"} — open to approve or
                      reject.
                    </p>
                  ) : (
                    <p className="mt-2 text-sm text-zinc-500">No output yet.</p>
                  )}
                </Link>
                <div className="absolute top-3 right-3">
                  <VoidRunButton id={r.id} />
                </div>
              </div>
            ))
        )}
      </section>
    </div>
  );
}
