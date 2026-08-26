"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { api, type CrawlSource } from "@/lib/api";
import { CrawlSourceForm } from "@/components/crawl-source-form";

export function CrawlLaunchButton({
  sourceId,
  sourceName,
}: {
  sourceId: string;
  sourceName: string;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);

  const start = async () => {
    setBusy(true);
    try {
      const run = await api.startCrawl(sourceId);
      router.push(`/spider/runs/${run.id}`);
    } catch (err) {
      window.alert(
        err instanceof Error
          ? `Could not start the crawl: ${err.message}`
          : `Could not start a crawl of ${sourceName}.`,
      );
      setBusy(false);
    }
  };

  return (
    <button
      type="button"
      onClick={start}
      disabled={busy}
      className="text-xs px-2.5 py-1 rounded-md bg-zinc-900 dark:bg-zinc-50 text-white dark:text-zinc-900 hover:opacity-90 disabled:opacity-50 transition-opacity"
    >
      {busy ? "Starting…" : "Crawl now"}
    </button>
  );
}

export function DeleteSourceButton({
  sourceId,
  sourceName,
}: {
  sourceId: string;
  sourceName: string;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);

  const remove = async () => {
    if (!window.confirm(`Remove source "${sourceName}"?`)) return;
    setBusy(true);
    try {
      await api.deleteCrawlSource(sourceId);
      router.refresh();
    } catch (err) {
      window.alert(err instanceof Error ? err.message : "Delete failed.");
      setBusy(false);
    }
  };

  return (
    <button
      type="button"
      onClick={remove}
      disabled={busy}
      className="text-xs px-2 py-1 rounded-md text-zinc-500 hover:text-red-700 dark:hover:text-red-400 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50 transition-colors"
    >
      {busy ? "Removing…" : "Remove"}
    </button>
  );
}

/**
 * Reveals the source form in edit mode, in place in the source list.
 *
 * Separate from the list itself because the list is a server component
 * and this needs local open/closed state.
 */
export function EditSourceButton({ source }: { source: CrawlSource }) {
  const [open, setOpen] = useState(false);

  if (open) {
    return (
      <div className="mt-3">
        <CrawlSourceForm source={source} onDone={() => setOpen(false)} />
      </div>
    );
  }

  return (
    <button
      type="button"
      onClick={() => setOpen(true)}
      className="text-xs px-2 py-1 rounded-md text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50 hover:bg-zinc-100 dark:hover:bg-zinc-900 transition-colors"
    >
      Edit
    </button>
  );
}
