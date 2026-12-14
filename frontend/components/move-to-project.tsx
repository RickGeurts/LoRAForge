"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { api, type Project, type ProjectItemKind } from "@/lib/api";

/**
 * Move one item to another project. The backend refuses moves that
 * would break a failure-ontology binding and says why; that message is
 * shown as-is.
 */
export function MoveToProject({
  kind,
  id,
  projectId,
  projects,
}: {
  kind: ProjectItemKind;
  id: string;
  projectId: string | null;
  projects: Pick<Project, "id" | "name">[];
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const noneLabel = kind === "failure_ontology" ? "Shared (all projects)" : "No project";

  const onChange = async (value: string) => {
    setBusy(true);
    setError(null);
    try {
      await api.moveToProject(kind, id, value || null);
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Move failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <span className="inline-flex flex-col gap-1">
      <label className="inline-flex items-center gap-2 text-xs text-zinc-500">
        Project
        <select
          value={projectId ?? ""}
          disabled={busy}
          onChange={(e) => onChange(e.target.value)}
          className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-xs text-zinc-900 dark:text-zinc-50 disabled:opacity-50"
        >
          <option value="">{noneLabel}</option>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      {error ? (
        <span className="max-w-md text-xs text-red-700 dark:text-red-300">{error}</span>
      ) : null}
    </span>
  );
}
