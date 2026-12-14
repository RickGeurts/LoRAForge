import { Pencil } from "lucide-react";
import Link from "next/link";
import { notFound } from "next/navigation";

import { PageHeader } from "@/components/page-header";
import { LabelEditor } from "@/components/task/label-editor";
import { PromptEditor } from "@/components/task/prompt-editor";
import { ArchiveControls, PublishPanel } from "@/components/task/task-actions";
import { KindChip, LabelChip, VersionChip } from "@/components/task/task-badges";
import { api, type Task, type TaskChange, type TaskVersion } from "@/lib/api";
import { cardClass } from "@/lib/task-fields";
import { taskHealth } from "@/lib/task-health";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "labels", label: "Labels" },
  { id: "prompt", label: "Prompt" },
  { id: "versions", label: "Versions" },
  { id: "usage", label: "Used by" },
] as const;
type TabId = (typeof TABS)[number]["id"];

export default async function TaskDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ tab?: string }>;
}) {
  const { id } = await params;
  const { tab: rawTab } = await searchParams;
  const tab: TabId = TABS.some((t) => t.id === rawTab) ? (rawTab as TabId) : "overview";

  let task: Task;
  try {
    task = await api.task(id);
  } catch (e) {
    if (e instanceof Error && /404/.test(e.message)) notFound();
    throw e;
  }
  const versions = await api.taskVersions(id);
  const latest = versions[0] ?? null;

  return (
    <div className="flex flex-col">
      <PageHeader title={task.name} description={task.description} />
      <div className="px-8 pt-3 pb-2 flex items-center justify-between gap-3 flex-wrap">
        <Link href="/tasks" className="text-sm text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50">
          ← All tasks
        </Link>
        <div className="flex items-center gap-2 flex-wrap">
          <span className="font-mono text-xs text-zinc-500">{task.id}</span>
          <KindChip kind={task.kind} />
          <VersionChip task={task} />
          {task.builtin ? (
            <span className="text-xs px-2 py-0.5 rounded-full bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400">
              built-in
            </span>
          ) : null}
          {task.archivedAt ? (
            <span className="text-xs px-2 py-0.5 rounded-full bg-zinc-200 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
              archived
            </span>
          ) : null}
          {task.archivedAt ? null : (
            <Link
              href={`/tasks/${task.id}/edit`}
              className="inline-flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-md border border-zinc-200 dark:border-zinc-800 text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-900"
            >
              <Pencil size={14} aria-hidden />
              Edit
            </Link>
          )}
          {task.draft && !task.archivedAt ? (
            <Link
              href={`/tasks/${task.id}?tab=versions`}
              className="text-sm px-3 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90"
            >
              Review and publish v{(task.publishedVersion ?? 0) + 1}
            </Link>
          ) : null}
        </div>
      </div>
      <nav
        aria-label="Task sections"
        className="px-8 border-b border-zinc-200 dark:border-zinc-800 flex gap-6 text-sm flex-wrap"
      >
        {TABS.map((t) => (
          <Link
            key={t.id}
            href={t.id === "overview" ? `/tasks/${task.id}` : `/tasks/${task.id}?tab=${t.id}`}
            aria-current={tab === t.id ? "page" : undefined}
            className={
              tab === t.id
                ? "py-2.5 border-b-2 border-brand-600 dark:border-brand-300 text-brand-600 dark:text-brand-300 font-semibold"
                : "py-2.5 border-b-2 border-transparent text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
            }
          >
            {t.label}
          </Link>
        ))}
      </nav>

      <section className="px-8 py-5 max-w-6xl">
        {tab === "overview" ? <Overview task={task} latest={latest} /> : null}
        {tab === "labels" ? (
          <LabelEditor task={task} publishedLabels={latest?.content.labels ?? []} />
        ) : null}
        {tab === "prompt" ? <PromptEditor task={task} /> : null}
        {tab === "versions" ? <Versions task={task} versions={versions} /> : null}
        {tab === "usage" ? <Usage task={task} /> : null}
      </section>
    </div>
  );
}

