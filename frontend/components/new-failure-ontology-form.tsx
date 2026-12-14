"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { api } from "@/lib/api";

export function NewFailureOntologyForm() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const created = await api.createFailureOntology({
        name: name.trim(),
        description: "",
        modes: [],
      });
      router.push(`/failure-ontologies/${created.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create it.");
      setBusy(false);
    }
  };

  return (
    <form
      onSubmit={submit}
      className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-4 flex flex-wrap items-center gap-2"
    >
      <input
        value={name}
        onChange={(e) => setName(e.target.value)}
        placeholder="e.g. FMI contingency plan review failures"
        disabled={busy}
        className="flex-1 min-w-[16rem] rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-sm"
      />
      <button
        type="submit"
        disabled={busy || !name.trim()}
        className="text-sm px-3 py-1.5 rounded-md bg-zinc-900 text-zinc-50 dark:bg-zinc-50 dark:text-zinc-900 hover:opacity-90 disabled:opacity-50"
      >
        {busy ? "Creating…" : "New ontology"}
      </button>
      {error ? <p className="w-full text-sm text-red-700 dark:text-red-300">{error}</p> : null}
    </form>
  );
}
