"use client";

import { Pencil, Plus, Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { api, type Task, type UnmatchedAnswer } from "@/lib/api";
import {
  cardClass,
  inputClass,
  primaryButton,
  secondaryButton,
  toFields,
} from "@/lib/task-fields";

type Row = { key: number; label: string; definition: string; aliases: string };

function rowsFrom(task: Task): Row[] {
  return task.labels.map((label, i) => ({
    key: i,
    label,
    definition: task.labelDefinitions[label] ?? "",
    aliases: (task.labelAliases[label] ?? []).join(", "),
  }));
}

export function LabelEditor({
  task,
  publishedLabels,
}: {
  task: Task;
  // Labels in the latest published version; others are new in the draft.
  publishedLabels: string[];
}) {
  const router = useRouter();
  const [rows, setRows] = useState<Row[]>(() => rowsFrom(task));
  const [positive, setPositive] = useState<string | null>(task.positiveLabel);
  const [unmatched, setUnmatched] = useState<UnmatchedAnswer>(task.unmatchedAnswer);
  const [editing, setEditing] = useState<number | null>(null);
  const [nextKey, setNextKey] = useState(task.labels.length);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const locked = Boolean(task.archivedAt);

  const update = (key: number, patch: Partial<Row>) =>
    setRows((rs) => rs.map((r) => (r.key === key ? { ...r, ...patch } : r)));

  const add = () => {
    setRows((rs) => [...rs, { key: nextKey, label: "", definition: "", aliases: "" }]);
    setEditing(nextKey);
    setNextKey((k) => k + 1);
  };

  const remove = (row: Row) => {
    setRows((rs) => rs.filter((r) => r.key !== row.key));
    if (positive === row.label) setPositive(null);
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    setMessage(null);
    const labels = rows.map((r) => r.label.trim()).filter(Boolean);
    if (new Set(labels).size !== labels.length) {
      setError("Two labels have the same id.");
      setSaving(false);
      return;
    }
    const labelDefinitions: Record<string, string> = {};
    const labelAliases: Record<string, string[]> = {};
    for (const r of rows) {
      const id = r.label.trim();
      if (!id) continue;
      if (r.definition.trim()) labelDefinitions[id] = r.definition.trim();
      const spellings = r.aliases
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      if (spellings.length) labelAliases[id] = spellings;
    }
    try {
      await api.replaceTask(task.id, {
        ...toFields(task),
        labels,
        labelDefinitions,
        labelAliases,
        positiveLabel: positive && labels.includes(positive) ? positive : null,
        unmatchedAnswer: unmatched,
      });
      setEditing(null);
      setMessage(
        "Saved to the working copy. Runs and adapters keep using the published version until you publish these changes on the Versions tab.",
      );
      router.refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Save failed.");
    } finally {
      setSaving(false);
    }
  };

  if (task.kind !== "classifier") {
    return (
      <div className={cardClass}>
        <p className="text-sm text-zinc-600 dark:text-zinc-400">
          This is a generator task: it answers in free text, so it has no label
          set. Change its kind on the Edit screen to make it a classifier.
        </p>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-5">
      <div className={`${cardClass} flex flex-col gap-3`}>
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="font-semibold text-zinc-900 dark:text-zinc-50">Labels</h2>
          <span className="text-xs text-zinc-500">
            The only answers this task may give. Datasets map their values onto these.
          </span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm min-w-[720px]">
            <thead className="text-xs text-zinc-500 text-left">
              <tr>
                <th className="font-medium px-2 py-2 w-44">Label</th>
                <th className="font-medium px-2 py-2">Definition the analyst and the model both read</th>
                <th className="font-medium px-2 py-2 w-52">Also accept</th>
                <th className="font-medium px-2 py-2 w-20 text-center">Positive</th>
                <th className="px-2 py-2 w-24" />
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const isEditing = editing === r.key;
                const wasPublished = publishedLabels.includes(r.label);
                return (
                  <tr key={r.key} className="border-t border-zinc-200 dark:border-zinc-800 align-top">
                    <td className="px-2 py-2.5">
                      {isEditing ? (
                        <input
                          aria-label="Label id"
                          value={r.label}
                          onChange={(e) => update(r.key, { label: e.target.value })}
                          placeholder="e.g. needs_analysis"
                          className={`${inputClass} w-full font-mono`}
                        />
                      ) : (
                        <span className="text-xs px-2 py-0.5 rounded-full font-mono bg-brand-100 text-brand-900 dark:bg-brand-900/40 dark:text-brand-300">
                          {r.label || "(no id)"}
                        </span>
                      )}
                      {!wasPublished && r.label ? (
                        <div className="text-xs text-amber-700 dark:text-amber-300 mt-1">not yet published</div>
                      ) : null}
                    </td>
                    <td className="px-2 py-2.5">
                      {isEditing ? (
                        <textarea
                          aria-label={`Definition of ${r.label || "new label"}`}
                          value={r.definition}
                          onChange={(e) => update(r.key, { definition: e.target.value })}
                          rows={2}
                          className={`${inputClass} w-full`}
                        />
                      ) : r.definition ? (
                        <span className="text-zinc-700 dark:text-zinc-300">{r.definition}</span>
                      ) : (
                        <span className="text-amber-700 dark:text-amber-300">No definition yet</span>
                      )}
                    </td>
                    <td className="px-2 py-2.5">
                      {isEditing ? (
                        <input
                          aria-label={`Other spellings of ${r.label || "new label"}`}
                          value={r.aliases}
                          onChange={(e) => update(r.key, { aliases: e.target.value })}
                          placeholder="comma-separated"
                          className={`${inputClass} w-full font-mono`}
                        />
                      ) : (
                        <div className="flex flex-wrap gap-1">
                          {r.aliases
                            .split(",")
                            .map((s) => s.trim())
                            .filter(Boolean)
                            .map((s) => (
                              <span key={s} className="text-xs px-2 py-0.5 rounded-full font-mono bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                                {s}
                              </span>
                            ))}
                        </div>
                      )}
                    </td>
                    <td className="px-2 py-2.5 text-center">
                      <input
                        type="radio"
                        name="positive"
                        aria-label={`${r.label} is the positive label`}
                        checked={positive !== null && positive === r.label && r.label !== ""}
                        onChange={() => setPositive(r.label)}
                        disabled={locked || !r.label}
                      />
                    </td>
                    <td className="px-2 py-2.5">
                      <div className="flex gap-1 justify-end">
                        <button
                          type="button"
                          aria-label={`Edit ${r.label || "new label"}`}
                          onClick={() => setEditing(isEditing ? null : r.key)}
                          disabled={locked}
                          className={`${secondaryButton} px-2`}
                        >
                          <Pencil size={14} aria-hidden />
                        </button>
                        <button
                          type="button"
                          aria-label={`Remove ${r.label || "new label"}`}
                          onClick={() => remove(r)}
                          disabled={locked}
                          className="inline-flex items-center gap-1.5 text-sm px-2 py-1.5 rounded-md border border-red-300 dark:border-red-900 text-red-700 dark:text-red-300 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50"
                        >
                          <Trash2 size={14} aria-hidden />
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" onClick={add} disabled={locked} className={secondaryButton}>
            <Plus size={14} aria-hidden />
            Add label
          </button>
          <button
            type="button"
            onClick={() => setPositive(null)}
            disabled={locked || positive === null}
            className="text-xs text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200 disabled:opacity-50"
          >
            No positive label (score macro F1)
          </button>
        </div>
      </div>

      <div className={`${cardClass} flex flex-col gap-3 text-sm`}>
        <h2 className="font-semibold text-zinc-900 dark:text-zinc-50">Scoring and answers</h2>
        <p className="text-zinc-700 dark:text-zinc-300">
          Fine-tune evaluation reports accuracy and{" "}
          {positive ? (
            <>
              F1 for <span className="font-mono">{positive}</span>
            </>
          ) : (
            "macro F1 across all labels"
          )}
          . Choose the positive label in the table above.
        </p>
        <label className="flex flex-wrap items-center gap-2 text-zinc-700 dark:text-zinc-300">
          When the model&apos;s answer matches no label or accepted spelling
          <select
            value={unmatched}
            onChange={(e) => setUnmatched(e.target.value as UnmatchedAnswer)}
            disabled={locked}
            className={inputClass}
          >
            <option value="review">send the run to Human Review</option>
            <option value="fail">stop the step as failed</option>
            <option value="unknown">record the answer as unknown</option>
          </select>
        </label>
        <p className="text-xs text-zinc-500">
          The AI Confidence Filter offers these labels as its candidates when it
          follows a step that uses this task.
        </p>
      </div>

      {error ? <p className="text-sm text-red-700 dark:text-red-300">{error}</p> : null}
      {message ? <p className="text-sm text-emerald-700 dark:text-emerald-300">{message}</p> : null}
      <div className="flex justify-end gap-3">
        <button
          type="button"
          onClick={() => {
            setRows(rowsFrom(task));
            setPositive(task.positiveLabel);
            setUnmatched(task.unmatchedAnswer);
            setEditing(null);
          }}
          className={secondaryButton}
        >
          Reset
        </button>
        <button type="button" onClick={save} disabled={saving || locked} className={primaryButton}>
          {saving ? "Saving…" : "Save labels"}
        </button>
      </div>
    </div>
  );
}
