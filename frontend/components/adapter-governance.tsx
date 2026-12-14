"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { ADAPTER_TRANSITIONS, api, type Adapter, type LedgerEntry } from "@/lib/api";
import { useActingAs } from "@/lib/acting-as";

const VERB: Record<string, string> = {
  validated: "Validate",
  published: "Publish",
  deprecated: "Deprecate",
};

/**
 * Move an adapter through its governance statuses, on the record.
 *
 * Decision runs only use validated or published adapters. Each change
 * names who made it and what it rests on, and is chained in the ledger.
 * Statuses only move forward: a published adapter that should no longer
 * be used is deprecated, not un-published.
 */
export function AdapterGovernance({
  adapter,
  history,
}: {
  adapter: Adapter;
  history: LedgerEntry[];
}) {
  const router = useRouter();
  const [actingAs, setActingAs] = useActingAs();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const targets = ADAPTER_TRANSITIONS[adapter.status] ?? [];

  const change = async (status: string) => {
    const actor = actingAs.trim();
    if (!actor) {
      setError("Enter your name: the change is recorded against it.");
      return;
    }
    if (status !== "deprecated" && !note.trim()) {
      setError(`Say what this rests on (an evaluation, a review, a ticket).`);
      return;
    }
    setBusy(status);
    setError(null);
    try {
      await api.changeAdapterStatus(adapter.id, { status, actor, note: note.trim() });
      setNote("");
      router.refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Status change failed.");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 p-5 space-y-3">
      <h2 className="text-xs uppercase tracking-wide text-zinc-500">Governance</h2>
      <p className="text-sm text-zinc-700 dark:text-zinc-300">
        Status <span className="font-medium">{adapter.status}</span>.{" "}
        {adapter.status === "validated" || adapter.status === "published"
          ? "Decision runs may use this adapter."
          : adapter.status === "deprecated"
            ? "No run may use this adapter."
            : "Only test runs may use this adapter until someone validates it."}
      </p>
      {adapter.weightsSha256 ? (
        <p className="text-[11px] font-mono text-zinc-500 break-all">
          Weights sha256 {adapter.weightsSha256}
        </p>
      ) : null}
      {targets.length > 0 ? (
        <div className="space-y-2">
          <div className="grid gap-2 sm:grid-cols-[minmax(0,10rem)_1fr]">
            <input
              value={actingAs}
              onChange={(e) => setActingAs(e.target.value)}
              placeholder="Your name"
              aria-label="Your name"
              className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-sm"
            />
            <input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="What this rests on, e.g. held-out F1 0.91 reviewed in ticket IRT-12"
              aria-label="Basis for the change"
              className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-sm"
            />
          </div>
          <div className="flex gap-2 flex-wrap">
            {targets.map((t) => (
              <button
                key={t}
                type="button"
                disabled={busy !== null}
                onClick={() => change(t)}
                className={`text-sm px-3 py-1.5 rounded-md disabled:opacity-50 ${
                  t === "deprecated"
                    ? "border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-900"
                    : "bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90"
                }`}
              >
                {busy === t ? "Saving…" : VERB[t] ?? t}
              </button>
            ))}
          </div>
          {error ? (
            <p className="text-sm text-red-700 dark:text-red-400">{error}</p>
          ) : null}
        </div>
      ) : null}
      {history.length > 0 ? (
        <ul className="text-xs text-zinc-600 dark:text-zinc-400 space-y-1">
          {history.map((e) => (
            <li key={e.seq}>
              <span className="font-mono text-zinc-500">#{e.seq}</span>{" "}
              {new Date(e.at).toLocaleString()} · {e.actor} · {e.note}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-zinc-500 italic">No status changes on record yet.</p>
      )}
    </div>
  );
}