function Overview({ task, latest }: { task: Task; latest: TaskVersion | null }) {
  const issues = taskHealth(task);
  return (
    <div className="flex flex-col gap-5">
      {task.draft && task.publishedVersion !== null ? (
        <div className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900 p-4 text-sm text-amber-900 dark:text-amber-200">
          The working copy has changes that are not published. Runs and adapters
          still use v{task.publishedVersion}.{" "}
          <Link href={`/tasks/${task.id}?tab=versions`} className="underline">
            See the changes
          </Link>
        </div>
      ) : null}
      {task.publishedVersion === null ? (
        <div className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900 p-4 text-sm text-amber-900 dark:text-amber-200">
          This task has never been published. Workflow steps can use it in test
          runs only; decision runs need a published version.
        </div>
      ) : null}
      {issues.length > 0 ? (
        <ul className="flex flex-wrap gap-2">
          {issues.map((i) => (
            <li
              key={i.message}
              className={`text-xs px-2 py-0.5 rounded-full ${
                i.level === "warn"
                  ? "bg-amber-100 text-amber-900 dark:bg-amber-950/40 dark:text-amber-300"
                  : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400"
              }`}
            >
              {i.message}
            </li>
          ))}
        </ul>
      ) : null}
      <div className={cardClass}>
        <h2 className="text-xs uppercase tracking-wide text-zinc-500">Prompt template</h2>
        {task.promptTemplate ? (
          <pre className="mt-2 text-sm font-mono whitespace-pre-wrap bg-zinc-50 dark:bg-zinc-900 p-3 rounded border border-zinc-200 dark:border-zinc-800">
            {task.promptTemplate}
          </pre>
        ) : (
          <p className="mt-2 text-sm text-zinc-500">None. This task isn&apos;t consumed by an AI node.</p>
        )}
      </div>
      <div className={cardClass}>
        <h2 className="text-xs uppercase tracking-wide text-zinc-500">Expected output</h2>
        <p className="mt-2 text-sm text-zinc-700 dark:text-zinc-300 whitespace-pre-wrap">
          {task.expectedOutput || "Not specified."}
        </p>
      </div>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm">
        <div>
          <dt className="text-xs uppercase tracking-wide text-zinc-500">Default base model</dt>
          <dd className="font-mono text-zinc-900 dark:text-zinc-50">{task.defaultBaseModel}</dd>
        </div>
        <div>
          <dt className="text-xs uppercase tracking-wide text-zinc-500">Latest version</dt>
          <dd className="text-zinc-700 dark:text-zinc-300">
            {latest
              ? `v${latest.version} · ${latest.publishedBy} · ${new Date(latest.publishedAt).toLocaleString()}`
              : "never published"}
          </dd>
        </div>
        {task.kind === "classifier" ? (
          <div className="col-span-2">
            <dt className="text-xs uppercase tracking-wide text-zinc-500">Labels</dt>
            <dd className="flex flex-wrap gap-1.5 mt-1">
              {task.labels.length === 0 ? (
                <span className="text-zinc-500 italic">none</span>
              ) : (
                task.labels.map((l) => <LabelChip key={l} label={l} positive={l === task.positiveLabel} />)
              )}
              <Link href={`/tasks/${task.id}?tab=labels`} className="text-xs text-brand-600 dark:text-brand-300 ml-2 self-center">
                Definitions and spellings
              </Link>
            </dd>
          </div>
        ) : null}
      </dl>
    </div>
  );
}

function describeChange(c: TaskChange): string {
  const label = c.label ? ` ${c.label}` : "";
  if (c.change === "added") return `Label${label} added`;
  if (c.change === "removed") return `Label${label} removed`;
  if (c.field === "prompt") return "Prompt template changed";
  if (c.field === "definition") return `Definition of${label} changed`;
  if (c.field === "accepted spellings") return `Accepted spellings of${label} changed`;
  const show = (v: unknown) => (v === null || v === undefined || v === "" ? "none" : String(v));
  return `${c.field[0].toUpperCase()}${c.field.slice(1)}: ${show(c.before)} → ${show(c.after)}`;
}

