// Review gate forms: the block catalogue and the rules that decide what
// a reviewer sees and what is still needed before Approve.
//
// The same rules run on the server (backend/app/services/review_form.py),
// and the server is the one that counts. This copy only guides the
// reviewer, so a mismatch shows up as a refused Approve, never as a
// skipped question.

import type {
  GateCondition,
  GateOperator,
  ReviewAnswer,
  ReviewBlock,
  ReviewBlockType,
  ReviewClause,
  ReviewForm,
} from "@/lib/api";

export type BlockKind = "show" | "ask";

export type BlockSetting =
  | { key: "items" | "options" | "text"; label: string; kind: "lines" | "area" }
  | { key: "low" | "high"; label: string; kind: "text" }
  | { key: "min"; label: string; kind: "number" }
  | { key: "threshold"; label: string; kind: "percent" }
  | { key: "multi" | "onlyFailed"; label: string; kind: "bool" }
  | { key: "reasonOn"; label: string; kind: "reasonOn" }
  | { key: "field"; label: string; kind: "field" }
  | { key: "types"; label: string; kind: "labels" };

export type BlockSpec = {
  kind: BlockKind;
  name: string;
  blurb: string;
  // B2 English: what the reviewer gets, and when to use it.
  what: string;
  defaults: Partial<ReviewBlock>;
  settings: BlockSetting[];
};

export const BLOCKS: Record<ReviewBlockType, BlockSpec> = {
  summary: {
    kind: "show",
    name: "Decision summary",
    blurb: "The AI decision, in big letters",
    what: "Shows what the workflow decided so far. Put it first, so the reviewer knows what they are signing.",
    defaults: { label: "What the workflow concluded" },
    settings: [],
  },
  confidence: {
    kind: "show",
    name: "Confidence meter",
    blurb: "A measured confidence against a line",
    what: "Draws a measured number as a bar with a line you choose. It never invents a number: if no step measured one, the meter says so.",
    defaults: { label: "How sure the model is", field: "ai_confidence", threshold: 0.8 },
    settings: [
      { key: "field", label: "Which number", kind: "field" },
      { key: "threshold", label: "Draw the line at", kind: "percent" },
    ],
  },
  rules: {
    kind: "show",
    name: "Rule results",
    blurb: "Each Validator rule, pass or fail",
    what: "Lists the Validator's rules with pass or fail and the reason for each.",
    defaults: { label: "Rule checks", onlyFailed: false },
    settings: [{ key: "onlyFailed", label: "Show failed rules only", kind: "bool" }],
  },
  clauses: {
    kind: "show",
    name: "Clause list",
    blurb: "Clauses with their place in the document",
    what: "Shows extracted clauses with file, page and section, so the reviewer can check them against the document.",
    defaults: { label: "Relevant clauses", types: [] },
    settings: [{ key: "types", label: "Clause labels to show (none = all)", kind: "labels" }],
  },
  output: {
    kind: "show",
    name: "Step output",
    blurb: "What one AI step answered",
    what: "Shows the answer of one step, word for word.",
    defaults: { label: "Classifier answer", field: "" },
    settings: [{ key: "field", label: "Which value", kind: "field" }],
  },
  instruction: {
    kind: "show",
    name: "Instruction",
    blurb: "A note for the reviewer",
    what: "A short instruction in a coloured box. Use it for anything the reviewer must not forget.",
    defaults: { label: "Before you decide", text: "Check the clause against the latest supplement." },
    settings: [{ key: "text", label: "Instruction text", kind: "area" }],
  },
  checklist: {
    kind: "ask",
    name: "Checklist",
    blurb: "Items the reviewer must tick",
    what: "A list of things the reviewer confirms. When required, every item must be ticked.",
    defaults: {
      label: "I have checked",
      items: "The prospectus is the final version\nThe clause page numbers match the document",
      required: true,
    },
    settings: [{ key: "items", label: "Items, one per line", kind: "lines" }],
  },
  yesno: {
    kind: "ask",
    name: "Yes / No",
    blurb: "A question, with a reason on No",
    what: "A clear yes or no question. You can ask for a written reason when the answer is No (or Yes).",
    defaults: { label: "Do you agree with the decision?", reasonOn: "no", required: true },
    settings: [{ key: "reasonOn", label: "Ask for a reason when the answer is", kind: "reasonOn" }],
  },
  choice: {
    kind: "ask",
    name: "Choice",
    blurb: "Pick one or several options",
    what: "A list of options. Let the reviewer pick one, or several.",
    defaults: {
      label: "Main risk you see",
      options: "Security interest\nCall option too early\nWrong document",
      multi: false,
    },
    settings: [
      { key: "options", label: "Options, one per line", kind: "lines" },
      { key: "multi", label: "Allow several answers", kind: "bool" },
    ],
  },
  override: {
    kind: "ask",
    name: "Change the decision",
    blurb: "Correct the decision, with a reason",
    what: "Lets the reviewer replace the AI decision. A justification is always needed, and the record keeps both decisions.",
    defaults: { label: "Correct the decision if it is wrong", options: "Eligible\nNot eligible\nNeeds more information" },
    settings: [{ key: "options", label: "Decisions the reviewer can choose, one per line (empty = free text)", kind: "lines" }],
  },
  source: {
    kind: "ask",
    name: "Confirm sources",
    blurb: "Judge each cited clause",
    what: "The reviewer marks each citation as correct, wrong, or not relevant. The verdicts are on the record.",
    defaults: { label: "Are these citations correct?", required: true },
    settings: [],
  },
  rating: {
    kind: "ask",
    name: "Rating",
    blurb: "A 1 to 5 scale",
    what: "A five-point scale with words at both ends.",
    defaults: { label: "Quality of the AI reasoning", low: "Poor", high: "Excellent" },
    settings: [
      { key: "low", label: "Word for 1", kind: "text" },
      { key: "high", label: "Word for 5", kind: "text" },
    ],
  },
  note: {
    kind: "ask",
    name: "Written note",
    blurb: "Free text, with a minimum length",
    what: "A text box. A minimum length stops one-word answers.",
    defaults: { label: "Your reasoning", min: 30, required: true },
    settings: [{ key: "min", label: "Minimum characters", kind: "number" }],
  },
  tags: {
    kind: "ask",
    name: "Failure tags",
    blurb: "Tag what went wrong",
    what: "Failure modes from the failure ontology bound to each step. Tags are counted per step on the failure map.",
    defaults: { label: "What went wrong (if anything)" },
    settings: [],
  },
};

