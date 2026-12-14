"use client";

import { Archive, ArchiveRestore, Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { DeleteTaskButton } from "@/components/delete-task-button";
import { api, type Task, type TaskDraft } from "@/lib/api";
import { cardClass, inputClass, primaryButton, secondaryButton } from "@/lib/task-fields";

export function PublishPanel({ task, draft }: { task: Task; draft: TaskDraft }) {
  const router = useRouter();
  const [actor, setActor] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const next = (task.publishedVersion ?? 0) + 1;
  const nothing = !task.draft;

  const publish = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.publishTask(task.id, { actor: actor.trim(), note: note.trim() });
      setNote("");
      router.refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Publish failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-3 border-t border-zinc-200 dark:border-zinc-800 pt-4 text-sm">
      {draft.problems.length > 0 ? (
        <ul className="list-disc pl-5 text-red-700 dark:text-red-300">
          {draft.problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      ) : null}
      <div className="flex flex-wrap gap-3 items-end">
        <label className="flex flex-col gap-1 text-zinc-700 dark:text-zinc-300">
          Your name
          <input value={actor} onChange={(e) => setActor(e.target.value)} className={`${inputClass} w-44`} />
        </label>
        <label className="flex flex-col gap-1 flex-[1_1_320px] text-zinc-700 dark:text-zinc-300">
          Why this version (goes into the ledger)
          <input value={note} onChange={(e) => setNote(e.target.value)} className={`${inputClass} w-full`} />
        </label>
        <button
          type="button"
          onClick={publish}
          disabled={busy || nothing || !actor.trim() || draft.problems.length > 0 || Boolean(task.archivedAt)}
          className={primaryButton}
        >
          {busy ? "Publishing…" : `Publish v${next}`}
        </button>
      </div>
      {nothing ? (
        <p className="text-xs text-zinc-500">
          The working copy is the same as v{task.publishedVersion}. Edit the labels or the prompt to make a new version.
        </p>
      ) : null}
      {error ? <p className="text-red-700 dark:text-red-300">{error}</p> : null}
    </div>
  );
}

export function ArchiveControls({ task, canDelete }: { task: Task; canDelete: boolean }) {
  const router = useRouter();
  const [actor, setActor] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const archived = Boolean(task.archivedAt);

  const act = async () => {
    setBusy(true);
    setError(null);
    try {
      const payload = { actor: actor.trim(), reason: reason.trim() };
      if (archived) await api.restoreTask(task.id, payload);
      else await api.archiveTask(task.id, payload);
      setReason("");
      router.refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "That did not work.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`${cardClass} flex flex-col gap-4 text-sm`}>
      <h2 className="font-semibold text-zinc-900 dark:text-zinc-50">Remove this task</h2>
      <div className="flex flex-wrap items-center gap-3">
        {canDelete && !task.builtin ? (
          <DeleteTaskButton taskId={task.id} taskName={task.name} />
        ) : (
          <button type="button" disabled className={`${secondaryButton} cursor-not-allowed`}>
            <Trash2 size={14} aria-hidden />
            Delete
          </button>
        )}
        <span className="flex-[1_1_360px] text-zinc-700 dark:text-zinc-300">
          {task.builtin
            ? "Built-in tasks cannot be deleted."
            : canDelete
              ? "Nothing uses this task, so it can be deleted."
              : "Delete is only possible for a task nothing uses. Adapters, datasets, workflows or audit records point at this one, and deleting it would break their evidence."}
        </span>
      </div>
      <div className="flex flex-wrap items-end gap-3 border-t border-zinc-200 dark:border-zinc-800 pt-4">
        <label className="flex flex-col gap-1 text-zinc-700 dark:text-zinc-300">
          Your name
          <input value={actor} onChange={(e) => setActor(e.target.value)} className={`${inputClass} w-44`} />
        </label>
        <label className="flex flex-col gap-1 flex-[1_1_260px] text-zinc-700 dark:text-zinc-300">
          {archived ? "Note (optional)" : "Why (optional)"}
          <input value={reason} onChange={(e) => setReason(e.target.value)} className={`${inputClass} w-full`} />
        </label>
        <button type="button" onClick={act} disabled={busy || !actor.trim()} className={secondaryButton}>
          {archived ? <ArchiveRestore size={14} aria-hidden /> : <Archive size={14} aria-hidden />}
          {archived ? "Restore" : "Archive"}
        </button>
      </div>
      <p className="text-xs text-zinc-500">
        {archived
          ? `Archived by ${task.archivedBy ?? "?"}${task.archiveReason ? `: ${task.archiveReason}` : ""}. Restoring puts it back in the palette and the dataset form.`
          : "Archiving hides the task from the workflow palette and the New dataset form. Existing adapters, datasets and runs keep working. It is recorded in the ledger and can be undone."}
      </p>
      {error ? <p className="text-red-700 dark:text-red-300">{error}</p> : null}
    </div>
  );
}
