import Link from "next/link";

import type { ProjectSummary } from "@/lib/api";

/** Says which project a list is filtered to, so a short list never
 *  looks like missing data. */
export function ProjectScopeNote({
  active,
  what,
}: {
  active: ProjectSummary | null;
  what: string;
}) {
  if (!active) {
    return (
      <p className="text-xs text-zinc-500">
        Showing {what} from all projects. Pick a project in the sidebar to focus on one.
      </p>
    );
  }
  return (
    <p className="text-xs text-zinc-500">
      Showing {what} in{" "}
      <Link
        href={`/projects/${active.id}`}
        className="font-medium text-zinc-700 dark:text-zinc-300 hover:underline"
      >
        {active.name}
      </Link>
      {active.context ? ` (${active.context})` : ""}. Switch to “All projects” in the sidebar to see everything.
    </p>
  );
}