async function Versions({ task, versions }: { task: Task; versions: TaskVersion[] }) {
  const draft = await api.taskDraft(task.id);
  return (
    <div className="flex flex-wrap gap-5 items-start">
      <aside className={`${cardClass} flex-[1_1_280px] flex flex-col gap-2 text-sm`}>
        <h2 className="font-semibold text-zinc-900 dark:text-zinc-50">Versions</h2>
        {task.draft ? (
          <div className="rounded-md border border-amber-300 dark:border-amber-900 bg-amber-50 dark:bg-amber-950/30 p-2.5">
            <div className="flex justify-between gap-2">
              <span className="font-semibold">v{(task.publishedVersion ?? 0) + 1}</span>
              <span className="text-xs px-2 py-0.5 rounded-full bg-amber-100 text-amber-900 dark:bg-amber-950/40 dark:text-amber-300">
                working copy
              </span>
            </div>
            <div className="text-xs text-zinc-500">edited {new Date(task.updatedAt).toLocaleString()}</div>
          </div>
        ) : null}
        {versions.length === 0 ? <p className="text-zinc-500">Nothing published yet.</p> : null}
        {versions.map((v, i) => (
          <div
            key={v.id}
            className={`rounded-md border p-2.5 ${
              i === 0
                ? "border-brand-200 bg-brand-50 dark:border-brand-900 dark:bg-brand-900/20"
                : "border-zinc-200 dark:border-zinc-800"
            }`}
          >
            <div className="flex justify-between gap-2">
              <span className="font-semibold">v{v.version}</span>
              <span
                className={`text-xs px-2 py-0.5 rounded-full ${
                  i === 0
                    ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300"
                    : "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400"
                }`}
              >
                {i === 0 ? "latest" : "superseded"}
              </span>
            </div>
            <div className="text-xs text-zinc-500">
              {v.publishedBy} · {new Date(v.publishedAt).toLocaleDateString()} · sha256{" "}
              <span className="font-mono">{v.contentHash.slice(0, 8)}</span>
            </div>
            {v.note ? <div className="mt-0.5 text-zinc-700 dark:text-zinc-300">{v.note}</div> : null}
            <div className="text-xs text-zinc-500 mt-0.5">
              {v.content.kind === "classifier" ? v.content.labels.join(", ") : "free text"}
            </div>
          </div>
        ))}
        <p className="text-xs text-zinc-500">
          A published version never changes. Its hash covers kind, labels,
          definitions, accepted spellings, positive label, the unmatched-answer
          rule and the prompt. Name, description and expected-output wording are
          not part of it.
        </p>
      </aside>
      <div className={`${cardClass} flex-[1_1_560px] min-w-0 flex flex-col gap-3 text-sm`}>
        <h2 className="font-semibold text-zinc-900 dark:text-zinc-50">
          {draft.baseVersion === null
            ? "What v1 will contain"
            : `What changes from v${draft.baseVersion} to v${draft.baseVersion + 1}`}
        </h2>
        {draft.changes.length === 0 ? (
          <p className="text-zinc-500">No changes in the working copy.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {draft.changes.map((c, i) => (
              <li key={i} className="flex gap-2 items-baseline">
                <span
                  className={`text-xs px-2 py-0.5 rounded-full w-20 text-center shrink-0 ${
                    c.change === "added"
                      ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300"
                      : c.change === "removed"
                        ? "bg-red-100 text-red-800 dark:bg-red-950/40 dark:text-red-300"
                        : "bg-amber-100 text-amber-900 dark:bg-amber-950/40 dark:text-amber-300"
                  }`}
                >
                  {c.change}
                </span>
                <span className="text-zinc-700 dark:text-zinc-300">{describeChange(c)}</span>
              </li>
            ))}
          </ul>
        )}
        {draft.baseVersion !== null && task.draft ? (
          <p className="text-zinc-600 dark:text-zinc-400">
            Adapters, frozen dataset versions and pinned workflow nodes keep
            v{draft.baseVersion} after you publish. An adapter only answers for the
            version it was trained on; to use the new version, freeze a dataset
            version for it and fine-tune. See the Used by tab for what that
            covers.
          </p>
        ) : null}
        <PublishPanel task={task} draft={draft} />
      </div>
    </div>
  );
}

