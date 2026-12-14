"use client";

import {
  Check,
  CircleAlert,
  Info,
  X,
} from "lucide-react";

import type { ReviewAnswer, ReviewBlock, ReviewClause } from "@/lib/api";
import { BLOCKS, labelColour, lines, niceLabel, readPath } from "@/lib/review-gate";
import type { TaggableStep } from "@/components/review-panel";
import { TagPicker } from "@/components/review-gate/tag-picker";

export type BlockContext = {
  facts: Record<string, unknown>;
  clauses: ReviewClause[];
  clauseSources: string[];
  taggableSteps: TaggableStep[];
  // "nodeId::modeId" keys.
  tags: Set<string>;
  toggleTag: (key: string) => void;
  onShowClause?: (clause: ReviewClause) => void;
};

const input =
  "w-full rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2.5 py-1.5 text-sm text-zinc-900 dark:text-zinc-50 focus:outline-none focus:ring-2 focus:ring-violet-500/40 disabled:opacity-60";

function pct(v: number) {
  return `${Math.round(v * 100)}%`;
}

function decisionSoFar(facts: Record<string, unknown>): { decision: string | null; confidence: number | null; from: string } {
  const out = facts.decision_output as { decision?: string; confidence?: number | null; source?: string } | undefined;
  if (out?.decision) return { decision: out.decision, confidence: out.confidence ?? null, from: `Decision Output (${out.source})` };
  if (typeof facts.ai_verdict === "string" && facts.ai_verdict) {
    return {
      decision: facts.ai_verdict,
      confidence: typeof facts.ai_confidence === "number" ? facts.ai_confidence : null,
      from: "AI Confidence Filter",
    };
  }
  return { decision: null, confidence: null, from: "" };
}

export function BlockLabel({ block }: { block: ReviewBlock }) {
  const ask = BLOCKS[block.type]?.kind === "ask";
  return (
    <>
      <p className="text-sm font-medium text-zinc-900 dark:text-zinc-50">
        {block.label || <span className="text-zinc-400">(no label yet)</span>}
        {ask && block.required ? (
          <span className="text-red-600 ml-1" aria-label="required">
            *
          </span>
        ) : null}
      </p>
      {block.help ? <p className="text-xs text-zinc-500 mt-0.5">{block.help}</p> : null}
    </>
  );
}

function Toggle({
  on,
  onClick,
  disabled,
  children,
  tone = "violet",
}: {
  on: boolean;
  onClick: () => void;
  disabled?: boolean;
  children: React.ReactNode;
  tone?: "violet" | "emerald" | "red" | "amber";
}) {
  const active = {
    violet: "bg-violet-600 border-violet-600 text-white",
    emerald: "bg-emerald-600 border-emerald-600 text-white",
    red: "bg-red-600 border-red-600 text-white",
    amber: "bg-amber-500 border-amber-500 text-white",
  }[tone];
  return (
    <button
      type="button"
      aria-pressed={on}
      disabled={disabled}
      onClick={onClick}
      className={`text-sm px-3 py-1.5 rounded-md border transition-colors disabled:opacity-60 ${
        on ? active : "border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:border-zinc-500"
      }`}
    >
      {children}
    </button>
  );
}

