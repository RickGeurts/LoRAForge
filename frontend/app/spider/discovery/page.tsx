import Link from "next/link";

import { DiscoveryView } from "@/components/discovery-view";
import { PageHeader } from "@/components/page-header";
import { api, type DiscoveryRun, type Institution } from "@/lib/api";

export default async function DiscoveryPage() {
  let institutions: Institution[] = [];
  let latest: DiscoveryRun | null = null;
  let error: string | null = null;
  try {
    const [insts, runs] = await Promise.all([
      api.institutions(),
      api.discoveryRuns(),
    ]);
    institutions = insts;
    latest =
      [...runs].sort((a, b) => b.startedAt.localeCompare(a.startedAt))[0] ??
      null;
  } catch (e) {
    error = e instanceof Error ? e.message : "Unknown error";
  }

  return (
    <div className="flex flex-col">
      <PageHeader
        title="Source discovery"
        description="Find each bank's debt-investor page. The sweep visits a bank's own website, proposes the pages that look like a prospectus index, and waits for your verdict — approving one registers it as a crawl source."
      />
      <div className="px-8 pt-3 pb-2">
        <Link
          href="/spider"
          className="text-sm text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
        >
          ← Sources & crawls
        </Link>
      </div>
      <section className="px-8 py-4 max-w-4xl">
        {error ? (
          <div className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900 p-4 text-sm text-amber-900 dark:text-amber-200">
            Backend unreachable — start the FastAPI server on :8001. ({error})
          </div>
        ) : (
          <DiscoveryView
            initialInstitutions={institutions}
            initialRun={latest}
          />
        )}
      </section>
    </div>
  );
}
