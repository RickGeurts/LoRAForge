import type { Task } from "@/lib/api";

// Prompt values a task fills from its own label table, and values a
// workflow run provides. Mirrors backend services/task_contract.py.
export const TASK_PROMPT_FIELDS = ["labels", "label_definitions"] as const;
export const RUN_PROMPT_FIELDS = [
  "document",
  "document_text",
  "clauses",
  "instrument_type",
] as const;

export function templateFields(template: string): string[] {
  const names: string[] = [];
  // {name} but not {{escaped}} braces, as str.format reads them.
  const re = /(?<!\{)\{([A-Za-z_][A-Za-z0-9_]*)(?:[.[][^}]*)?(?:![rsa])?(?::[^}]*)?\}(?!\})/g;
  for (const m of template.matchAll(re)) {
    if (!names.includes(m[1])) names.push(m[1]);
  }
  return names;
}

export function unknownPromptFields(template: string): string[] {
  const known = new Set<string>([...TASK_PROMPT_FIELDS, ...RUN_PROMPT_FIELDS]);
  return templateFields(template).filter((f) => !known.has(f));
}

export type HealthIssue = { level: "warn" | "info"; message: string };

export function taskHealth(task: Task): HealthIssue[] {
  const issues: HealthIssue[] = [];
  if (task.archivedAt) return [{ level: "info", message: "Archived" }];
  if (!task.promptTemplate.trim()) {
    issues.push({ level: "info", message: "No prompt" });
  }
  if (task.kind === "classifier") {
    if (task.labels.length < 2) {
      issues.push({ level: "warn", message: "Classifier needs two or more labels" });
    }
    const undefinedLabels = task.labels.filter(
      (l) => !(task.labelDefinitions[l] ?? "").trim(),
    );
    if (undefinedLabels.length > 0) {
      issues.push({
        level: "warn",
        message:
          undefinedLabels.length === task.labels.length
            ? "No label has a definition"
            : `${undefinedLabels.length} label${undefinedLabels.length === 1 ? "" : "s"} without a definition`,
      });
    }
  }
  const unknown = unknownPromptFields(task.promptTemplate);
  if (unknown.length > 0) {
    issues.push({
      level: "warn",
      message: `Prompt uses ${unknown.map((f) => `{${f}}`).join(", ")}, which no standard step provides`,
    });
  }
  return issues;
}
