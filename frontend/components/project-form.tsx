"use client";

import { Trash2 } from "lucide-react";
import { useState } from "react";
import { useRouter } from "next/navigation";

import { api, type Project } from "@/lib/api";
import { setActiveProject } from "@/lib/project-actions";

const input =
  "mt-1 block w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5 text-sm text-zinc-900 dark:text-zinc-50";

/** Create a project (no `project`) or edit one. */
export function ProjectForm({ project }: { project?: Project }) {
  const router = useRouter();
  const [name, setName] = useState(project?.name ?? "");
  const [context, setContext] = useState(project?.context ?? "");
  const [description, setDescription] = useState(project?.description ?? "");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const payload = { name: name.trim(), context, description };
      if (project) {
        await api.updateProject(project.id, payload);
        setSaved(true);
        router.refresh();
      } else {
        const created = await api.createProject(payload);
        // A new project is where the analyst is about to work.
        await setActiveProject(created.id);
        router.push(`/projects/${created.id}`);
        return;
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Save failed.");
    }
    setBusy(false);
  };

  return (
    <form
      onSubmit={submit}
      className="rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 p-5 space-y-3"
    >
      {project ? null : (
        <h2 className="text-sm font-medium text-zinc-900 dark:text-zinc-50">New project</h2>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="text-xs uppercase tracking-wide text-zinc-500">
          Name
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. MREL assessment 2027"
            className={input}
          />
        </label>
        <label className="text-xs uppercase tracking-wide text-zinc-500">
          Context
          <input
            value={context}
            onChange={(e) => setContext(e.target.value)}
            placeholder="e.g. ResolutionCo plc, resolution group A"
            className={input}
          />
        </label>
      </div>
      <label className="block text-xs uppercase tracking-wide text-zinc-500">
        Description
        <textarea
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          rows={2}
          placeholder="What this workstream decides, and for whom."
          className={input}
        />
      </label>
      <div className="flex items-center gap-3">
        <button
          type="submit"
          disabled={busy || !name.trim()}
          className="text-sm px-3 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90 disabled:opacity-50"
        >
          {busy ? "Saving…" : project ? "Save" : "Create project →"}
        </button>
        {saved ? <span className="text-sm text-zinc-500">Saved.</span> : null}
        {error ? <span className="text-sm text-red-700 dark:text-red-300">{error}</span> : null}
      </div>
    </form>
  );
}

export function DeleteProjectButton({ id, name }: { id: string; name: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const remove = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.deleteProject(id);
      await setActiveProject(null);
      router.push("/projects");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Delete failed.");
      setBusy(false);
      setConfirming(false);
    }
  };

  return (
    <span className="inline-flex flex-col items-end gap-1">
      {confirming ? (
        <span className="inline-flex items-center gap-2 text-sm">
          <span className="text-zinc-600 dark:text-zinc-400">Delete “{name}”?</span>
          <button
            type="button"
            onClick={remove}
            disabled={busy}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-red-600 text-white hover:opacity-90 disabled:opacity-50"
          >
            <Trash2 size={13} aria-hidden />
            Delete
          </button>
          <button
            type="button"
            onClick={() => setConfirming(false)}
            className="px-2 py-1 rounded-md border border-zinc-300 dark:border-zinc-700"
          >
            Cancel
          </button>
        </span>
      ) : (
        <button
          type="button"
          onClick={() => setConfirming(true)}
          className="inline-flex items-center gap-1.5 text-sm text-zinc-500 hover:text-red-700 dark:hover:text-red-300"
        >
          <Trash2 size={14} aria-hidden />
          Delete project
        </button>
      )}
      {error ? (
        <span className="max-w-md text-right text-xs text-red-700 dark:text-red-300">{error}</span>
      ) : null}
    </span>
  );
}

export function WorkInProjectButton({ id, active }: { id: string; active: boolean }) {
  const [busy, setBusy] = useState(false);
  if (active) {
    return <span className="text-xs text-zinc-500">Active in the sidebar</span>;
  }
  return (
    <button
      type="button"
      disabled={busy}
      onClick={async () => {
        setBusy(true);
        await setActiveProject(id);
        setBusy(false);
      }}
      className="text-sm px-3 py-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-900 disabled:opacity-50"
    >
      Work in this project
    </button>
  );
}
