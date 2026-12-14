"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { api } from "@/lib/api";
import { useActingAs } from "@/lib/acting-as";

/**
 * Withdraw a run without deleting it.
 *
 * Runs are append-only: a voided run stays stored, chained in the ledger
 * and exportable, marked with who voided it and why. It drops out of the
 * runs list and can no longer be reviewed.
 */
export function VoidRunButton({ id }: { id: string }) {
  const router = useRouter();
  const [actingAs, setActingAs] = useActingAs();
  const [submitting, setSubmitting] = useState(false);

  const onClick = async (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    let actor = actingAs.trim();
    if (!actor) {
      actor = (window.prompt("Your name (recorded as who voided this run):") ?? "").trim();
      if (!actor) return;
      setActingAs(actor);
    }
    const reason = (
      window.prompt(
        `Void run ${id}? It stays in the audit trail, marked void. Why is it being voided?`,
      ) ?? ""
    ).trim();
    if (!reason) return;
    setSubmitting(true);
    try {
      await api.voidRun(id, { actor, reason });
      router.refresh();
    } catch (err) {
      window.alert(
        err instanceof Error ? `Void failed: ${err.message}` : "Void failed.",
      );
      setSubmitting(false);
    }
  };

  return (
    <button
      type="button"
      onClick={onClick}
      disabled={submitting}
      title="Withdraw this run. It is kept and stays in the ledger."
      className="text-xs px-2 py-1 rounded-md text-zinc-500 hover:text-red-700 dark:hover:text-red-400 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50 transition-colors"
    >
      {submitting ? "Voiding…" : "Void"}
    </button>
  );
}