/** One block as the reviewer sees it. The builder's preview uses it too. */
export function BlockView({
  block,
  ctx,
  answer,
  setAnswer,
  disabled = false,
}: {
  block: ReviewBlock;
  ctx: BlockContext;
  answer: ReviewAnswer | undefined;
  setAnswer: (next: ReviewAnswer | undefined) => void;
  disabled?: boolean;
}) {
  const a = answer?.answer;
  const set = (value: unknown, extra: Partial<ReviewAnswer> = {}) =>
    setAnswer({ ...(answer ?? { answer: null }), ...extra, answer: value });

  switch (block.type) {
    case "summary": {
      const d = decisionSoFar(ctx.facts);
      return (
        <div>
          <BlockLabel block={block} />
          {d.decision ? (
            <div className="mt-2">
              <p className="text-2xl font-semibold tracking-tight text-zinc-900 dark:text-zinc-50">
                {niceLabel(d.decision)}
              </p>
              <p className="text-xs text-zinc-500 mt-1">
                From {d.from}
                {d.confidence === null ? " · confidence not measured" : ` · ${pct(d.confidence)} confidence`}
              </p>
            </div>
          ) : (
            <p className="mt-2 text-sm text-zinc-500">
              No step has fixed a decision yet. Read the step outputs below.
            </p>
          )}
        </div>
      );
    }
    case "confidence": {
      const [found, raw] = readPath(ctx.facts, block.field || "ai_confidence");
      const v = Number(raw);
      const t = Number(block.threshold ?? 0.8);
      return (
        <div>
          <BlockLabel block={block} />
          {!found || raw === null || Number.isNaN(v) ? (
            <p className="mt-2 text-sm text-zinc-500">No step measured this number for this run.</p>
          ) : (
            <>
              <div
                className="relative mt-3 h-2.5 rounded-full bg-zinc-200 dark:bg-zinc-800"
                role="img"
                aria-label={`${pct(v)}, line at ${pct(t)}`}
              >
                <div
                  className={`absolute inset-y-0 left-0 rounded-full ${v >= t ? "bg-emerald-500" : "bg-amber-500"}`}
                  style={{ width: `${Math.min(100, Math.max(0, v * 100))}%` }}
                />
                <div className="absolute -top-1 -bottom-1 w-0.5 bg-zinc-900 dark:bg-zinc-100" style={{ left: `${t * 100}%` }} />
              </div>
              <p className="mt-2 text-xs text-zinc-500">
                <b className="text-zinc-900 dark:text-zinc-50">{pct(v)}</b> measured · line at {pct(t)} ·{" "}
                {v >= t ? (
                  <span className="text-emerald-700 dark:text-emerald-400">above the line</span>
                ) : (
                  <span className="text-amber-700 dark:text-amber-400">below the line</span>
                )}
              </p>
            </>
          )}
        </div>
      );
    }
    case "rules": {
      const vr = ctx.facts.validation_result as
        | { rules?: { id: string; name: string; status: string; reason?: string }[] }
        | undefined;
      const rules = (vr?.rules ?? []).filter((r) => !block.onlyFailed || r.status !== "pass");
      return (
        <div>
          <BlockLabel block={block} />
          {!vr?.rules ? (
            <p className="mt-2 text-sm text-zinc-500">No Validator ran before this review.</p>
          ) : rules.length === 0 ? (
            <p className="mt-2 text-sm text-emerald-700 dark:text-emerald-400">Every rule passed.</p>
          ) : (
            <ul className="mt-2 space-y-1.5">
              {rules.map((r) => (
                <li key={r.id} className="flex gap-2 text-sm">
                  <span
                    className={`mt-0.5 h-4 w-4 shrink-0 rounded-full grid place-items-center text-white ${
                      r.status === "pass" ? "bg-emerald-500" : r.status === "fail" ? "bg-red-500" : "bg-amber-500"
                    }`}
                  >
                    {r.status === "pass" ? <Check size={11} /> : <X size={11} />}
                  </span>
                  <span>
                    <span className="text-zinc-900 dark:text-zinc-50">{r.name}</span>
                    {r.reason ? <span className="block text-xs text-zinc-500">{r.reason}</span> : null}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      );
    }
    case "clauses": {
      const types = block.types ?? [];
      const list = ctx.clauses.filter((c) => !types.length || (c.type && types.includes(c.type)));
      return (
        <div>
          <BlockLabel block={block} />
          {list.length === 0 ? (
            <p className="mt-2 text-sm text-zinc-500">No clause with these labels was extracted.</p>
          ) : (
            <ul className="mt-2 space-y-2">
              {list.slice(0, 30).map((c) => (
                <li key={c.index} className="rounded-md border border-zinc-200 dark:border-zinc-800 p-2.5">
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                    <span className="font-mono text-zinc-600 dark:text-zinc-400">{c.anchor}</span>
                    {c.page ? <span className="text-zinc-500">p.{c.page}</span> : null}
                    <span
                      className="px-1.5 rounded text-white"
                      style={{ background: labelColour(c.type) }}
                    >
                      {niceLabel(c.type)}
                    </span>
                    {ctx.onShowClause && c.start !== null ? (
                      <button
                        type="button"
                        onClick={() => ctx.onShowClause?.(c)}
                        className="ml-auto text-sky-700 dark:text-sky-400 hover:underline"
                      >
                        Show in document
                      </button>
                    ) : null}
                  </div>
                  <p className="mt-1 text-sm text-zinc-800 dark:text-zinc-200 line-clamp-4">{c.text}</p>
                </li>
              ))}
            </ul>
          )}
        </div>
      );
    }
    case "output": {
      const [found, value] = block.field ? readPath(ctx.facts, block.field) : [false, undefined];
      return (
        <div>
          <BlockLabel block={block} />
          {found && value !== null && value !== "" ? (
            <pre className="mt-2 whitespace-pre-wrap rounded-md bg-zinc-50 dark:bg-zinc-900 border border-zinc-200 dark:border-zinc-800 p-2.5 text-xs font-mono text-zinc-800 dark:text-zinc-200 max-h-64 overflow-auto">
              {typeof value === "string" ? value : JSON.stringify(value, null, 2)}
            </pre>
          ) : (
            <p className="mt-2 text-sm text-zinc-500">
              {block.field ? `No step wrote "${block.field}" in this run.` : "No value chosen."}
            </p>
          )}
        </div>
      );
    }
    case "instruction":
      return (
        <div className="flex gap-2.5 rounded-md bg-sky-50 dark:bg-sky-950/30 border border-sky-200 dark:border-sky-900/50 p-3">
          <Info size={16} className="shrink-0 mt-0.5 text-sky-600" />
          <div>
            <p className="text-sm font-medium text-sky-950 dark:text-sky-100">{block.label}</p>
            <p className="text-sm text-sky-900/90 dark:text-sky-200/90 whitespace-pre-wrap">{block.text}</p>
          </div>
        </div>
      );
    case "checklist": {
      const picked = new Set(Array.isArray(a) ? (a as number[]) : []);
      return (
        <div>
          <BlockLabel block={block} />
          <div className="mt-2 space-y-1.5">
            {lines(block.items).map((item, i) => (
              <label key={i} className="flex items-start gap-2 text-sm text-zinc-800 dark:text-zinc-200 cursor-pointer">
                <input
                  type="checkbox"
                  disabled={disabled}
                  checked={picked.has(i)}
                  onChange={(e) => {
                    const next = new Set(picked);
                    if (e.target.checked) next.add(i);
                    else next.delete(i);
                    set([...next].sort((x, y) => x - y));
                  }}
                  className="mt-0.5 accent-violet-600"
                />
                {item}
              </label>
            ))}
          </div>
        </div>
      );
    }
    case "yesno": {
      const needReason = (a === "yes" || a === "no") && (block.reasonOn ?? "no") === a;
      return (
        <div>
          <BlockLabel block={block} />
          <div className="mt-2 flex gap-2">
            <Toggle on={a === "yes"} disabled={disabled} tone="emerald" onClick={() => set(a === "yes" ? null : "yes")}>
              Yes
            </Toggle>
            <Toggle on={a === "no"} disabled={disabled} tone="red" onClick={() => set(a === "no" ? null : "no")}>
              No
            </Toggle>
          </div>
          {needReason ? (
            <label className="mt-2 block">
              <span className="text-xs text-zinc-600 dark:text-zinc-400">
                Why? <span className="text-red-600">*</span>
              </span>
              <textarea
                className={`${input} mt-1 min-h-16`}
                disabled={disabled}
                value={answer?.reason ?? ""}
                onChange={(e) => set(a, { reason: e.target.value })}
              />
            </label>
          ) : null}
        </div>
      );
    }
    case "choice": {
      const picked = new Set(Array.isArray(a) ? (a as number[]) : []);
      return (
        <div>
          <BlockLabel block={block} />
          <div className="mt-2 space-y-1.5">
            {lines(block.options).map((opt, i) => (
              <label key={i} className="flex items-center gap-2 text-sm text-zinc-800 dark:text-zinc-200 cursor-pointer">
                <input
                  type={block.multi ? "checkbox" : "radio"}
                  name={`choice_${block.id}`}
                  disabled={disabled}
                  checked={picked.has(i)}
                  onChange={(e) => {
                    if (!block.multi) return set([i]);
                    const next = new Set(picked);
                    if (e.target.checked) next.add(i);
                    else next.delete(i);
                    set([...next].sort((x, y) => x - y));
                  }}
                  className="accent-violet-600"
                />
                {opt}
              </label>
            ))}
          </div>
        </div>
      );
    }
    case "override": {
      const options = lines(block.options);
      const current = decisionSoFar(ctx.facts).decision;
      const value = typeof a === "string" ? a : "";
      return (
        <div>
          <BlockLabel block={block} />
          {options.length ? (
            <select
              className={`${input} mt-2`}
              disabled={disabled}
              value={value}
              onChange={(e) => set(e.target.value || null)}
              aria-label={block.label}
            >
              <option value="">Keep {current ? `"${niceLabel(current)}"` : "the workflow's decision"}</option>
              {options.map((o) => (
                <option key={o} value={o}>
                  Change to &quot;{o}&quot;
                </option>
              ))}
            </select>
          ) : (
            <input
              className={`${input} mt-2`}
              disabled={disabled}
              value={value}
              placeholder={`Leave empty to keep ${current ? `"${niceLabel(current)}"` : "the decision"}`}
              onChange={(e) => set(e.target.value || null)}
            />
          )}
          {value ? (
            <label className="mt-2 block">
              <span className="text-xs text-zinc-600 dark:text-zinc-400">
                Why is &quot;{value}&quot; right? <span className="text-red-600">*</span>
              </span>
              <textarea
                className={`${input} mt-1 min-h-16`}
                disabled={disabled}
                value={answer?.justification ?? ""}
                onChange={(e) => set(value, { justification: e.target.value })}
              />
              <span className="text-[11px] text-zinc-500">
                The record keeps both decisions, with your name and this reason.
              </span>
            </label>
          ) : null}
        </div>
      );
    }
    case "source": {
      const verdicts = (a && typeof a === "object" ? a : {}) as Record<string, string>;
      return (
        <div>
          <BlockLabel block={block} />
          {ctx.clauseSources.length === 0 ? (
            <p className="mt-2 text-sm text-zinc-500">No step cited a source in this run, so there is nothing to judge.</p>
          ) : (
            <ul className="mt-2 space-y-1.5">
              {ctx.clauseSources.map((src) => (
                <li key={src} className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-xs text-zinc-700 dark:text-zinc-300 min-w-0 flex-1 truncate" title={src}>
                    {src}
                  </span>
                  <div className="flex gap-1" role="group" aria-label={`Citation ${src}`}>
                    {(
                      [
                        ["correct", "Correct", "emerald"],
                        ["wrong", "Wrong", "red"],
                        ["irrelevant", "Not relevant", "amber"],
                      ] as const
                    ).map(([k, l, tone]) => (
                      <button
                        key={k}
                        type="button"
                        disabled={disabled}
                        aria-pressed={verdicts[src] === k}
                        onClick={() => {
                          const next = { ...verdicts };
                          if (next[src] === k) delete next[src];
                          else next[src] = k;
                          set(Object.keys(next).length ? next : null);
                        }}
                        className={`text-[11px] px-2 py-0.5 rounded border ${
                          verdicts[src] === k
                            ? tone === "emerald"
                              ? "bg-emerald-600 border-emerald-600 text-white"
                              : tone === "red"
                                ? "bg-red-600 border-red-600 text-white"
                                : "bg-amber-500 border-amber-500 text-white"
                            : "border-zinc-300 dark:border-zinc-700 text-zinc-600 dark:text-zinc-400"
                        }`}
                      >
                        {l}
                      </button>
                    ))}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      );
    }
    case "rating":
      return (
        <div>
          <BlockLabel block={block} />
          <div className="mt-2 flex gap-1.5">
            {[1, 2, 3, 4, 5].map((n) => (
              <Toggle key={n} on={a === n} disabled={disabled} onClick={() => set(a === n ? null : n)}>
                {n}
              </Toggle>
            ))}
          </div>
          <div className="mt-1 flex justify-between text-[11px] text-zinc-500 max-w-60">
            <span>1 · {block.low}</span>
            <span>5 · {block.high}</span>
          </div>
        </div>
      );
    case "note": {
      const text = typeof a === "string" ? a : "";
      const n = text.trim().length;
      const min = Number(block.min ?? 0);
      return (
        <div>
          <BlockLabel block={block} />
          <textarea
            className={`${input} mt-2 min-h-20`}
            disabled={disabled}
            value={text}
            placeholder="Explain in your own words"
            onChange={(e) => set(e.target.value || null)}
            aria-label={block.label}
          />
          {min > 0 ? (
            <p className={`text-[11px] ${n >= min ? "text-emerald-700 dark:text-emerald-400" : "text-zinc-500"}`}>
              {n} of at least {min} characters
            </p>
          ) : null}
        </div>
      );
    }
    case "tags":
      return (
        <div>
          <BlockLabel block={block} />
          {ctx.taggableSteps.length === 0 ? (
            <p className="mt-2 text-sm text-zinc-500 flex items-center gap-1.5">
              <CircleAlert size={14} /> No step that ran has a failure ontology bound, so there is nothing to tag.
            </p>
          ) : (
            <div className="mt-2">
              <TagPicker steps={ctx.taggableSteps} tags={ctx.tags} toggle={ctx.toggleTag} disabled={disabled} />
            </div>
          )}
        </div>
      );
  }
  return null;
}
