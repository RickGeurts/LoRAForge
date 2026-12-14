"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, ExternalLink, FileText, Pencil, Plus, ShieldCheck, ShieldAlert, X } from "lucide-react";

import { api, type ClauseVerdict, type DocumentWindow, type ReviewClause, type ReviewDocument } from "@/lib/api";
import { labelColour, niceLabel } from "@/lib/review-gate";

export type Judgement = { verdict: ClauseVerdict; newLabel?: string; note?: string };
export type AddedDraft = { filename: string; start: number; end: number; label: string; text: string };

// How much text around a clause is loaded at first, and per "more".
const CONTEXT = 4000;
const STEP = 8000;
const MAX_WINDOW = 40000;

type Segment = { start: number; end: number; clause: ReviewClause | null; added: number | null };

function segments(win: DocumentWindow, clauses: ReviewClause[], added: AddedDraft[]): Segment[] {
  type Mark = { start: number; end: number; clause: ReviewClause | null; added: number | null };
  const marks: Mark[] = [
    ...clauses
      .filter((c) => c.start !== null && c.end !== null && c.end! > win.start && c.start! < win.end)
      .map((c) => ({ start: Math.max(c.start!, win.start), end: Math.min(c.end!, win.end), clause: c, added: null })),
    ...added
      .map((a, i) => ({ a, i }))
      .filter(({ a }) => a.filename === win.filename && a.end > win.start && a.start < win.end)
      .map(({ a, i }) => ({ start: Math.max(a.start, win.start), end: Math.min(a.end, win.end), clause: null, added: i })),
  ].sort((x, y) => x.start - y.start);
  const out: Segment[] = [];
  let pos = win.start;
  for (const m of marks) {
    if (m.start < pos) continue; // overlapping marks: the first one wins
    if (m.start > pos) out.push({ start: pos, end: m.start, clause: null, added: null });
    out.push(m);
    pos = m.end;
  }
  if (pos < win.end) out.push({ start: pos, end: win.end, clause: null, added: null });
  return out;
}

/**
 * The document beside the form: the run's own text (hash-checked on the
 * server), with every clause the builder chose highlighted in its label
 * colour. The reviewer judges each one, and can add a clause the model
 * missed by selecting text.
 */
