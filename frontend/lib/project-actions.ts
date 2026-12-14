"use server";

import { cookies } from "next/headers";

// Mirrors ACTIVE_PROJECT_COOKIE in lib/active-project.ts; a "use server"
// module may only export async functions.
const COOKIE = "lf_project";

export async function setActiveProject(projectId: string | null): Promise<void> {
  const store = await cookies();
  if (projectId) {
    store.set(COOKIE, projectId, { path: "/", sameSite: "lax", maxAge: 60 * 60 * 24 * 365 });
  } else {
    store.delete(COOKIE);
  }
}
