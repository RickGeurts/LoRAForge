import Link from "next/link";

import { NewFailureOntologyForm } from "@/components/new-failure-ontology-form";
import { PageHeader } from "@/components/page-header";
import { ProjectScopeNote } from "@/components/project-scope-note";
import { getProjectScope, projectName } from "@/lib/active-project";
import { api } from "@/lib/api";

export default async function FailureOntologiesPage() {
  let ontologies: Awaited<ReturnType<typeof api.failureOntologies>> = [];
  let workflows: Awaited<ReturnType<typeof api.workflows>> = [];
  let error: string | null = null;
  const { projects, active } = await getProjectScope();
  try {
    [ontologies, workflows] = await Promise.all([
      api.failureOntologies(),
      api.workflows().catch(() => []),
    ]);
  } catch (e) {
    error = e instanceof Error ? e.message : "Unknown error";
  }

  const bindings = (id: string) =>
    workflows.reduce(
      (s, w) => s + w.nodes.filter((n) => n.failureOntologyId === id).length,
      0,
    );

  return (
    <div className="flex flex-col">
      <PageHeader
        title="Failure ontologies"
        description="Draw what can go wrong in a workflow context. A shared generic layer holds the failure modes every project uses; a project layer builds on it with domain detail. Bind an ontology to workflow nodes, and reviewers tag failing steps with its modes at Human Review, so you can see where errors cluster."
      />
      <section className="px-8 py-6 space-y-5 max-w-3xl">
        {error ? (
          <div className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900 p-4 text-sm text-amber-900 dark:text-amber-200">
            Backend unreachable — start the FastAPI server on :8001. ({error})
          </div>
        ) : null}

        <NewFailureOntologyForm
          projectId={active?.id ?? null}
          projectName={active?.name ?? null}
          generics={ontologies
            .filter((o) => o.projectId === null && !o.extendsId)
            .map((o) => ({ id: o.id, name: o.name, version: o.version }))}
        />
        <ProjectScopeNote active={active} what="this project's failure ontologies and the shared ones" />

        {error ? null : ontologies.length === 0 ? (
          <p className="text-sm text-zinc-500">No failure ontologies yet.</p>
        ) : (
          <div className="space-y-3">
            {ontologies
              .filter((o) => !active || o.projectId === null || o.projectId === active.id)
              .map((o) => {
              const inheritedIds = new Set((o.inheritedModes ?? []).map((m) => m.id));
              const categories = o.modes.filter(
                (m) => m.parentId === null || inheritedIds.has(m.parentId),
              );
              const bound = bindings(o.id);
              const base = o.extendsId ? ontologies.find((b) => b.id === o.extendsId) : null;
              const layers = o.extendedBy ?? [];
              return (
                <Link
                  key={o.id}
                  href={`/failure-ontologies/${o.id}`}
                  className="block rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 hover:border-zinc-300 dark:hover:border-zinc-700 transition-colors p-5"
                >
                  <div className="flex items-baseline gap-3">
                    <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
                      {o.name}
                    </h2>
                    <span className="text-xs text-zinc-500">v{o.version}</span>
                    <span className="text-xs text-zinc-500">
                      · {o.projectId === null ? "Shared" : projectName(projects, o.projectId)}
                    </span>
                    {o.extendsId ? (
                      <span className="text-[11px] px-1.5 py-0.5 rounded-full bg-brand-50 text-brand-700 dark:bg-brand-950/40 dark:text-brand-300">
                        Project layer on {base?.name ?? o.extendsId} v{o.extendsVersion}
                      </span>
                    ) : layers.length > 0 ? (
                      <span className="text-[11px] px-1.5 py-0.5 rounded-full bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                        Generic layer · {layers.length} project layer{layers.length === 1 ? "" : "s"}
                      </span>
                    ) : null}
                  </div>
                  {o.description ? (
                    <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
                      {o.description}
                    </p>
                  ) : null}
                  <p className="mt-2 text-xs text-zinc-500">
                    {categories.map((c) => c.label).join(" · ") || "No categories"}
                  </p>
                  <p className="mt-1 text-xs text-zinc-500">
                    {o.modes.length} {o.extendsId ? "own " : ""}modes
                    {o.extendsId ? ` + ${(o.inheritedModes ?? []).length} generic` : ""} · bound to {bound} node
                    {bound === 1 ? "" : "s"} · Open editor →
                  </p>
                </Link>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