export const SHOW_TYPES = (Object.keys(BLOCKS) as ReviewBlockType[]).filter(
  (t) => BLOCKS[t].kind === "show",
);
export const ASK_TYPES = (Object.keys(BLOCKS) as ReviewBlockType[]).filter(
  (t) => BLOCKS[t].kind === "ask",
);
export const isAsk = (b: ReviewBlock) => BLOCKS[b.type]?.kind === "ask";

export const OPERATORS: { op: GateOperator; words: string; needsValue: boolean }[] = [
  { op: "equals", words: "is", needsValue: true },
  { op: "not_equals", words: "is not", needsValue: true },
  { op: "contains", words: "contains", needsValue: true },
  { op: "gte", words: "is at least", needsValue: true },
  { op: "lt", words: "is below", needsValue: true },
  { op: "is_true", words: "is true", needsValue: false },
  { op: "is_false", words: "is false", needsValue: false },
  { op: "exists", words: "is answered / has a value", needsValue: false },
];

// Run values a builder can pick, in words. Any other dotted path works
// too; these are the ones the standard nodes write.
export const RUN_FIELDS: { path: string; label: string }[] = [
  { path: "ai_confidence", label: "Model confidence (AI Confidence Filter)" },
  { path: "ai_verdict", label: "AI decision (AI Confidence Filter)" },
  { path: "validation_result.score", label: "Validator score" },
  { path: "validation_result.failed", label: "Number of failed rules" },
  { path: "decision_output.decision", label: "Decision so far (Decision Output)" },
];

export function lines(value: unknown): string[] {
  return String(value ?? "")
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
}

export function allBlocks(form: ReviewForm): ReviewBlock[] {
  return form.sections.flatMap((s) => s.components);
}

export function newId(prefix: string): string {
  return `${prefix}_${Math.random().toString(36).slice(2, 8)}`;
}

export function newBlock(type: ReviewBlockType): ReviewBlock {
  const spec = BLOCKS[type];
  return {
    id: newId(type),
    type,
    label: "",
    ...structuredClone(spec.defaults),
  } as ReviewBlock;
}

export function exampleForm(): ReviewForm {
  const b = (type: ReviewBlockType, extra: Partial<ReviewBlock> = {}): ReviewBlock => ({
    ...newBlock(type),
    ...extra,
  });
  const agree = b("yesno", { id: "agree" });
  return {
    id: newId("gate"),
    version: 1,
    title: "MREL eligibility sign-off",
    intro: "Check the AI's decision against the document before it is recorded.",
    layout: "document",
    document: { labels: [], allowRelabel: true, allowAdd: true, requireAll: true },
    sections: [
      {
        id: "s_found",
        title: "What the workflow found",
        components: [b("summary"), b("confidence"), b("rules", { onlyFailed: true })],
      },
      {
        id: "s_check",
        title: "Check the evidence",
        components: [b("checklist")],
      },
      {
        id: "s_decide",
        title: "Your decision",
        components: [
          agree,
          b("override", { showIf: { source: "answer:agree", op: "equals", value: "no" } }),
          b("note", {
            help: "Needed because the model was less than 80% sure.",
            showIf: { source: "run:ai_confidence", op: "lt", value: "0.8" },
          }),
          b("tags"),
        ],
      },
    ],
    approveWhen: [],
  };
}

