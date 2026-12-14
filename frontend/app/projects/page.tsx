import Link from "next/link";

import { PageHeader } from "@/components/page-header";
import { ProjectForm } from "@/components/project-form";
import { api, type ProjectSummary } from "@/lib/api";

export default async function ProjectsPage() {
  let projects: ProjectSummary[] = [];
  let error: string | null = null;
  try {
    projects = await api.projects();
  } catch (e) {
    error = e instanceof Error ? e.message : "Unknown error";
  }

  return (
    <div className="flex flex-col">
      <PageHeader
        title="Projects"
        description="One project per regulatory workstream. A project owns its workflows, failure ontologies and datasets; adapters and tasks are shared across projects. Runs keep the project they ran in."
      />
      <section className="px-8 py-6 space-y-5 max-w-3xl">
        {error ? (
          <div className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900 p-4 text-sm text-amber-900 dark:text-amber-200">
            Backend unreachable — start the FastAPI server on :8001. ({error})
          </div>
        ) : null}

        <ProjectForm />

        {error ? null : projects.length === 0 ? (
          <p className="text-sm text-zinc-500">No projects yet.</p>
        ) : (
          <div className="space-y-3">
            {projects.map((p) => (
              <Link
                key={p.id}
                href={`/projects/${p.id}`}
                className="block rounded-lg border border-zinc-200 dark:border-zinc-800 shadow-sm bg-white dark:bg-zinc-950 hover:border-zinc-300 dark:hover:border-zinc-700 transition-colors p-5"
              >
                <div className="flex items-baseline gap-3">
                  <h2 className="font-medium text-zinc-900 dark:text-zinc-50">{p.name}</h2>
                  {p.context ? <span className="text-xs text-zinc-500">{p.context}</span> : null}
                </div>
                {p.description ? (
                  <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">{p.description}</p>
                ) : null}
                <p className="mt-2 text-xs text-zinc-500">
                  {p.counts.workflows} workflow{p.counts.workflows === 1 ? "" : "s"} ·{" "}
                  {p.counts.failureOntologies} failure ontolog
                  {p.counts.failureOntologies === 1 ? "y" : "ies"} · {p.counts.datasets} dataset
                  {p.counts.datasets === 1 ? "" : "s"} · {p.counts.runs} run
                  {p.counts.runs === 1 ? "" : "s"} · Open →
                </p>
              </Link>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
