"use client";

import { useState } from "react";

import type { LedgerHead } from "@/lib/api";

/**
 * The ledger's chain head, to file outside LoRA Forge.
 *
 * Every run recorded, reviewed or voided and every adapter status change
 * is chained here. A copy of this value kept elsewhere (case file, email)
 * shows later that history up to it was not rewritten.
 */
export function LedgerHeadPanel({ head }: { head: LedgerHead }) {
  const [copied, setCopied] = useState(false);
  const ok = head.chain.verified;
  const text = `LoRA Forge ledger head #${head.seq} ${head.entryHash} (${head.at ?? "empty"})`;

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div
      className={`rounded-lg border p-4 text-sm ${
        ok
          ? "border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950"
          : "border-red-300 dark:border-red-900/60 bg-red-50 dark:bg-red-950/20"
      }`}
    >
      <div className="flex items-baseline justify-between gap-3 flex-wrap">
        <span className="font-medium text-zinc-900 dark:text-zinc-50">
          Ledger {ok ? "intact" : "BROKEN"} · {head.chain.entries} entries
        </span>
        <button
          type="button"
          onClick={copy}
          className="text-xs px-2 py-1 rounded-md border border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-900"
        >
          {copied ? "Copied" : "Copy chain head"}
        </button>
      </div>
      <p className="mt-1 font-mono text-[11px] text-zinc-500 break-all">
        #{head.seq} {head.entryHash}
      </p>
      <p className="mt-1 text-xs text-zinc-600 dark:text-zinc-400">
        {ok ? head.note : head.chain.note}
      </p>
    </div>
  );
}
