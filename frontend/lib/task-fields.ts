import type { Task, TaskFields } from "@/lib/api";

export function toFields(task: Task): TaskFields {
  return {
    name: task.name,
    description: task.description,
    promptTemplate: task.promptTemplate,
    expectedOutput: task.expectedOutput,
    nodeGroup: task.nodeGroup,
    defaultBaseModel: task.defaultBaseModel,
    kind: task.kind,
    labels: task.labels,
    labelDefinitions: task.labelDefinitions,
    labelAliases: task.labelAliases,
    positiveLabel: task.positiveLabel,
    unmatchedAnswer: task.unmatchedAnswer,
  };
}

export const inputClass =
  "rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5 text-sm text-zinc-900 dark:text-zinc-50";
export const cardClass =
  "rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 p-5";
export const primaryButton =
  "inline-flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90 disabled:opacity-50";
export const secondaryButton =
  "inline-flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-md border border-zinc-200 dark:border-zinc-800 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900 disabled:opacity-50";
