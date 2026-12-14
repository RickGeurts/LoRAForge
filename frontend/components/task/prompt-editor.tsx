"use client";

import { RefreshCw, TriangleAlert } from "lucide-react";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import { api, type Task, type TaskTry } from "@/lib/api";
import {
  cardClass,
  inputClass,
  primaryButton,
  secondaryButton,
  toFields,
} from "@/lib/task-fields";
import {
  RUN_PROMPT_FIELDS,
  TASK_PROMPT_FIELDS,
  unknownPromptFields,
} from "@/lib/task-health";

export function PromptEditor({ task }: { task: Task }) {
  const router = useRouter();
  const ref = useRef<HTMLTextAreaElement>(null);
  const [template, setTemplate] = useState(task.promptTemplate);
  const [expected, setExpected] = useState(task.expectedOutput);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const locked = Boolean(task.archivedAt);
  const unknown = unknownPromptFields(template);
  const fields = [
    ...RUN_PROMPT_FIELDS,
    ...(task.kind === "classifier" ? TASK_PROMPT_FIELDS : []),
  ];

  const insert = (field: string) => {
    const el = ref.current;
    const token = `{${field}}`;
    if (!el) {
      setTemplate((t) => t + token);
      return;
    }
    const start = el.selectionStart ?? template.length;
    const end = el.selectionEnd ?? template.length;
    setTemplate(template.slice(0, start) + token + template.slice(end));
    requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(start + token.length, start + token.length);
    });
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    setMessage(null);
    try {
      await api.replaceTask(task.id, {
        ...toFields(task),
        promptTemplate: template,
        expectedOutput: expected,
      });
      setMessage(
        "Saved to the working copy. A changed prompt reaches runs once you publish it on the Versions tab.",
      );
      router.refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Save failed.");
    } finally {
      setSaving(false);
    }
  };

  const dirty = template !== task.promptTemplate || expected !== task.expectedOutput;

  return (
    <div className="flex flex-wrap gap-5 items-start">
      <div className="flex-[1_1_560px] min-w-0 flex flex-col gap-5">
        <div className={`${cardClass} flex flex-col gap-3`}>
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="font-semibold text-zinc-900 dark:text-zinc-50">Prompt template</h2>
            {task.contentHash ? (
              <span className="text-xs text-zinc-500">
                working copy sha256{" "}
                <span className="font-mono">{task.contentHash.slice(0, 12)}</span>
              </span>
            ) : null}
          </div>
          <textarea
            ref={ref}
            aria-label="Prompt template"
            value={template}
            onChange={(e) => setTemplate(e.target.value)}
            rows={12}
            disabled={locked}
            className={`${inputClass} w-full font-mono text-[13px] leading-relaxed`}
          />
          {unknown.length > 0 ? (
            <div className="flex gap-2 items-start text-sm text-amber-900 dark:text-amber-200 bg-amber-50 dark:bg-amber-950/30 rounded-md px-3 py-2">
              <TriangleAlert size={16} aria-hidden className="mt-0.5 shrink-0" />
              <span>
                {unknown.map((f) => `{${f}}`).join(", ")}{" "}
                {unknown.length === 1 ? "is" : "are"} not provided by any standard
                step, so {unknown.length === 1 ? "it" : "they"} will be sent as
                empty text unless an earlier step in the workflow writes{" "}
                {unknown.length === 1 ? "that value" : "those values"}.
              </span>
            </div>
          ) : null}
          <div>
            <div className="text-xs text-zinc-500 mb-1.5">Insert a value the run provides</div>
            <div className="flex flex-wrap gap-1.5">
              {fields.map((f) => (
                <button
                  key={f}
                  type="button"
                  onClick={() => insert(f)}
                  disabled={locked}
                  className={`${secondaryButton} font-mono text-xs px-2 py-1`}
                >
                  {`{${f}}`}
                </button>
              ))}
            </div>
            {task.kind === "classifier" ? (
              <p className="text-xs text-zinc-500 mt-1.5">
                <span className="font-mono">{"{labels}"}</span> and{" "}
                <span className="font-mono">{"{label_definitions}"}</span> are filled
                from the Labels tab, so the model reads the same definitions the
                reviewer sees.
              </p>
            ) : null}
          </div>
        </div>
        <div className={`${cardClass} flex flex-col gap-2`}>
          <label className="text-sm text-zinc-700 dark:text-zinc-300 flex flex-col gap-1">
            Expected output, in words, for reviewers
            <textarea
              value={expected}
              onChange={(e) => setExpected(e.target.value)}
              rows={2}
              disabled={locked}
              className={`${inputClass} w-full`}
            />
          </label>
          <p className="text-xs text-zinc-500">
            Not part of the published version: changing this wording needs no new version.
          </p>
        </div>
        {error ? <p className="text-sm text-red-700 dark:text-red-300">{error}</p> : null}
        {message ? <p className="text-sm text-emerald-700 dark:text-emerald-300">{message}</p> : null}
        <div className="flex justify-end gap-3">
          <button
            type="button"
            onClick={() => {
              setTemplate(task.promptTemplate);
              setExpected(task.expectedOutput);
            }}
            disabled={!dirty}
            className={secondaryButton}
          >
            Reset
          </button>
          <button type="button" onClick={save} disabled={saving || locked || !dirty} className={primaryButton}>
            {saving ? "Saving…" : "Save prompt"}
          </button>
        </div>
      </div>
      <TryPanel task={task} unsaved={template !== task.promptTemplate} />
    </div>
  );
}

