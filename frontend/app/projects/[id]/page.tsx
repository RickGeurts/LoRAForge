import Link from "next/link";
import { notFound } from "next/navigation";

import { MoveToProject } from "@/components/move-to-project";
import { PageHeader } from "@/components/page-header";
import {
  DeleteProjectButton,
  ProjectForm,
  WorkInProjectButton,
} from "@/components/project-form";
import { getProjectScope } from "@/lib/active-project";
import {
  api,
  type Adapter,
  type Dataset,
  type FailureOntology,
  type FailureOntologyStats,
  type ProjectSummary,
  type Run,
  type Workflow,
} from "@/lib/api";

const card =
  "rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950";

function Section({
  title,
  hint,
  children,
}: {
  title: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="space-y-2">
      <div>
        <h2 className="text-sm font-semibold text-zinc-900 dark:text-zinc-50">{title}</h2>
        {hint ? <p className="text-xs text-zinc-500">{hint}</p> : null}
      </div>
      {children}
    </section>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-zinc-500">{children}</p>;
}

export default async function ProjectDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  let project: ProjectSummary;
  try {
    project = await api.project(id);
  } catch (e) {
    if (e instanceof Error && /404/.test(e.message)) notFound();
    throw e;
  }

  const [scope, workflows, allOntologies, datasets, runs, adapters] = await Promise.all([
    getProjectScope(),
    api.workflows(id).catch(() => [] as Workflow[]),
    api.failureOntologies().catch(() => [] as FailureOntology[]),
    api.datasets(id).catch(() => [] as Dataset[]),
    api.runs(id).catch(() => [] as Run[]),
    api.adapters().catch(() => [] as Adapter[]),
  ]);
  const moveTargets = scope.projects;

  const nodes = workflows.flatMap((w) => w.nodes);
  const boundIds = new Set(nodes.map((n) => n.failureOntologyId).filter(Boolean));
  const owned = allOntologies.filter((o) => o.projectId === id);
  const sharedInUse = allOntologies.filter((o) => o.projectId === null && boundIds.has(o.id));
  const ontologies = [...owned, ...sharedInUse];

  // Reviewer disagreement, limited to this project's workflows: where
  // its errors cluster, per step and failure mode.
  const workflowIds = new Set(workflows.map((w) => w.id));
  const stats = await Promise.all(
    ontologies.map((o) =>
      api.failureOntologyStats(o.id).catch(() => null as FailureOntologyStats | null),
    ),
  );
  const hotspots = stats
    .flatMap((s, i) =>
      (s?.byNode ?? [])
        .filter((b) => workflowIds.has(b.workflowId))
        .map((b) => ({ ...b, ontology: ontologies[i].name })),
    )
    .sort((a, b) => b.count - a.count)
    .slice(0, 8);

  const adapterUse = new Map<string, number>();
  for (const n of nodes) {
    if (n.adapterId) adapterUse.set(n.adapterId, (adapterUse.get(n.adapterId) ?? 0) + 1);
  }
  const adaptersInUse = [...adapterUse.entries()].map(([adapterId, count]) => ({
    adapterId,
    count,
    adapter: adapters.find((a) => a.id === adapterId) ?? null,
  }));

  const recentRuns = [...runs].sort((a, b) => b.startedAt.localeCompare(a.startedAt)).slice(0, 8);
  const workflowName = (wid: string) => workflows.find((w) => w.id === wid)?.name ?? wid;

  return (
    <div className="flex flex-col">
      <PageHeader
        title={project.name}
        description={project.context || project.description || undefined}
      />
      <div className="px-8 pt-3 pb-2 flex items-center justify-between gap-3 max-w-4xl">
        <Link
          href="/projects"
          className="text-sm text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
        >
          ← All projects
        </Link>
        <div className="flex items-center gap-4">
          <WorkInProjectButton id={id} active={scope.active?.id === id} />
          <DeleteProjectButton id={id} name={project.name} />
        </div>
      </div>
      <div className="px-8 py-4 space-y-8 max-w-4xl">
        <ProjectForm project={project} />

        <Section
          title={`Workflows (${workflows.length})`}
          hint="New workflows and template clones land in the project selected in the sidebar."
        >
          {workflows.length === 0 ? (
            <Empty>No workflows in this project yet.</Empty>
          ) : (
            <div className="space-y-2">
              {workflows.map((w) => (
                <div key={w.id} className={`${card} p-4 flex items-start justify-between gap-4`}>
                  <Link href={`/workflows/${w.id}`} className="min-w-0 hover:underline">
                    <span className="font-medium text-zinc-900 dark:text-zinc-50">{w.name}</span>{" "}
                    <span className="text-xs text-zinc-500">
                      v{w.version} · {w.nodes.length} nodes
                    </span>
                  </Link>
                  <MoveToProject kind="workflow" id={w.id} projectId={id} projects={moveTargets} />
                </div>
              ))}
            </div>
          )}
        </Section>

        <Section
          title={`Failure ontologies (${ontologies.length})`}
          hint="This project's own vocabularies for what went wrong, plus shared ones its workflows bind. A workflow can only bind its own project's ontologies or shared ones."
        >
          {ontologies.length === 0 ? (
            <Empty>No failure ontologies yet. Create one under Failure ontologies while this project is selected.</Empty>
          ) : (
            <div className="space-y-2">
              {ontologies.map((o) => (
                <div key={o.id} className={`${card} p-4 flex items-start justify-between gap-4`}>
                  <Link href={`/failure-ontologies/${o.id}`} className="min-w-0 hover:underline">
                    <span className="font-medium text-zinc-900 dark:text-zinc-50">{o.name}</span>{" "}
                    <span className="text-xs text-zinc-500">
                      v{o.version} · {o.modes.length} modes
                      {o.projectId === null ? " · shared" : ""}
                    </span>
                  </Link>
                  <MoveToProject
                    kind="failure_ontology"
                    id={o.id}
                    projectId={o.projectId}
                    projects={moveTargets}
                  />
                </div>
              ))}
            </div>
          )}
        </Section>

        <Section
          title="Where reviewers disagreed"
          hint="Failure tags from Human Review on this project's workflows, most frequent first."
        >
          {hotspots.length === 0 ? (
            <Empty>No reviewer has tagged a failing step in this project yet.</Empty>
          ) : (
            <div className={`${card} overflow-hidden`}>
              <table className="w-full text-sm">
                <thead className="bg-zinc-50 dark:bg-zinc-900 text-left text-zinc-500">
                  <tr>
                    <th className="px-4 py-2 font-medium">Step</th>
                    <th className="px-4 py-2 font-medium">Failure mode</th>
                    <th className="px-4 py-2 font-medium tabular-nums">Tags</th>
                  </tr>
                </thead>
                <tbody>
                  {hotspots.map((h) => (
                    <tr
                      key={`${h.workflowId}-${h.nodeId}-${h.modeId}-${h.ontology}`}
                      className="border-t border-zinc-200 dark:border-zinc-800"
                    >
                      <td className="px-4 py-2">
                        {h.nodeLabel}
                        <span className="block text-xs text-zinc-500">{workflowName(h.workflowId)}</span>
                      </td>
                      <td className="px-4 py-2">
                        {h.modeLabel}
                        <span className="block text-xs text-zinc-500">{h.ontology}</span>
                      </td>
                      <td className="px-4 py-2 tabular-nums">{h.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>

        <Section title={`Datasets (${datasets.length})`}>
          {datasets.length === 0 ? (
            <Empty>No datasets in this project.</Empty>
          ) : (
            <div className="space-y-2">
              {datasets.map((d) => (
                <div key={d.id} className={`${card} p-4 flex items-start justify-between gap-4`}>
                  <Link href={`/datasets/${d.id}`} className="min-w-0 hover:underline">
                    <span className="font-medium text-zinc-900 dark:text-zinc-50">{d.name}</span>{" "}
                    <span className="text-xs text-zinc-500">
                      {d.taskType} · {d.rowCount.toLocaleString()} rows
                    </span>
                  </Link>
                  <MoveToProject kind="dataset" id={d.id} projectId={id} projects={moveTargets} />
                </div>
              ))}
            </div>
          )}
        </Section>

        <Section
          title={`Adapters in use (${adaptersInUse.length})`}
          hint="Adapters are shared across projects; these are the ones this project's workflow nodes bind."
        >
          {adaptersInUse.length === 0 ? (
            <Empty>No workflow node in this project binds an adapter.</Empty>
          ) : (
            <ul className="space-y-1 text-sm">
              {adaptersInUse.map(({ adapterId, count, adapter }) => (
                <li key={adapterId}>
                  <Link href={`/adapters/${adapterId}`} className="hover:underline">
                    {adapter?.name ?? adapterId}
                  </Link>{" "}
                  <span className="text-xs text-zinc-500">
                    {adapter ? `v${adapter.version} · ${adapter.status} · ` : "not in registry · "}
                    {count} node{count === 1 ? "" : "s"}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section
          title={`Runs (${runs.length})`}
          hint="Each run keeps the project it ran in, even if its workflow is moved later."
        >
          {recentRuns.length === 0 ? (
            <Empty>No runs yet.</Empty>
          ) : (
            <ul className="space-y-1 text-sm">
              {recentRuns.map((r) => (
                <li key={r.id}>
                  <Link href={`/runs/${r.id}`} className="font-mono text-xs hover:underline">
                    {r.id}
                  </Link>{" "}
                  <span className="text-xs text-zinc-500">
                    {workflowName(r.workflowId)} · {r.status}
                    {r.output ? ` · ${r.output.decision}` : ""}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {runs.length > recentRuns.length ? (
            <p className="text-xs text-zinc-500">
              Showing the latest {recentRuns.length}. Select this project in the sidebar and open Runs for all of them.
            </p>
          ) : null}
        </Section>
      </div>
    </div>
  );
}
