import type { Task } from "@/lib/api";

export function KindChip({ kind }: { kind: Task["kind"] }) {
  return (
    <span
      className={`text-xs px-2 py-0.5 rounded-full whitespace-nowrap ${
        kind === "classifier"
          ? "bg-brand-100 text-brand-800 dark:bg-brand-900/40 dark:text-brand-300"
          : "bg-teal-50 text-teal-800 dark:bg-teal-950/40 dark:text-teal-300"
      }`}
    >
      {kind}
    </span>
  );
}

export function VersionChip({ task }: { task: Task }) {
  if (task.publishedVersion === null) {
    return (
      <span className="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-900 dark:bg-amber-950/40 dark:text-amber-300 whitespace-nowrap">
        never published
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5 flex-wrap">
      <span className="text-xs px-2 py-0.5 rounded-full bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300 whitespace-nowrap">
        v{task.publishedVersion} published
      </span>
      {task.draft ? (
        <span className="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-900 dark:bg-amber-950/40 dark:text-amber-300 whitespace-nowrap">
          unpublished changes
        </span>
      ) : null}
    </span>
  );
}

export function LabelChip({ label, positive }: { label: string; positive?: boolean }) {
  return (
    <span className="text-xs px-2 py-0.5 rounded-full font-mono bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300 whitespace-nowrap">
      {label}
      {positive ? <span title="Positive label for scoring"> ★</span> : null}
    </span>
  );
}