// ---- Conditions --------------------------------------------------------

const TRUE_WORDS = new Set(["true", "yes", "passed", "pass", "1"]);
const FALSE_WORDS = new Set(["false", "no", "failed", "fail", "0"]);

export function readPath(state: Record<string, unknown>, path: string): [boolean, unknown] {
  let current: unknown = state;
  for (const part of path.split(".")) {
    if (current && typeof current === "object" && part in (current as Record<string, unknown>)) {
      current = (current as Record<string, unknown>)[part];
    } else {
      return [false, undefined];
    }
  }
  return [true, current];
}

function pyStr(v: unknown): string {
  if (v === true) return "True";
  if (v === false) return "False";
  if (v === null || v === undefined) return "None";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

function evaluateOp(op: GateOperator, actual: unknown, expected: string): boolean {
  if (op === "exists") return actual !== null && actual !== undefined && pyStr(actual).trim() !== "";
  if (op === "is_true" || op === "is_false") {
    const t = pyStr(actual).trim().toLowerCase();
    const b = TRUE_WORDS.has(t) ? true : FALSE_WORDS.has(t) ? false : null;
    if (b === null) return false;
    return op === "is_true" ? b : !b;
  }
  if (op === "gte" || op === "lt") {
    const n = Number(actual);
    const limit = Number(expected);
    if (actual === "" || actual === null || Number.isNaN(n) || expected.trim() === "" || Number.isNaN(limit)) return false;
    return op === "gte" ? n >= limit : n < limit;
  }
  const text = pyStr(actual).trim().toLowerCase();
  const want = expected.trim().toLowerCase();
  if (op === "equals") return text === want;
  if (op === "not_equals") return text !== want;
  if (op === "contains") return text.includes(want);
  return false;
}

export function answerValue(block: ReviewBlock, resp: ReviewAnswer | undefined): unknown {
  const answer = resp?.answer;
  if (answer === undefined || answer === null) return null;
  if (block.type === "checklist" || block.type === "choice") {
    const opts = lines(block.type === "checklist" ? block.items : block.options);
    const picked = (answer as number[]).map((i) => opts[i]).filter(Boolean);
    return picked.length ? picked.join(" ") : null;
  }
  if (block.type === "source" && typeof answer === "object") {
    return Object.values(answer as Record<string, string>).join(" ") || null;
  }
  if (block.type === "tags" && Array.isArray(answer)) return answer.join(" ") || null;
  return answer;
}

export function holds(
  cond: GateCondition | null | undefined,
  facts: Record<string, unknown>,
  form: ReviewForm,
  answers: Record<string, ReviewAnswer>,
): boolean {
  if (!cond || !cond.source) return true;
  const [kind, ...rest] = cond.source.split(":");
  const ref = rest.join(":");
  let found: boolean;
  let value: unknown;
  if (kind === "answer") {
    const block = allBlocks(form).find((b) => b.id === ref);
    value = block ? answerValue(block, answers[ref]) : null;
    found = value !== null && value !== undefined && value !== "";
  } else {
    [found, value] = readPath(facts, ref);
  }
  if (!found && cond.op !== "exists") return false;
  return evaluateOp(cond.op, value, String(cond.value ?? ""));
}

export function conditionText(cond: GateCondition, form: ReviewForm): string {
  const [kind, ...rest] = cond.source.split(":");
  const ref = rest.join(":");
  let subject: string;
  if (kind === "answer") {
    const block = allBlocks(form).find((b) => b.id === ref);
    subject = block ? `the answer to "${block.label}"` : "a removed question";
  } else {
    subject = RUN_FIELDS.find((f) => f.path === ref)?.label.replace(/ \(.*\)$/, "") ?? ref;
  }
  const op = OPERATORS.find((o) => o.op === cond.op);
  if (!op) return `${subject} ${cond.op}`;
  if (!op.needsValue) return `${subject} ${op.words}`;
  const v = String(cond.value ?? "");
  return `${subject} ${op.words} ${/^[0-9.]+$/.test(v) && Number(v) <= 1 && (ref.includes("confidence") || ref.includes("score")) ? `${Math.round(Number(v) * 100)}%` : `"${v}"`}`;
}

// ---- What is still needed ---------------------------------------------

export type Need = { blockId: string | null; text: string; done: boolean };

export function evaluateForm(
  form: ReviewForm,
  facts: Record<string, unknown>,
  answers: Record<string, ReviewAnswer>,
  opts: { clauseSources: string[]; highlighted: ReviewClause[]; judged: Set<number> },
): { visible: Set<string>; needs: Need[] } {
  const visible = new Set<string>();
  const needs: Need[] = [];
  for (const block of allBlocks(form)) {
    if (!holds(block.showIf, facts, form, answers)) continue;
    visible.add(block.id);
    if (!isAsk(block)) continue;
    const resp = answers[block.id];
    const a = resp?.answer;
    const label = block.label || block.id;
    if (block.required) {
      let done: boolean;
      let text = `Answer "${label}"`;
      if (block.type === "checklist") {
        done = Array.isArray(a) && new Set(a).size >= lines(block.items).length;
        text = `Tick every item in "${label}"`;
      } else if (block.type === "note") {
        done = String(a ?? "").trim().length >= Math.max(Number(block.min ?? 0), 1);
        text = `Write at least ${block.min ?? 0} characters in "${label}"`;
      } else if (block.type === "source") {
        const verdicts = (a ?? {}) as Record<string, string>;
        done = opts.clauseSources.every((s) => verdicts[s]);
        text = `Judge every citation in "${label}"`;
      } else {
        done = !(a === undefined || a === null || a === "" || (Array.isArray(a) && !a.length));
      }
      needs.push({ blockId: block.id, text, done });
    }
    if (block.type === "yesno" && (a === "yes" || a === "no") && (block.reasonOn ?? "no") === a) {
      needs.push({ blockId: block.id, text: `Give a reason for your answer to "${label}"`, done: !!resp?.reason?.trim() });
    }
    if (block.type === "override" && a) {
      needs.push({ blockId: block.id, text: "Justify the changed decision", done: !!resp?.justification?.trim() });
    }
  }
  if (form.layout === "document" && form.document?.requireAll) {
    const left = opts.highlighted.filter((c) => !opts.judged.has(c.index)).length;
    needs.push({
      blockId: null,
      text: left ? `Judge every highlighted clause (${left} left)` : "Judge every highlighted clause",
      done: left === 0,
    });
  }
  for (const cond of form.approveWhen ?? []) {
    if (!cond.source) continue;
    needs.push({
      blockId: null,
      text: `Approval rule: ${conditionText(cond, form)}`,
      done: holds(cond, facts, form, answers),
    });
  }
  return { visible, needs };
}

// ---- Builder checks (advice; the server refuses only hard errors) -------

export type Advice = { bad: boolean; text: string };

export function formAdvice(form: ReviewForm): Advice[] {
  const out: Advice[] = [];
  const blocks = allBlocks(form);
  const order = blocks.map((b) => b.id);
  if (!blocks.some(isAsk)) {
    out.push({ bad: true, text: "There is no question, so only Approve or Reject will be recorded." });
  }
  const seen = new Set<string>();
  for (const b of blocks.filter(isAsk)) {
    const l = b.label.trim().toLowerCase();
    if (!l) out.push({ bad: true, text: `A ${BLOCKS[b.type].name} block has no question text.` });
    else if (seen.has(l)) out.push({ bad: true, text: `Two questions are called "${b.label}". Give each its own label.` });
    seen.add(l);
  }
  for (const b of blocks) {
    const src = b.showIf?.source;
    if (src?.startsWith("answer:")) {
      const j = order.indexOf(src.slice(7));
      if (j < 0) out.push({ bad: true, text: `"${b.label}" depends on a question that was removed.` });
      else if (j >= order.indexOf(b.id)) out.push({ bad: true, text: `"${b.label}" depends on a question that comes after it. Move it lower.` });
    }
  }
  for (const s of form.sections) {
    if (!s.components.length) out.push({ bad: true, text: `Section "${s.title}" is empty.` });
  }
  for (const r of form.approveWhen ?? []) {
    if (r.source?.startsWith("answer:") && !blocks.some((b) => `answer:${b.id}` === r.source)) {
      out.push({ bad: true, text: "An approval rule uses a question that was removed." });
    }
  }
  if (!out.length) {
    out.push({ bad: false, text: "Every block can be shown, labels are unique and nothing depends on a later answer." });
  }
  return out;
}

// Clause label colours, the same in the builder and the document pane.
const LABEL_COLOURS: Record<string, string> = {
  security: "#ea580c",
  status: "#2563eb",
  call_option: "#7c3aed",
  ranking: "#0891b2",
  maturity: "#16a34a",
  governing_law: "#64748b",
  issuer: "#be185d",
};
const FALLBACK = ["#0d9488", "#ca8a04", "#9333ea", "#dc2626", "#4f46e5"];

export function labelColour(label: string | null | undefined): string {
  if (!label) return "#71717a";
  if (LABEL_COLOURS[label]) return LABEL_COLOURS[label];
  let h = 0;
  for (const ch of label) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return FALLBACK[h % FALLBACK.length];
}

export const niceLabel = (s: string | null | undefined) =>
  String(s ?? "").replace(/_/g, " ");
