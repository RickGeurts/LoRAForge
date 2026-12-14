"use client";

import guide from "@/lib/node-guide.json";

type Setting = { name: string; key: string; explain: string; example: string };
type Entry = {
  title: string;
  group: string;
  summary: string;
  what: string;
  reads: string;
  writes: string;
  settings: Setting[];
  careful: string;
};

const GUIDE = guide as Record<string, Entry>;

export function nodeGuide(type: string): Entry | null {
  return GUIDE[type] ?? null;
}

/**
 * Plain-English explanation of a node type, at the top of its settings
 * drawer. The same text is rendered into public/node-guides/<type>.png
 * (scripts/render-node-guides.mjs), which opens full size from here.
 */
export function NodeGuide({ type }: { type: string }) {
  const entry = nodeGuide(type);
  if (!entry) return null;
  return (
    <details className="group rounded-md border border-sky-200 dark:border-sky-900/60 bg-sky-50/60 dark:bg-sky-950/20">
      <summary className="cursor-pointer px-3 py-2 text-sm text-zinc-900 dark:text-zinc-50">
        <span className="font-medium">What this node does:</span>{" "}
        {entry.summary}
      </summary>
      <div className="px-3 pb-3 space-y-2 text-sm text-zinc-700 dark:text-zinc-300">
        <p>{entry.what}</p>
        <p>
          <span className="font-medium">Reads:</span> {entry.reads}
          <br />
          <span className="font-medium">Writes:</span> {entry.writes}
        </p>
        {entry.settings.length ? (
          <dl className="space-y-1.5">
            {entry.settings.map((s) => (
              <div key={s.key}>
                <dt className="font-medium">{s.name}</dt>
                <dd>
                  {s.explain}{" "}
                  <span className="text-zinc-500">
                    Example: <code>{s.example}</code>
                  </span>
                </dd>
              </div>
            ))}
          </dl>
        ) : null}
        <p className="text-red-800 dark:text-red-300">
          <span className="font-medium">Be careful:</span> {entry.careful}
        </p>
        <a
          href={`/node-guides/${type}.png`}
          target="_blank"
          rel="noreferrer"
          className="inline-block text-xs underline text-zinc-600 dark:text-zinc-400"
        >
          Open the one-page picture of this node
        </a>
      </div>
    </details>
  );
}
