import Link from "next/link";
import { notFound } from "next/navigation";

import { CrawlLiveView } from "@/components/crawl-live-view";
import { PageHeader } from "@/components/page-header";
import { api } from "@/lib/api";

export default async function CrawlRunPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  let run: Awaited<ReturnType<typeof api.crawlRun>>;
  try {
    run = await api.crawlRun(id);
  } catch (e) {
    if (e instanceof Error && /404/.test(e.message)) notFound();
    throw e;
  }

  return (
    <div className="flex flex-col">
      <PageHeader
        title={`Crawl ${run.id}`}
        description={`${run.sourceName} · started ${new Date(
          run.startedAt,
        ).toLocaleString()}`}
      />
      <div className="px-8 pt-3 pb-2">
        <Link
          href="/spider"
          className="text-sm text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
        >
          ← All sources & crawls
        </Link>
      </div>
      <section className="px-8 py-4 max-w-4xl">
        <CrawlLiveView initialRun={run} />
      </section>
    </div>
  );
}