async function Usage({ task }: { task: Task }) {
  const usage = await api.taskUsage(task.id);
  const v = (n: number | null) => (n === null ? "before versions" : `v${n}`);
  return (
    <div className="flex flex-col gap-5">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {[
          [usage.counts.adapters, "adapters"],
          [usage.counts.datasetVersions, "datasets"],
          [usage.counts.workflowNodes, "workflow nodes"],
          [usage.counts.runs, "recorded runs"],
        ].map(([n, label]) => (
          <div key={label} className={cardClass}>
            <div className="text-2xl font-bold text-zinc-900 dark:text-zinc-50">{n}</div>
            <div className="text-xs text-zinc-500">{label}</div>
          </div>
        ))}
      </div>
      <UsageTable
        title="Workflow nodes"
        empty="No workflow uses this task."
        head={["Workflow", "Node", "Task version", "Adapter"]}
        rows={usage.workflowNodes.map((n) => [
          <Link key="w" href={`/workflows/${n.workflowId}`} className="hover:underline">
            {n.workflowName}
          </Link>,
          n.nodeLabel,
          n.taskVersion === null
            ? `latest (v${task.publishedVersion ?? "–"})`
            : `pinned v${n.taskVersion}`,
          n.adapterId ?? "none",
        ])}
      />
      <UsageTable
        title="Adapters"
        empty="No adapter is trained for this task."
        head={["Adapter", "Status", "Trained for"]}
        rows={usage.adapters.map((a) => [
          <Link key="a" href={`/adapters/${a.id}`} className="hover:underline">
            {a.name} {a.version}
          </Link>,
          a.status,
          v(a.taskVersion),
        ])}
      />
      <UsageTable
        title="Datasets"
        empty="No dataset is built for this task."
        head={["Dataset", "Version", "Task version"]}
        rows={[
          ...usage.datasetVersions.map((d) => [
            <Link key="d" href={`/datasets/${d.datasetId}`} className="hover:underline">
              {d.datasetName}
            </Link>,
            `v${d.version} (${d.status})`,
            v(d.taskVersion),
          ]),
          ...usage.datasets.map((d) => [
            <Link key="d" href={`/datasets/${d.id}`} className="hover:underline">
              {d.name}
            </Link>,
            "no versions",
            "—",
          ]),
        ]}
      />
      <div className={`${cardClass} text-sm`}>
        <h2 className="font-semibold text-zinc-900 dark:text-zinc-50">Recorded runs</h2>
        {usage.runs === 0 ? (
          <p className="text-zinc-500 mt-1">No run has used this task.</p>
        ) : (
          <p className="text-zinc-700 dark:text-zinc-300 mt-1">
            {Object.entries(usage.runsByVersion)
              .map(([k, n]) => `${n} on ${k}`)
              .join(" · ")}
            . Each audit record names the task version and its hash.
          </p>
        )}
      </div>
      <ArchiveControls task={task} canDelete={usage.canDelete} />
    </div>
  );
}

function UsageTable({
  title,
  empty,
  head,
  rows,
}: {
  title: string;
  empty: string;
  head: string[];
  rows: React.ReactNode[][];
}) {
  return (
    <div className={`${cardClass} text-sm`}>
      <h2 className="font-semibold text-zinc-900 dark:text-zinc-50 mb-2">{title}</h2>
      {rows.length === 0 ? (
        <p className="text-zinc-500">{empty}</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full">
            <thead className="text-xs text-zinc-500 text-left">
              <tr>
                {head.map((h) => (
                  <th key={h} className="font-medium px-2 py-1.5">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i} className="border-t border-zinc-200 dark:border-zinc-800">
                  {r.map((cell, j) => (
                    <td key={j} className="px-2 py-2 text-zinc-700 dark:text-zinc-300">
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