function TryPanel({ task, unsaved }: { task: Task; unsaved: boolean }) {
  const [text, setText] = useState("");
  const [result, setResult] = useState<TaskTry | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);

  const run = async () => {
    setRunning(true);
    setError(null);
    try {
      setResult(await api.tryTask(task.id, { text }));
    } catch (e) {
      setResult(null);
      setError(e instanceof Error ? e.message : "The try failed.");
    } finally {
      setRunning(false);
    }
  };

  return (
    <aside className={`${cardClass} flex-[1_1_340px] min-w-0 flex flex-col gap-3 text-sm`}>
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <h2 className="font-semibold text-zinc-900 dark:text-zinc-50">Try it</h2>
        <button
          type="button"
          onClick={run}
          disabled={running || !text.trim()}
          className={secondaryButton}
        >
          <RefreshCw size={14} aria-hidden className={running ? "animate-spin" : undefined} />
          {result ? "Re-run" : "Run"}
        </button>
      </div>
      <label className="flex flex-col gap-1 text-zinc-700 dark:text-zinc-300">
        Text to use as the clauses and document text
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={5}
          placeholder="Paste clause excerpts or a passage from a prospectus"
          className={`${inputClass} w-full`}
        />
      </label>
      {unsaved ? (
        <p className="text-xs text-amber-700 dark:text-amber-300">
          The try uses the saved working copy. Save the prompt first to try your edits.
        </p>
      ) : null}
      {error ? <p className="text-red-700 dark:text-red-300">{error}</p> : null}
      {result ? (
        <div className="flex flex-col gap-3">
          <div>
            <div className="text-xs text-zinc-500 mb-1">
              Prompt as sent, {result.promptChars.toLocaleString()} characters
            </div>
            <pre className="font-mono text-xs whitespace-pre-wrap max-h-48 overflow-auto rounded-md border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900 p-2.5">
              {result.prompt}
            </pre>
            {result.emptyFields.length > 0 ? (
              <p className="text-xs text-amber-700 dark:text-amber-300 mt-1">
                Sent empty: {result.emptyFields.map((f) => `{${f}}`).join(", ")}
              </p>
            ) : null}
          </div>
          <div>
            <div className="text-xs text-zinc-500 mb-1">
              Model answer · {result.model} · {(result.latencyMs / 1000).toFixed(1)} s
            </div>
            <div className="rounded-md border border-zinc-200 dark:border-zinc-800 p-2.5 whitespace-pre-wrap">
              {result.answer}
            </div>
          </div>
          {task.kind === "classifier" ? (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-xs text-zinc-500">Read as</span>
              {result.matched ? (
                <span className="text-xs px-2 py-0.5 rounded-full font-mono bg-emerald-100 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300">
                  {result.matched}
                </span>
              ) : (
                <span className="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-900 dark:bg-amber-950/40 dark:text-amber-300">
                  no label matched
                </span>
              )}
            </div>
          ) : null}
        </div>
      ) : null}
      <p className="text-xs text-zinc-500">
        A try is not a run: nothing is recorded in the ledger. If Ollama is down
        this says so and never shows placeholder text.
      </p>
    </aside>
  );
}
