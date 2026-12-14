"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { api } from "@/lib/api";

export function NewFailureOntologyForm({
  projectId,
  projectName,
  generics = [],
}: {
  projectId: string | null;
  projectName: string | null;
  // Shared ontologies a new one can build on as a project layer.
  generics?: { id: string; name: string; version: string }[];
}) {
  const router = useRouter();
  const [name, setName] = useState("");
  // Owned by the active project by default: that's the "per project,
  // per workflow context" vocabulary. Shared is the explicit choice.
  const [shared, setShared] = useState(projectId === null);
  // A project's vocabulary starts on the generic layer by default, so it
  // tags in the shared base vocabulary from day one.
  const [extendsId, setExtendsId] = useState<string>(
    projectId !== null && generics.length > 0 ? generics[0].id : "",
  );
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
        projectId: shared ? null : projectId,
        extendsId: extendsId || null,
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
      className="rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 p-4 flex flex-wrap items-center gap-2"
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
        className="text-sm px-3 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90 disabled:opacity-50"
      >
        {busy ? "Creating…" : "New ontology"}
      </button>
      {projectId ? (
        <label className="w-full inline-flex items-center gap-2 text-xs text-zinc-500">
          <input
            type="checkbox"
            checked={shared}
            onChange={(e) => setShared(e.target.checked)}
            disabled={busy}
          />
          Share across all projects instead of keeping it in {projectName}
        </label>
      ) : (
        <p className="w-full text-xs text-zinc-500">
          No project selected: the ontology will be shared across all projects.
        </p>
      )}
      {generics.length > 0 ? (
        <label className="w-full inline-flex items-center gap-2 text-xs text-zinc-500">
          Build on
          <select
            value={extendsId}
            onChange={(e) => setExtendsId(e.target.value)}
            disabled={busy}
            className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-xs"
          >
            <option value="">nothing (a standalone or new generic layer)</option>
            {generics.map((g) => (
              <option key={g.id} value={g.id}>
                {g.name} v{g.version} (as a project layer)
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {error ? <p className="w-full text-sm text-red-700 dark:text-red-300">{error}</p> : null}
    </form>
  );
}
