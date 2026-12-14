import Link from "next/link";

import { PageHeader } from "@/components/page-header";
import { KindChip, LabelChip, VersionChip } from "@/components/task/task-badges";
import { TaskListFilter } from "@/components/task/task-list-filter";
import { api, type Task, type TaskUsageCounts } from "@/lib/api";
import { taskHealth } from "@/lib/task-health";

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

type Show = "all" | "classifier" | "generator" | "archived";

export default async function TasksPage({
  searchParams,
}: {
  searchParams: Promise<{ show?: string; q?: string }>;
}) {
  const { show: rawShow, q: rawQ } = await searchParams;
  const show: Show = (["all", "classifier", "generator", "archived"] as const).includes(
    rawShow as Show,
  )
    ? (rawShow as Show)
    : "all";
  const q = (rawQ ?? "").trim().toLowerCase();

  let tasks: Task[] = [];
  let usage: Record<string, TaskUsageCounts> = {};
  let error: string | null = null;
  try {
    [tasks, usage] = await Promise.all([api.tasks(), api.taskUsageCounts()]);
  } catch (e) {
    error = e instanceof Error ? e.message : "Unknown error";
  }

  const visible = tasks
    .filter((t) => (show === "archived" ? t.archivedAt : !t.archivedAt))
    .filter((t) => (show === "classifier" || show === "generator" ? t.kind === show : true))
    .filter(
      (t) =>
        !q ||
        t.name.toLowerCase().includes(q) ||
        t.id.includes(q) ||
        t.labels.some((l) => l.toLowerCase().includes(q)),
    )
    .sort((a, b) => a.name.localeCompare(b.name));

  return (
    <div className="flex flex-col">
      <PageHeader
        title="Tasks"
        description="A task is the contract an AI step works to: what it decides, which labels it may answer with, and the prompt it is asked. Adapters, dataset versions and workflow nodes point at a published version, so a later edit never changes what an existing adapter or run meant."
      />
      <div className="px-8 pt-4 pb-2 flex flex-wrap items-center gap-3 justify-between max-w-6xl">
        <TaskListFilter show={show} q={rawQ ?? ""} />
        <Link
          href="/tasks/new"
          className="text-sm px-3 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90"
        >
          + New task
        </Link>
      </div>
      <section className="px-8 py-4 max-w-6xl">
        {error ? (
          <div className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900 p-4 text-sm text-amber-900 dark:text-amber-200">
            Backend unreachable — start the FastAPI server on :8001. ({error})
          </div>
        ) : visible.length === 0 ? (
          <p className="text-sm text-zinc-500">No tasks match.</p>
        ) : (
          <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 overflow-x-auto">
            <table className="w-full text-sm min-w-[900px]">
              <thead className="text-xs text-zinc-500 text-left">
                <tr>
                  <th className="font-medium px-4 py-2.5">Task</th>
                  <th className="font-medium px-3 py-2.5">Kind</th>
                  <th className="font-medium px-3 py-2.5">Labels</th>
                  <th className="font-medium px-3 py-2.5">Version</th>
                  <th className="font-medium px-3 py-2.5">Used by</th>
                  <th className="font-medium px-4 py-2.5">Health</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((t) => {
                  const u = usage[t.id];
                  const issues = taskHealth(t);
                  return (
                    <tr key={t.id} className="border-t border-zinc-200 dark:border-zinc-800 align-top">
                      <td className="px-4 py-3">
                        <Link
                          href={`/tasks/${t.id}`}
                          className="font-medium text-zinc-900 dark:text-zinc-50 hover:text-brand-600 dark:hover:text-brand-300"
                        >
                          {t.name}
                        </Link>
                        <div className="font-mono text-xs text-zinc-500">{t.id}</div>
                      </td>
                      <td className="px-3 py-3">
                        <KindChip kind={t.kind} />
                      </td>
                      <td className="px-3 py-3">
                        {t.kind === "classifier" ? (
                          <div className="flex flex-wrap gap-1 max-w-[240px]">
                            {t.labels.slice(0, 3).map((l) => (
                              <LabelChip key={l} label={l} positive={l === t.positiveLabel} />
                            ))}
                            {t.labels.length > 3 ? (
                              <span className="text-xs px-2 py-0.5 rounded-full border border-zinc-200 dark:border-zinc-800 text-zinc-500">
                                +{t.labels.length - 3}
                              </span>
                            ) : null}
                          </div>
                        ) : (
                          <span className="text-xs text-zinc-500">free text</span>
                        )}
                      </td>
                      <td className="px-3 py-3">
                        <VersionChip task={t} />
                      </td>
                      <td className="px-3 py-3 text-zinc-700 dark:text-zinc-300">
                        {u ? (
                          <Link href={`/tasks/${t.id}?tab=usage`} className="hover:underline">
                            {plural(u.adapters, "adapter")} · {plural(u.datasetVersions, "dataset")}
                            <br />
                            {plural(u.workflowNodes, "workflow node")} · {plural(u.runs, "run")}
                          </Link>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td className="px-4 py-3">
                        {issues.length === 0 ? (
                          <span className="text-xs px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300">
                            Ready
                          </span>
                        ) : (
                          <ul className="flex flex-col gap-1">
                            {issues.map((i) => (
                              <li
                                key={i.message}
                                className={`text-xs px-2 py-0.5 rounded-full w-fit ${
                                  i.level === "warn"
                                    ? "bg-amber-100 text-amber-900 dark:bg-amber-950/40 dark:text-amber-300"
                                    : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400"
                                }`}
                              >
                                {i.message}
                              </li>
                            ))}
                          </ul>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
