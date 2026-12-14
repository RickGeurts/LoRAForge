import { cookies } from "next/headers";

import { api, type ProjectSummary } from "@/lib/api";

export const ACTIVE_PROJECT_COOKIE = "lf_project";

export type ProjectScope = {
  projects: ProjectSummary[];
  // The project the analyst picked in the sidebar, or null for "All
  // projects". A cookie naming a project that no longer exists reads as
  // null, so a deleted project can't leave every list silently empty.
  active: ProjectSummary | null;
};

export async function getProjectScope(): Promise<ProjectScope> {
  const projects = await api.projects().catch(() => [] as ProjectSummary[]);
  const id = (await cookies()).get(ACTIVE_PROJECT_COOKIE)?.value ?? null;
  return { projects, active: projects.find((p) => p.id === id) ?? null };
}

export function projectName(projects: ProjectSummary[], id: string | null | undefined): string {
  if (!id) return "No project";
  return projects.find((p) => p.id === id)?.name ?? id;
}
