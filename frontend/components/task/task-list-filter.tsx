"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

export function TaskListFilter({ show, q }: { show: string; q: string }) {
  const router = useRouter();
  const [query, setQuery] = useState(q);

  const go = (nextShow: string, nextQ: string) => {
    const params = new URLSearchParams();
    if (nextShow !== "all") params.set("show", nextShow);
    if (nextQ.trim()) params.set("q", nextQ.trim());
    const qs = params.toString();
    router.push(qs ? `/tasks?${qs}` : "/tasks");
  };

  return (
    <form
      className="flex flex-wrap items-center gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        go(show, query);
      }}
    >
      <label className="flex items-center gap-2 text-sm text-zinc-600 dark:text-zinc-400">
        Show
        <select
          value={show}
          onChange={(e) => go(e.target.value, query)}
          className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-sm"
        >
          <option value="all">All kinds</option>
          <option value="classifier">Classifiers</option>
          <option value="generator">Generators</option>
          <option value="archived">Archived</option>
        </select>
      </label>
      <input
        aria-label="Search tasks"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="Search name, label or id"
        className="rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5 text-sm w-60"
      />
    </form>
  );
}
