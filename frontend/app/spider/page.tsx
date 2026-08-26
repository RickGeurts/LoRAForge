import Link from "next/link";

import { CrawlSourceForm } from "@/components/crawl-source-form";
import {
  CrawlLaunchButton,
  DeleteSourceButton,
  EditSourceButton,
} from "@/components/crawl-launch-button";
import { PageHeader } from "@/components/page-header";
import { api, type CrawlRun } from "@/lib/api";

const STATUS_TONE: Record<CrawlRun["status"], string> = {
  completed:
    "bg-green-100 text-green-800 dark:bg-green-950/40 dark:text-green-300",
  running: "bg-sky-100 text-sky-800 dark:bg-sky-950/40 dark:text-sky-300",
  queued: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300",
  stopped:
    "bg-amber-100 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300",
  failed: "bg-red-100 text-red-800 dark:bg-red-950/40 dark:text-red-300",
};

function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default async function SpiderPage() {
  let sources: Awaited<ReturnType<typeof api.crawlSources>> = [];
  let runs: Awaited<ReturnType<typeof api.crawlRuns>> = [];
  let pendingCount = 0;
  let error: string | null = null;
  try {
    [sources, runs] = await Promise.all([api.crawlSources(), api.crawlRuns()]);
    pendingCount = (await api.candidates({ status: "pending" })).length;
  } catch (e) {
    error = e instanceof Error ? e.message : "Unknown error";
  }

  const recentRuns = [...runs]
    .sort((a, b) => b.startedAt.localeCompare(a.startedAt))
    .slice(0, 10);

  return (
    <div className="flex flex-col">
      <PageHeader
        title="Spider"
        description="Discover prospectuses on registered sources. The crawler runs unattended within an explicit domain allowlist; every document it finds waits for your approval before entering a dataset."
      />

      <section className="px-8 py-6 space-y-6 max-w-4xl">
        {error ? (
          <div className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900 p-4 text-sm text-amber-900 dark:text-amber-200">
            Backend unreachable — start the FastAPI server on :8001. ({error})
          </div>
        ) : null}

        {pendingCount > 0 ? (
          <div className="rounded-lg border border-amber-300 dark:border-amber-800/60 bg-amber-50 dark:bg-amber-950/20 px-5 py-3 text-sm text-amber-900 dark:text-amber-200">
            {pendingCount} document{pendingCount === 1 ? "" : "s"} awaiting your
            review across all crawls.
          </div>
        ) : null}

        <div>
          <div className="flex items-baseline justify-between gap-3 mb-3">
            <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
              Sources
            </h2>
            <div className="flex items-center gap-2">
              <Link
                href="/spider/discovery"
                className="text-sm px-3 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900 transition-colors"
              >
                Discover sources
              </Link>
              <CrawlSourceForm />
            </div>
          </div>

          {sources.length === 0 ? (
            <p className="text-sm text-zinc-500">
              No sources registered. Add an issuer IR page, an exchange listing
              index, or a regulator publication feed to begin.
            </p>
          ) : (
            <ul className="space-y-2">
              {sources.map((s) => (
                <li
                  key={s.id}
                  className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-4"
                >
                  <div className="flex items-baseline justify-between gap-3">
                    <p className="text-sm text-zinc-900 dark:text-zinc-50">
                      {s.name}
                    </p>
                    <div className="flex items-center gap-2 shrink-0">
                      <CrawlLaunchButton sourceId={s.id} sourceName={s.name} />
                      <EditSourceButton source={s} />
                      <DeleteSourceButton
                        sourceId={s.id}
                        sourceName={s.name}
                      />
                    </div>
                  </div>
                  <p className="mt-1 text-[11px] font-mono text-zinc-500 truncate">
                    {s.rootUrl}
                  </p>
                  <p className="mt-1.5 text-xs text-zinc-600 dark:text-zinc-400">
                    allowed: {s.allowedDomains.join(", ")} · depth {s.maxDepth} ·
                    max {s.maxPages} pages · {s.delaySeconds}s delay · floor{" "}
                    {Math.round(s.relevanceFloor * 100)}%
                  </p>
                  {s.notes ? (
                    <p className="mt-1 text-xs text-zinc-500">{s.notes}</p>
                  ) : null}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div>
          <h2 className="font-medium text-zinc-900 dark:text-zinc-50 mb-3">
            Recent crawls
          </h2>
          {recentRuns.length === 0 ? (
            <p className="text-sm text-zinc-500">No crawls yet.</p>
          ) : (
            <ul className="space-y-2">
              {recentRuns.map((r) => (
                <li key={r.id}>
                  <Link
                    href={`/spider/runs/${r.id}`}
                    className="block rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 hover:border-zinc-300 dark:hover:border-zinc-700 p-4 transition-colors"
                  >
                    <div className="flex items-baseline justify-between gap-3">
                      <p className="text-sm text-zinc-900 dark:text-zinc-50">
                        {r.sourceName}
                      </p>
                      <span
                        className={`text-xs px-2 py-0.5 rounded-full shrink-0 ${STATUS_TONE[r.status]}`}
                      >
                        {r.status}
                      </span>
                    </div>
                    <p className="mt-1.5 text-xs text-zinc-600 dark:text-zinc-400">
                      {r.pagesVisited} page{r.pagesVisited === 1 ? "" : "s"} ·{" "}
                      {r.candidatesFound} document
                      {r.candidatesFound === 1 ? "" : "s"} found ·{" "}
                      {formatDateTime(r.startedAt)}
                    </p>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
    </div>
  );
}
