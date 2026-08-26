"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { api, type CrawlSource } from "@/lib/api";

/**
 * Register or retune a governed crawl source.
 *
 * The allowlist is the containment boundary for the whole feature, so it
 * is a first-class field rather than an advanced option: leaving it
 * blank means "the root URL's own host", never "follow links anywhere".
 *
 * Pass `source` to edit in place. Depth, page budget, and relevance floor
 * are the dials that get turned between crawls, so editing keeps the same
 * source id rather than orphaning its crawl history.
 */
export function CrawlSourceForm({
  source,
  onDone,
}: {
  source?: CrawlSource;
  onDone?: () => void;
} = {}) {
  const editing = source !== undefined;
  const router = useRouter();
  const [open, setOpen] = useState(editing);
  const [name, setName] = useState(source?.name ?? "");
  const [rootUrl, setRootUrl] = useState(source?.rootUrl ?? "");
  const [domains, setDomains] = useState(
    source ? source.allowedDomains.join(", ") : "",
  );
  const [maxDepth, setMaxDepth] = useState(source?.maxDepth ?? 2);
  const [maxPages, setMaxPages] = useState(source?.maxPages ?? 100);
  const [delaySeconds, setDelaySeconds] = useState(source?.delaySeconds ?? 1);
  const [relevanceFloor, setRelevanceFloor] = useState(
    Math.round((source?.relevanceFloor ?? 0.25) * 100),
  );
  const [notes, setNotes] = useState(source?.notes ?? "");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reset = () => {
    if (editing) return;
    setName("");
    setRootUrl("");
    setDomains("");
    setMaxDepth(2);
    setMaxPages(100);
    setDelaySeconds(1);
    setRelevanceFloor(25);
    setNotes("");
    setError(null);
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    const payload = {
      name: name.trim(),
      rootUrl: rootUrl.trim(),
      allowedDomains: domains
        .split(/[\s,]+/)
        .map((d) => d.trim())
        .filter(Boolean),
      maxDepth,
      maxPages,
      delaySeconds,
      relevanceFloor: relevanceFloor / 100,
      notes: notes.trim(),
    };
    try {
      if (source) await api.updateCrawlSource(source.id, payload);
      else await api.createCrawlSource(payload);
      reset();
      setOpen(false);
      onDone?.();
      router.refresh();
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : `Could not ${editing ? "update" : "add"} the source.`,
      );
      setSubmitting(false);
      return;
    }
    setSubmitting(false);
  };

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="text-sm px-3 py-1.5 rounded-md bg-zinc-900 dark:bg-zinc-50 text-white dark:text-zinc-900 hover:opacity-90 transition-opacity"
      >
        Add source
      </button>
    );
  }

  return (
    <form
      onSubmit={submit}
      className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-5 space-y-4"
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="flex flex-col gap-1">
          <span className="text-xs uppercase tracking-wide text-zinc-500">
            Name
          </span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. ACME Bank — debt investor relations"
            className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1.5 text-sm"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-xs uppercase tracking-wide text-zinc-500">
            Root URL
          </span>
          <input
            value={rootUrl}
            onChange={(e) => setRootUrl(e.target.value)}
            required
            placeholder="https://www.example.com/investors/debt"
            className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1.5 text-sm font-mono"
          />
        </label>
      </div>

      <label className="flex flex-col gap-1">
        <span className="text-xs uppercase tracking-wide text-zinc-500">
          Allowed domains
        </span>
        <input
          value={domains}
          onChange={(e) => setDomains(e.target.value)}
          placeholder="example.com, ir.example.com  (blank = the root URL's host only)"
          className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1.5 text-sm font-mono"
        />
        <span className="text-[11px] text-zinc-500">
          The spider follows links only into these hosts (and their
          subdomains). Everything else is ignored.
        </span>
      </label>

      <div className="grid gap-4 sm:grid-cols-3">
        <label className="flex flex-col gap-1">
          <span className="text-xs uppercase tracking-wide text-zinc-500">
            Max depth
          </span>
          <input
            type="number"
            min={0}
            max={6}
            value={maxDepth}
            onChange={(e) => setMaxDepth(Number(e.target.value))}
            className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1.5 text-sm"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-xs uppercase tracking-wide text-zinc-500">
            Max pages
          </span>
          <input
            type="number"
            min={1}
            max={2000}
            value={maxPages}
            onChange={(e) => setMaxPages(Number(e.target.value))}
            className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1.5 text-sm"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-xs uppercase tracking-wide text-zinc-500">
            Delay (seconds)
          </span>
          <input
            type="number"
            min={0.5}
            max={30}
            step={0.5}
            value={delaySeconds}
            onChange={(e) => setDelaySeconds(Number(e.target.value))}
            className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1.5 text-sm"
          />
        </label>
      </div>

      <label className="flex flex-col gap-1">
        <span className="text-xs uppercase tracking-wide text-zinc-500">
          Relevance floor: {relevanceFloor}%
        </span>
        <input
          type="range"
          min={0}
          max={80}
          step={5}
          value={relevanceFloor}
          onChange={(e) => setRelevanceFloor(Number(e.target.value))}
          className="accent-zinc-900 dark:accent-zinc-100"
        />
        <span className="text-[11px] text-zinc-500">
          Documents scoring below this stay out of the review queue — covered
          bonds, transaction documents, annual reports. They are still recorded
          and can be revealed on the crawl page, so a false negative is
          recoverable. Set to 0% to queue everything.
        </span>
      </label>

      <label className="flex flex-col gap-1">
        <span className="text-xs uppercase tracking-wide text-zinc-500">
          Notes (optional)
        </span>
        <input
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          placeholder="Why this source is in scope"
          className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1.5 text-sm"
        />
      </label>

      {error ? (
        <p className="text-sm text-red-700 dark:text-red-300">{error}</p>
      ) : null}

      <div className="flex items-center gap-2">
        <button
          type="submit"
          disabled={submitting}
          className="text-sm px-3 py-1.5 rounded-md bg-zinc-900 dark:bg-zinc-50 text-white dark:text-zinc-900 hover:opacity-90 disabled:opacity-50"
        >
          {submitting
            ? editing
              ? "Saving…"
              : "Adding…"
            : editing
              ? "Save changes"
              : "Add source"}
        </button>
        <button
          type="button"
          onClick={() => {
            reset();
            setOpen(false);
            onDone?.();
          }}
          disabled={submitting}
          className="text-sm px-3 py-1.5 rounded-md text-zinc-600 dark:text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-900 disabled:opacity-50"
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
