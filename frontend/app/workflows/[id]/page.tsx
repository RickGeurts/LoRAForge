import Link from "next/link";
import { notFound } from "next/navigation";

import { DeleteWorkflowButton } from "@/components/delete-workflow-button";
import { PageHeader } from "@/components/page-header";
import { MoveToProject } from "@/components/move-to-project";
import { WorkflowEditor } from "@/components/workflow-editor";
import { getProjectScope } from "@/lib/active-project";
import { api } from "@/lib/api";

export default async function WorkflowDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  let workflow: Awaited<ReturnType<typeof api.workflow>>;
  let adapters: Awaited<ReturnType<typeof api.adapters>> = [];
  let aiTasks: Awaited<ReturnType<typeof api.tasks>> = [];
  let primitives: Awaited<ReturnType<typeof api.rulePrimitives>> = [];
  let ontologies: Awaited<ReturnType<typeof api.failureOntologies>> = [];
  try {
    [workflow, adapters, aiTasks, primitives, ontologies] = await Promise.all([
      api.workflow(id),
      api.adapters().catch(() => []),
      api.tasks("ai").catch(() => []),
      api.rulePrimitives().catch(() => []),
      api.failureOntologies().catch(() => []),
    ]);
  } catch (e) {
    if (e instanceof Error && /404/.test(e.message)) notFound();
    throw e;
  }
  const { projects } = await getProjectScope();
  // A node may only bind its own project's failure ontologies or shared
  // ones; offering the rest would only produce a save error.
  const bindable = ontologies.filter(
    (o) => o.projectId === null || o.projectId === (workflow.projectId ?? null),
  );

  return (
    <div className="flex flex-col">
      <PageHeader
        title={workflow.name}
        description={workflow.description ?? undefined}
      />
      <div className="px-8 pt-3 pb-2 flex items-center justify-between gap-3">
        <Link
          href="/workflows"
          className="text-sm text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
        >
          ← All workflows
        </Link>
        <div className="flex items-center gap-4">
          <MoveToProject
            kind="workflow"
            id={workflow.id}
            projectId={workflow.projectId ?? null}
            projects={projects}
          />
          <p className="text-xs text-zinc-500">
            v{workflow.version} · {workflow.nodes.length} nodes ·{" "}
            {workflow.edges.length} edges
          </p>
          <DeleteWorkflowButton
            workflowId={workflow.id}
            workflowName={workflow.name}
            redirectTo="/workflows"
            variant="danger"
          />
        </div>
      </div>
      <WorkflowEditor
        workflow={workflow}
        adapters={adapters}
        aiTasks={aiTasks}
        primitives={primitives}
        ontologies={bindable}
      />
    </div>
  );
}
