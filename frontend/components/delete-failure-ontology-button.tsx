"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { api } from "@/lib/api";

export function DeleteFailureOntologyButton({ id, name }: { id: string; name: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);

  const onClick = async () => {
    if (
      !window.confirm(
        `Delete failure ontology "${name}"? Past review tags keep their own copy of the labels.`,
      )
    ) {
      return;
    }
    setBusy(true);
    try {
      await api.deleteFailureOntology(id);
      router.push("/failure-ontologies");
    } catch (err) {
      window.alert(err instanceof Error ? `Delete failed: ${err.message}` : "Delete failed.");
      setBusy(false);
    }
  };

  return (
    <button
      type="button"
      onClick={onClick}
      disabled={busy}
      className="text-sm px-3 py-1.5 rounded-md border border-red-300 dark:border-red-900 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50"
    >
      {busy ? "Deleting…" : "Delete ontology"}
    </button>
  );
}
