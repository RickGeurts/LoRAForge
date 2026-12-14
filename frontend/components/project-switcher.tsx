"use client";

import { useTransition } from "react";
import Link from "next/link";
import { FolderKanban } from "lucide-react";

import type { ProjectSummary } from "@/lib/api";
import { setActiveProject } from "@/lib/project-actions";

/** Sidebar control: which project the lists and create forms work in. */
export function ProjectSwitcher({
  projects,
  activeId,
}: {
  projects: ProjectSummary[];
  activeId: string | null;
}) {
  const [pending, startTransition] = useTransition();

  return (
    <div className="px-3 pt-3">
      <label className="block px-2 text-[11px] uppercase tracking-wide text-zinc-500">
        Project
      </label>
      <div className="mt-1 flex items-center gap-1.5 rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2">
        <FolderKanban size={14} className="text-zinc-500 shrink-0" />
        <select
          aria-label="Active project"
          value={activeId ?? ""}
          disabled={pending}
          onChange={(e) => {
            const next = e.target.value || null;
            startTransition(() => setActiveProject(next));
          }}
          className="w-full bg-transparent py-1.5 text-sm text-zinc-900 dark:text-zinc-50 focus:outline-none disabled:opacity-50"
        >
          <option value="">All projects</option>
          {projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </div>
      {activeId ? (
        <Link
          href={`/projects/${activeId}`}
          className="mt-1 block px-2 text-xs text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
        >
          Project overview →
        </Link>
      ) : null}
    </div>
  );
}
