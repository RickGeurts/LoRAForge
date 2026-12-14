import Link from "next/link";
import { notFound } from "next/navigation";

import { DeleteFailureOntologyButton } from "@/components/delete-failure-ontology-button";
import { FailureOntologyEditor } from "@/components/failure-ontology-editor";
import { PageHeader } from "@/components/page-header";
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
  try {
    [ontology, stats, workflows] = await Promise.all([
      api.failureOntology(id),
      api.failureOntologyStats(id).catch(() => null),
      api.workflows().catch(() => []),
    ]);
  } catch (e) {
    if (e instanceof Error && /404/.test(e.message)) notFound();
    throw e;
  }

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
        <DeleteFailureOntologyButton id={ontology.id} name={ontology.name} />
      </div>
      <FailureOntologyEditor
        key={`${ontology.id}@${ontology.updatedAt}`}
        ontology={ontology}
        stats={stats}
        workflows={workflows}
      />
    </div>
  );
}
