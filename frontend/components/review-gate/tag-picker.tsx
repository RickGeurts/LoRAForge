"use client";

import { groupedModes, type TaggableStep } from "@/components/review-panel";

/** Failure modes per step, from the ontology bound to it as it ran. */
export function TagPicker({
  steps,
  tags,
  toggle,
  disabled,
}: {
  steps: TaggableStep[];
  tags: Set<string>;
  toggle: (key: string) => void;
  disabled?: boolean;
}) {
  return (
    <div className="space-y-2">
      {steps.map((step) => {
        const picked = [...tags].filter((k) => k.startsWith(`${step.nodeId}::`)).length;
        return (
          <details
            key={step.nodeId}
            className="rounded-md border border-zinc-200 dark:border-zinc-800"
          >
            <summary className="cursor-pointer px-3 py-2 text-sm text-zinc-900 dark:text-zinc-50 flex items-center gap-2">
              <span className="font-medium">{step.label}</span>
              {picked > 0 ? (
                <span className="text-[10px] px-1.5 rounded-full bg-violet-600 text-white">
                  {picked} tagged
                </span>
              ) : null}
            </summary>
            <div className="px-3 pb-3 space-y-2">
              {groupedModes(step).map(({ category, modes }) => (
                <div key={category.id}>
                  <p className="text-[11px] text-zinc-500 mb-1">{category.label}</p>
                  <div className="flex flex-wrap gap-1.5">
                    {(modes.length ? modes : [category]).map((m) => {
                      const key = `${step.nodeId}::${m.id}`;
                      const on = tags.has(key);
                      return (
                        <button
                          key={m.id}
                          type="button"
                          disabled={disabled}
                          aria-pressed={on}
                          onClick={() => toggle(key)}
                          title={m.description || undefined}
                          className={`text-xs px-2 py-1 rounded-full border transition-colors disabled:opacity-50 ${
                            on
                              ? "bg-violet-600 text-white border-violet-600"
                              : "border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:border-violet-500"
                          }`}
                        >
                          {m.label}
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          </details>
        );
      })}
    </div>
  );
}
