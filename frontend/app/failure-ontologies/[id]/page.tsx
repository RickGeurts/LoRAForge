import Link from "next/link";
import { notFound } from "next/navigation";

import { DeleteFailureOntologyButton } from "@/components/delete-failure-ontology-button";
import { FailureOntologyEditor } from "@/components/failure-ontology-editor";
import { MoveToProject } from "@/components/move-to-project";
import { PageHeader } from "@/components/page-header";
import { getProjectScope } from "@/lib/active-project";
import { api } from "@/lib/api";

export default async function FailureOntologyPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  let ontology: Awaited<ReturnType<typeof api.failureOntology>>;
  let stats: Awaited<ReturnType<typeof api.failureOntologyStats>> | null = null;
  let workflows: Awaited<ReturnType<typeof api.workflows>> = [];
  let all: Awaited<ReturnType<typeof api.failureOntologies>> = [];
  try {
    [ontology, stats, workflows, all] = await Promise.all([
      api.failureOntology(id),
      api.failureOntologyStats(id).catch(() => null),
      api.workflows().catch(() => []),
      api.failureOntologies().catch(() => []),
    ]);
  } catch (e) {
    if (e instanceof Error && /404/.test(e.message)) notFound();
    throw e;
  }
  const { projects } = await getProjectScope();

  return (
    <div className="flex flex-col">
      <PageHeader
        title={ontology.name}
        description={ontology.description || undefined}
      />
      <div className="px-8 pt-3 pb-2 flex items-center justify-between gap-3">
        <Link
          href="/failure-ontologies"
          className="text-sm text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
        >
          ← All failure ontologies
        </Link>
        <div className="flex items-center gap-4">
          <MoveToProject
            kind="failure_ontology"
            id={ontology.id}
            projectId={ontology.projectId}
            projects={projects}
          />
          <DeleteFailureOntologyButton id={ontology.id} name={ontology.name} />
        </div>
      </div>
      <FailureOntologyEditor
        key={`${ontology.id}@${ontology.updatedAt}`}
        ontology={ontology}
        stats={stats}
        workflows={workflows}
        generics={all.filter((o) => o.projectId === null && !o.extendsId && o.id !== ontology.id)}
        projectNames={Object.fromEntries(projects.map((p) => [p.id, p.name]))}
      />
    </div>
  );
}