export function DocumentPane({
  runId,
  documents,
  clauses,
  focus,
  labels,
  allowRelabel,
  allowAdd,
  judgements,
  setJudgement,
  added,
  setAdded,
  disabled,
}: {
  runId: string;
  documents: ReviewDocument[];
  // Highlighted clauses only.
  clauses: ReviewClause[];
  focus: { clause: ReviewClause; nonce: number } | null;
  labels: string[];
  allowRelabel: boolean;
  allowAdd: boolean;
  judgements: Map<number, Judgement>;
  setJudgement: (index: number, j: Judgement | null) => void;
  added: AddedDraft[];
  setAdded: (next: AddedDraft[]) => void;
  disabled?: boolean;
}) {
  const firstDoc = clauses.find((c) => c.documentIndex !== null)?.documentIndex ?? documents[0]?.index ?? 0;
  const [docIndex, setDocIndex] = useState<number>(firstDoc);
  const [win, setWin] = useState<DocumentWindow | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [pick, setPick] = useState<{ start: number; end: number; text: string } | null>(null);
  const [pickLabel, setPickLabel] = useState(labels[0] ?? "");
  const scroller = useRef<HTMLDivElement>(null);
  const doc = documents.find((d) => d.index === docIndex);

  const load = useCallback(
    async (index: number, start: number, end: number, scrollTo?: number) => {
      const d = documents.find((x) => x.index === index);
      if (!d) return;
      if (!d.verified) {
        setWin(null);
        setError(d.problem ?? "This document's text does not match what the run read, so it is not shown.");
        return;
      }
      const s = Math.max(0, start);
      const e = Math.min(d.textChars, Math.max(s + 1, end), s + MAX_WINDOW);
      try {
        const w = await api.documentText(runId, index, s, e);
        setError(null);
        setWin(w);
        if (scrollTo !== undefined) {
          requestAnimationFrame(() => {
            const el = scroller.current?.querySelector(`[data-clause="${scrollTo}"]`);
            el?.scrollIntoView({ block: "center", behavior: "smooth" });
          });
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not load the document.");
      }
    },
    [documents, runId],
  );

  // Open on the first highlighted clause of the document, or its start.
  useEffect(() => {
    const first = clauses.find((c) => c.documentIndex === docIndex && c.start !== null);
    const at = first?.start ?? 0;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loading text is the effect
    void load(docIndex, at - CONTEXT, at + CONTEXT * 2, first?.index);
  }, [docIndex, clauses, load]);

  // "Show in document" from the form.
  useEffect(() => {
    if (!focus || focus.clause.documentIndex === null || focus.clause.start === null) return;
    const c = focus.clause;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- following the reviewer's click
    setSelected(c.index);
    if (c.documentIndex !== docIndex) setDocIndex(c.documentIndex!);
    if (!win || c.documentIndex !== docIndex || c.start! < win.start || c.end! > win.end) {
      void load(c.documentIndex!, c.start! - CONTEXT, c.end! + CONTEXT, c.index);
    } else {
      scroller.current
        ?.querySelector(`[data-clause="${c.index}"]`)
        ?.scrollIntoView({ block: "center", behavior: "smooth" });
    }
    // Only when the reviewer asks again (nonce), not when the window moves.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus?.nonce]);

  const docClauses = useMemo(() => clauses.filter((c) => c.documentIndex === docIndex), [clauses, docIndex]);
  const segs = useMemo(() => (win ? segments(win, docClauses, added) : []), [win, docClauses, added]);
  const judgedHere = docClauses.filter((c) => judgements.has(c.index)).length;
  const selectedClause = docClauses.find((c) => c.index === selected) ?? null;

  const onMouseUp = () => {
    if (!allowAdd || disabled || !win) return;
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) return setPick(null);
    const range = sel.getRangeAt(0);
    const offsetOf = (node: Node, offset: number): number | null => {
      const el = (node.nodeType === Node.TEXT_NODE ? node.parentElement : (node as Element))?.closest("[data-at]");
      if (!el) return null;
      return Number((el as HTMLElement).dataset.at) + (node.nodeType === Node.TEXT_NODE ? offset : 0);
    };
    const s = offsetOf(range.startContainer, range.startOffset);
    const e = offsetOf(range.endContainer, range.endOffset);
    if (s === null || e === null || e <= s) return setPick(null);
    const text = win.text.slice(s - win.start, e - win.start);
    if (!text.trim()) return setPick(null);
    setPick({ start: s, end: e, text });
  };

  return (
    <div className="flex h-full min-h-0 flex-col rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 overflow-hidden">
      <div className="flex flex-wrap items-center gap-2 border-b border-zinc-200 dark:border-zinc-800 px-3 py-2">
        <FileText size={15} className="text-sky-600" />
        <select
          value={docIndex}
          onChange={(e) => {
            setSelected(null);
            setPick(null);
            setDocIndex(Number(e.target.value));
          }}
          className="text-sm bg-transparent font-medium text-zinc-900 dark:text-zinc-50 max-w-[16rem] truncate"
          aria-label="Document"
        >
          {documents.map((d) => {
            const n = clauses.filter((c) => c.documentIndex === d.index).length;
            return (
              <option key={d.index} value={d.index}>
                {d.filename} {n ? `· ${n} highlighted` : ""}
              </option>
            );
          })}
        </select>
        {doc ? (
          doc.verified ? (
            <span
              className="inline-flex items-center gap-1 text-[11px] text-emerald-700 dark:text-emerald-400"
              title={`Text sha256 ${doc.textSha256}`}
            >
              <ShieldCheck size={13} /> same text the run read
            </span>
          ) : (
            <span className="inline-flex items-center gap-1 text-[11px] text-red-700 dark:text-red-400">
              <ShieldAlert size={13} /> not verified
            </span>
          )
        ) : null}
        <span className="ml-auto text-[11px] text-zinc-500">
          {judgedHere} of {docClauses.length} judged here
        </span>
        {doc?.verified ? (
          <a
            href={api.documentFileUrl(runId, docIndex)}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-[11px] text-sky-700 dark:text-sky-400 hover:underline"
          >
            Open original <ExternalLink size={11} />
          </a>
        ) : null}
      </div>

      {labels.length ? (
        <div className="flex flex-wrap gap-x-3 gap-y-1 px-3 py-1.5 border-b border-zinc-100 dark:border-zinc-900 text-[11px] text-zinc-600 dark:text-zinc-400">
          {[...new Set(docClauses.map((c) => c.type ?? ""))].filter(Boolean).map((l) => (
            <span key={l} className="inline-flex items-center gap-1">
              <span className="h-2 w-2 rounded-sm" style={{ background: labelColour(l) }} />
              {niceLabel(l)}
            </span>
          ))}
          {allowAdd ? <span className="ml-auto text-zinc-500">Select text to add a clause the model missed</span> : null}
        </div>
      ) : null}

      <div ref={scroller} className="relative flex-1 min-h-0 overflow-auto px-6 py-4" onMouseUp={onMouseUp}>
        {error ? (
          <p className="text-sm text-red-700 dark:text-red-300">{error}</p>
        ) : !win ? (
          <p className="text-sm text-zinc-500">Loading the document…</p>
        ) : (
          <>
            {win.start > 0 ? (
              <button
                type="button"
                onClick={() => load(docIndex, win.start - STEP, win.end)}
                className="mb-3 text-xs text-sky-700 dark:text-sky-400 hover:underline"
              >
                ↑ Show more before (from character {win.start.toLocaleString()})
              </button>
            ) : null}
            <div className="font-serif text-[15px] leading-7 text-zinc-800 dark:text-zinc-200 whitespace-pre-wrap max-w-[70ch]">
              {segs.map((s) => {
                const text = win.text.slice(s.start - win.start, s.end - win.start);
                if (s.clause) {
                  const c = s.clause;
                  const j = judgements.get(c.index);
                  const colour = labelColour(c.type);
                  return (
                    <mark
                      key={`c${c.index}-${s.start}`}
                      data-at={s.start}
                      data-clause={c.index}
                      onClick={() => {
                        if (window.getSelection()?.isCollapsed !== false) setSelected(c.index);
                      }}
                      className={`cursor-pointer rounded-sm px-0.5 text-inherit ${selected === c.index ? "ring-2" : ""}`}
                      style={{
                        background: `${colour}${j ? "14" : "26"}`,
                        boxShadow: `inset 0 -2px 0 ${colour}`,
                        // @ts-expect-error CSS variable for the ring colour
                        "--tw-ring-color": colour,
                      }}
                      title={`${c.anchor} · ${niceLabel(c.type)}${j ? ` · ${j.verdict.replace("_", " ")}` : " · not judged yet"}`}
                    >
                      {text}
                    </mark>
                  );
                }
                if (s.added !== null) {
                  return (
                    <mark
                      key={`a${s.added}-${s.start}`}
                      data-at={s.start}
                      className="rounded-sm px-0.5 text-inherit bg-violet-100 dark:bg-violet-950/50 outline-1 outline-dashed outline-violet-500"
                      title={`Added by you as ${niceLabel(added[s.added].label)}`}
                    >
                      {text}
                    </mark>
                  );
                }
                return (
                  <span key={`t${s.start}`} data-at={s.start}>
                    {text}
                  </span>
                );
              })}
            </div>
            {win.end < win.total ? (
              <button
                type="button"
                onClick={() => load(docIndex, Math.max(win.start, win.end + STEP - MAX_WINDOW), win.end + STEP)}
                className="mt-3 text-xs text-sky-700 dark:text-sky-400 hover:underline"
              >
                ↓ Show more after (to character {win.end.toLocaleString()} of {win.total.toLocaleString()})
              </button>
            ) : null}
          </>
        )}
      </div>

      {pick ? (
        <div className="border-t border-violet-200 dark:border-violet-900/60 bg-violet-50 dark:bg-violet-950/30 px-3 py-2.5">
          <p className="text-xs text-violet-900 dark:text-violet-200">
            Add as a clause the model missed ({pick.text.length.toLocaleString()} characters):
            <span className="block italic text-violet-800/80 dark:text-violet-300/80 truncate">“{pick.text.slice(0, 160)}”</span>
          </p>
          <div className="mt-1.5 flex flex-wrap items-center gap-2">
            <input
              list="gate-labels"
              value={pickLabel}
              onChange={(e) => setPickLabel(e.target.value)}
              placeholder="Label"
              className="text-sm rounded-md border border-violet-300 dark:border-violet-800 bg-white dark:bg-zinc-950 px-2 py-1 w-44"
            />
            <datalist id="gate-labels">
              {labels.map((l) => (
                <option key={l} value={l} />
              ))}
            </datalist>
            <button
              type="button"
              disabled={!pickLabel.trim() || pick.text.length > 5000}
              onClick={() => {
                setAdded([...added, { filename: win!.filename, start: pick.start, end: pick.end, label: pickLabel.trim(), text: pick.text }]);
                setPick(null);
                window.getSelection()?.removeAllRanges();
              }}
              className="inline-flex items-center gap-1 text-sm px-2.5 py-1 rounded-md bg-violet-600 text-white disabled:opacity-50"
            >
              <Plus size={14} /> Add clause
            </button>
            <button type="button" onClick={() => setPick(null)} className="text-sm text-zinc-600 dark:text-zinc-400">
              Cancel
            </button>
            {pick.text.length > 5000 ? <span className="text-xs text-red-600">A clause can be at most 5,000 characters.</span> : null}
          </div>
        </div>
      ) : selectedClause ? (
        <ClauseJudge
          key={selectedClause.index}
          clause={selectedClause}
          judgement={judgements.get(selectedClause.index) ?? null}
          labels={labels}
          allowRelabel={allowRelabel}
          disabled={disabled}
          onJudge={(j) => {
            setJudgement(selectedClause.index, j);
            // Walk on to the next clause that still needs a verdict.
            if (j) {
              const next = docClauses.find((c) => c.index !== selectedClause.index && !judgements.has(c.index));
              if (next) {
                setSelected(next.index);
                scroller.current?.querySelector(`[data-clause="${next.index}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" });
              }
            }
          }}
          onClose={() => setSelected(null)}
        />
      ) : docClauses.length ? (
        <div className="border-t border-zinc-200 dark:border-zinc-800 px-3 py-2 text-xs text-zinc-500">
          Click a highlighted clause to judge it.
        </div>
      ) : null}

      {added.length ? (
        <div className="border-t border-zinc-200 dark:border-zinc-800 px-3 py-2">
          <p className="text-[11px] uppercase tracking-wide text-zinc-500">Clauses you added</p>
          <ul className="mt-1 space-y-1">
            {added.map((a, i) => (
              <li key={i} className="flex items-center gap-2 text-xs">
                <span className="px-1.5 rounded text-white" style={{ background: labelColour(a.label) }}>
                  {niceLabel(a.label)}
                </span>
                <span className="truncate text-zinc-700 dark:text-zinc-300 flex-1">
                  {a.filename}: “{a.text.slice(0, 80)}”
                </span>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => setAdded(added.filter((_, k) => k !== i))}
                  aria-label="Remove added clause"
                  className="text-zinc-500 hover:text-red-600"
                >
                  <X size={13} />
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function ClauseJudge({
  clause,
  judgement,
  labels,
  allowRelabel,
  disabled,
  onJudge,
  onClose,
}: {
  clause: ReviewClause;
  judgement: Judgement | null;
  labels: string[];
  allowRelabel: boolean;
  disabled?: boolean;
  onJudge: (j: Judgement | null) => void;
  onClose: () => void;
}) {
  const [relabel, setRelabel] = useState(judgement?.verdict === "relabel");
  const [newLabel, setNewLabel] = useState(judgement?.newLabel ?? "");
  const [note, setNote] = useState(judgement?.note ?? "");
  const colour = labelColour(clause.type);
  const btn = (on: boolean, tone: string) =>
    `inline-flex items-center gap-1 text-sm px-2.5 py-1 rounded-md border transition-colors disabled:opacity-50 ${
      on ? tone : "border-zinc-300 dark:border-zinc-700 text-zinc-700 dark:text-zinc-300 hover:border-zinc-500"
    }`;
  return (
    <div className="border-t border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900/60 px-3 py-2.5">
      <div className="flex items-center gap-2 text-xs">
        <span className="px-1.5 rounded text-white" style={{ background: colour }}>
          {niceLabel(clause.type)}
        </span>
        <span className="font-mono text-zinc-600 dark:text-zinc-400 truncate">{clause.anchor}</span>
        {clause.page ? <span className="text-zinc-500">p.{clause.page}</span> : null}
        <button type="button" onClick={onClose} className="ml-auto text-zinc-500" aria-label="Close">
          <X size={14} />
        </button>
      </div>
      <p className="mt-1 text-xs text-zinc-600 dark:text-zinc-400">Is this the right text, with the right label?</p>
      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          disabled={disabled}
          className={btn(judgement?.verdict === "correct", "bg-emerald-600 border-emerald-600 text-white")}
          onClick={() => onJudge({ verdict: "correct", note: note.trim() || undefined })}
        >
          <Check size={14} /> Correct
        </button>
        {allowRelabel ? (
          <button
            type="button"
            disabled={disabled}
            className={btn(relabel, "bg-amber-500 border-amber-500 text-white")}
            onClick={() => setRelabel(!relabel)}
          >
            <Pencil size={13} /> Wrong label
          </button>
        ) : null}
        <button
          type="button"
          disabled={disabled}
          className={btn(judgement?.verdict === "wrong_text", "bg-red-600 border-red-600 text-white")}
          onClick={() => onJudge({ verdict: "wrong_text", note: note.trim() || undefined })}
        >
          <X size={14} /> Not a clause / wrong text
        </button>
        {judgement ? (
          <button type="button" className="text-xs text-zinc-500 hover:underline ml-1" onClick={() => onJudge(null)}>
            Clear
          </button>
        ) : null}
      </div>
      {relabel ? (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <span className="text-xs text-zinc-600 dark:text-zinc-400">Should be</span>
          <input
            list="gate-relabels"
            value={newLabel}
            onChange={(e) => setNewLabel(e.target.value)}
            className="text-sm rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1 w-44"
            placeholder="New label"
          />
          <datalist id="gate-relabels">
            {labels.filter((l) => l !== clause.type).map((l) => (
              <option key={l} value={l} />
            ))}
          </datalist>
          <button
            type="button"
            disabled={disabled || !newLabel.trim() || newLabel.trim() === clause.type}
            onClick={() => onJudge({ verdict: "relabel", newLabel: newLabel.trim(), note: note.trim() || undefined })}
            className="text-sm px-2.5 py-1 rounded-md bg-amber-500 text-white disabled:opacity-50"
          >
            Save new label
          </button>
        </div>
      ) : null}
      <input
        value={note}
        onChange={(e) => setNote(e.target.value)}
        onBlur={() => {
          if (judgement && (judgement.note ?? "") !== note.trim()) onJudge({ ...judgement, note: note.trim() || undefined });
        }}
        placeholder="Note on this clause (optional)"
        className="mt-2 w-full text-sm rounded-md border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-2 py-1"
      />
    </div>
  );
}
