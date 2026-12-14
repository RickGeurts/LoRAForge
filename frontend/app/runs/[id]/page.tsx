import Link from "next/link";
import { notFound } from "next/navigation";

import { PageHeader } from "@/components/page-header";
import { ReviewPanel, type TaggableStep } from "@/components/review-panel";
import { VoidRunButton } from "@/components/void-run-button";
import { getProjectScope, projectName } from "@/lib/active-project";
import {
  api,
  type AuditPackage,
  type FailureOntology,
  type ReviewRecord,
  type TraceArtifact,
  type TraceEntry,
  type RunStatus,
} from "@/lib/api";

const PREVIEW_CHAR_LIMIT = 4000;

function ArtifactPreview({
  runId,
  nodeId,
  artifact,
}: {
  runId: string;
  nodeId: string;
  artifact: TraceArtifact;
}) {
  const truncated = artifact.content.length > PREVIEW_CHAR_LIMIT;
  const preview = truncated
    ? artifact.content.slice(0, PREVIEW_CHAR_LIMIT)
    : artifact.content;
  const sizeKb = (artifact.byteSize / 1024).toFixed(1);
  return (
    <div className="mt-2 rounded-md border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900 overflow-hidden">
      <div className="px-3 py-1.5 flex items-center justify-between gap-3 border-b border-zinc-200 dark:border-zinc-800 text-[11px]">
        <span className="font-mono text-zinc-700 dark:text-zinc-300 truncate">
          {artifact.filename}
          <span className="text-zinc-500"> · {artifact.format} · {sizeKb} KB</span>
          {artifact.savedPath ? (
            <span className="text-zinc-500"> · saved to {artifact.savedPath}</span>
          ) : null}
        </span>
        <a
          href={api.artifactUrl(runId, nodeId)}
          download={artifact.filename}
          className="shrink-0 text-zinc-700 dark:text-zinc-300 hover:text-zinc-900 dark:hover:text-zinc-50 underline"
        >
          Download
        </a>
      </div>
      <pre className="px-3 py-2 text-[11px] font-mono text-zinc-800 dark:text-zinc-200 overflow-x-auto max-h-72 whitespace-pre-wrap">
        {preview}
        {truncated ? `\n\n… (${artifact.content.length - PREVIEW_CHAR_LIMIT} more chars — download for full content)` : ""}
      </pre>
    </div>
  );
}

function IntegrityPanel({ audit }: { audit: AuditPackage }) {
  const { integrity, reliability, workflow } = audit;
  const verified = integrity.verified;
  const tone =
    verified === false
      ? "border-red-300 dark:border-red-900/60 bg-red-50 dark:bg-red-950/20"
      : verified === null
        ? "border-zinc-300 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900/40"
        : "border-emerald-300 dark:border-emerald-900/60 bg-emerald-50 dark:bg-emerald-950/20";
  const label =
    verified === false
      ? "Record altered"
      : verified === null
        ? "Not verifiable"
        : "Record verified";

  return (
    <div className={`rounded-lg border p-5 ${tone}`}>
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
          {label}
        </h2>
        <span className="text-[11px] uppercase tracking-wide text-zinc-500">
          {integrity.algorithm}
        </span>
      </div>
      <p className="mt-2 text-sm text-zinc-700 dark:text-zinc-300">
        {integrity.note}
      </p>

      {/* Reliability is a separate question from integrity: a record can be
          provably unaltered and still be worthless because no model ran. */}
      {reliability.assessmentGrade ? (
        <p className="mt-3 text-sm text-zinc-700 dark:text-zinc-300">
          Every step was executed by the component it names
          {" · "}
          <span className="tabular-nums">
            {reliability.modelBackedSteps} model-backed step
            {reliability.modelBackedSteps === 1 ? "" : "s"}
          </span>
          .
        </p>
      ) : (
        <div className="mt-3 rounded-md border border-amber-300 dark:border-amber-900/60 bg-amber-50 dark:bg-amber-950/30 px-3 py-2">
          <p className="text-sm font-medium text-amber-900 dark:text-amber-200">
            Not a completed assessment — do not rely on this as a regulatory
            conclusion.
          </p>
          <ul className="mt-1 list-disc pl-5 text-sm text-amber-800 dark:text-amber-300">
            {reliability.caveats.map((caveat) => (
              <li key={caveat}>{caveat}</li>
            ))}
          </ul>
        </div>
      )}

      <p className="mt-3 text-sm text-zinc-600 dark:text-zinc-400">
        {workflow.drift.note}
      </p>
      {reliability.fourEyes && reliability.fourEyes.shown !== null ? (
        <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
          Four eyes: {reliability.fourEyes.note}
        </p>
      ) : null}

      {integrity.ledger ? (
        <div className="mt-3 rounded-md border border-zinc-200 dark:border-zinc-800 bg-white/60 dark:bg-zinc-950/40 px-3 py-2">
          <p
            className={`text-sm ${
              integrity.ledger.matchesLedger === false || !integrity.ledger.chain.verified
                ? "font-medium text-red-800 dark:text-red-300"
                : "text-zinc-700 dark:text-zinc-300"
            }`}
          >
            Ledger: {integrity.ledger.note}
            {integrity.ledger.chain.verified ? "" : ` ${integrity.ledger.chain.note}`}
          </p>
          <ul className="mt-1 text-[11px] font-mono text-zinc-500 space-y-0.5">
            {integrity.ledger.entries.map((e) => (
              <li key={e.seq}>
                #{e.seq} {e.event} · {e.actor} · {e.subjectHash.slice(0, 12)}
                {e.note ? ` · ${e.note}` : ""}
              </li>
            ))}
          </ul>
          <p className="mt-1 text-[11px] text-zinc-500 break-all">
            Chain head at load: #{integrity.ledger.head.seq}{" "}
            <span className="font-mono">{integrity.ledger.head.entryHash}</span>
          </p>
        </div>
      ) : null}
      <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-1 text-[11px] font-mono text-zinc-500">
        <div className="col-span-2 sm:col-span-1">
          <dt className="uppercase tracking-wide">Record hash</dt>
          <dd className="truncate" title={integrity.computedHash}>
            {integrity.computedHash.slice(0, 24)}…
          </dd>
        </div>
        {workflow.snapshot ? (
          <div className="col-span-2 sm:col-span-1">
            <dt className="uppercase tracking-wide">Graph hash</dt>
            <dd className="truncate" title={workflow.snapshot.graphHash}>
              {workflow.snapshot.graphHash.slice(0, 24)}…
            </dd>
          </div>
        ) : null}
      </dl>
    </div>
  );
}

function StepEvidence({ entry }: { entry: TraceEntry }) {
  const hasPrompt = Boolean(entry.prompt);
  const hasEvidence = Boolean(
    entry.evidence && Object.keys(entry.evidence).length > 0,
  );
  if (!hasPrompt && !hasEvidence) return null;

  return (
    <div className="mt-2 space-y-1">
      {hasPrompt ? (
        <details className="group rounded-md border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900">
          <summary className="cursor-pointer px-3 py-1.5 text-[11px] text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-50">
            Prompt as sent
            {entry.promptChars ? ` · ${entry.promptChars.toLocaleString()} chars` : ""}
            {entry.promptHash ? ` · sha256 ${entry.promptHash.slice(0, 12)}` : ""}
          </summary>
          {entry.systemPrompt ? (
            <pre className="px-3 pt-2 text-[11px] font-mono text-zinc-500 whitespace-pre-wrap">
              [system] {entry.systemPrompt}
            </pre>
          ) : null}
          <pre className="px-3 py-2 text-[11px] font-mono text-zinc-800 dark:text-zinc-200 overflow-x-auto max-h-72 whitespace-pre-wrap">
            {entry.prompt}
          </pre>
        </details>
      ) : null}
      {hasEvidence ? (
        <details className="group rounded-md border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900">
          <summary className="cursor-pointer px-3 py-1.5 text-[11px] text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-50">
            Evidence
            {entry.taskId ? ` · task ${entry.taskId}` : ""}
          </summary>
          <pre className="px-3 py-2 text-[11px] font-mono text-zinc-800 dark:text-zinc-200 overflow-x-auto max-h-72 whitespace-pre-wrap">
            {JSON.stringify(entry.evidence, null, 2)}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

const STATUS_TONE: Record<RunStatus, string> = {
  completed: "bg-green-100 text-green-800 dark:bg-green-950/40 dark:text-green-300",
  needs_review:
    "bg-amber-100 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300",
  awaiting_review:
    "bg-amber-100 text-amber-900 dark:bg-amber-950/50 dark:text-amber-200",
  rejected: "bg-red-100 text-red-800 dark:bg-red-950/40 dark:text-red-300",
  failed: "bg-red-100 text-red-800 dark:bg-red-950/40 dark:text-red-300",
  running: "bg-sky-100 text-sky-800 dark:bg-sky-950/40 dark:text-sky-300",
  queued: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300",
};

function ReviewSummary({ review }: { review: ReviewRecord }) {
  const approved = review.decision === "approved";
  return (
    <div
      className={`rounded-lg border p-5 ${
        approved
          ? "border-emerald-300 dark:border-emerald-900/60 bg-emerald-50 dark:bg-emerald-950/20"
          : "border-red-300 dark:border-red-900/60 bg-red-50 dark:bg-red-950/20"
      }`}
    >
      <div className="flex items-baseline justify-between gap-3">
        <h2
          className={`font-medium ${
            approved
              ? "text-emerald-900 dark:text-emerald-200"
              : "text-red-900 dark:text-red-200"
          }`}
        >
          {approved ? "Approved by reviewer" : "Rejected by reviewer"}
        </h2>
        <span className="text-xs text-zinc-600 dark:text-zinc-400">
          at {review.nodeLabel}
        </span>
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-2 text-sm">
        <div>
          <dt className="text-xs uppercase tracking-wide text-zinc-500">
            Reviewer
          </dt>
          <dd className="text-zinc-900 dark:text-zinc-50">{review.reviewer}</dd>
        </div>
        <div>
          <dt className="text-xs uppercase tracking-wide text-zinc-500">
            Reviewed at
          </dt>
          <dd className="text-zinc-900 dark:text-zinc-50">
            {formatDateTime(review.reviewedAt)}
          </dd>
        </div>
        <div className="col-span-2">
          <dt className="text-xs uppercase tracking-wide text-zinc-500">Note</dt>
          <dd className="text-zinc-700 dark:text-zinc-300">
            {review.note || "—"}
          </dd>
        </div>
        {review.failureTags && review.failureTags.length > 0 ? (
          <div className="col-span-2">
            <dt className="text-xs uppercase tracking-wide text-zinc-500">
              What went wrong
            </dt>
            <dd className="mt-1 flex flex-wrap gap-1.5">
              {review.failureTags.map((t) => (
                <span
                  key={`${t.nodeId}/${t.modeId}`}
                  className="text-xs px-2 py-0.5 rounded-full bg-white/70 dark:bg-zinc-900/70 border border-zinc-300 dark:border-zinc-700 text-zinc-800 dark:text-zinc-200"
                  title={`Ontology ${t.ontologyId} v${t.ontologyVersion}`}
                >
                  {t.nodeLabel}: {t.modePath.join(" → ") || t.modeLabel}
                </span>
              ))}
            </dd>
          </div>
        ) : null}
      </dl>
    </div>
  );
}

const TRACE_TONE = {
  ok: "text-zinc-700 dark:text-zinc-300",
  warn: "text-amber-700 dark:text-amber-300",
  error: "text-red-700 dark:text-red-300",
} as const;

const TRACE_DOT = {
  ok: "bg-emerald-500",
  warn: "bg-amber-500",
  error: "bg-red-500",
} as const;

function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function durationMs(entry: TraceEntry): number {
  return new Date(entry.finishedAt).getTime() - new Date(entry.startedAt).getTime();
}

export default async function RunDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  let run: Awaited<ReturnType<typeof api.run>>;
  try {
    run = await api.run(id);
  } catch (e) {
    if (e instanceof Error && /404/.test(e.message)) notFound();
    throw e;
  }

  // The integrity verdict comes from recomputing the stored hash, which
  // the backend does on export. A failure to load it must not take the
  // run page down — but it must not read as "verified" either, so the
  // panel is simply absent and the export links still work.
  let auditPackage: AuditPackage | null = null;
  try {
    auditPackage = await api.auditRecord(id);
  } catch {
    auditPackage = null;
  }

  const tone = STATUS_TONE[run.status] ?? STATUS_TONE.queued;

  // Only used to tell the reviewer how much their approval unblocks. A
  // deleted workflow shouldn't break the page, so fall back to zero.
  let pendingNodeCount = 0;
  if (run.status === "awaiting_review") {
    try {
      const workflow = await api.workflow(run.workflowId);
      pendingNodeCount = Math.max(0, workflow.nodes.length - run.trace.length);
    } catch {
      pendingNodeCount = 0;
    }
  }
  // Steps the reviewer can tag: those that ran, bound to a failure
  // ontology in the graph as it executed.
  let taggableSteps: TaggableStep[] = [];
  if (run.status === "awaiting_review") {
    const graphNodes =
      run.workflowSnapshot?.nodes ??
      (await api.workflow(run.workflowId).then((w) => w.nodes).catch(() => []));
    const executed = new Map(run.trace.map((e) => [e.nodeId, e]));
    const bound = graphNodes.filter(
      (n) => n.failureOntologyId && executed.has(n.id),
    );
    const ids = [...new Set(bound.map((n) => n.failureOntologyId as string))];
    const ontologies = new Map<string, FailureOntology>();
    await Promise.all(
      ids.map((oid) =>
        api
          .failureOntology(oid)
          .then((o) => ontologies.set(oid, o))
          .catch(() => undefined),
      ),
    );
    taggableSteps = bound.flatMap((n) => {
      const ontology = ontologies.get(n.failureOntologyId as string);
      const entry = executed.get(n.id);
      if (!ontology || !entry) return [];
      return [
        {
          nodeId: n.id,
          label: entry.label,
          status: entry.status,
          ontology,
          scope: n.failureModeScope ?? [],
        },
      ];
    });
  }
  const { projects } = await getProjectScope();
  const awaitingLabel =
    run.trace.find((e) => e.nodeId === run.awaitingNodeId)?.label ??
    "Human Review";

  return (
    <div className="flex flex-col">
      <PageHeader
        title={`Run ${run.id}`}
        description={`Workflow ${run.workflowId} · v${run.workflowVersion}${
          run.projectId ? ` · ${projectName(projects, run.projectId)}` : ""
        }${run.initiator ? ` · started by ${run.initiator}` : ""}${
          run.purpose === "test" ? " · test run, not a decision" : ""
        }`}
      />
      <div className="px-8 pt-3 pb-2 flex items-center justify-between">
        <Link
          href="/runs"
          className="text-sm text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
        >
          ← All runs
        </Link>
        <div className="flex items-center gap-3">
          <span className={`text-xs px-2 py-0.5 rounded-full ${tone}`}>
            {run.status}
          </span>
          <a
            href={api.auditUrl(run.id, "md")}
            className="text-xs text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
          >
            Audit record (.md)
          </a>
          <a
            href={api.auditUrl(run.id, "json")}
            className="text-xs text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
          >
            .json
          </a>
          <Link
            href={`/workflows/${run.workflowId}`}
            className="text-xs text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-50"
          >
            Open workflow →
          </Link>
          {run.voidedAt ? null : <VoidRunButton id={run.id} />}
        </div>
      </div>
      <section className="px-8 py-4 max-w-4xl space-y-5">
        {run.voidedAt ? (
          <div className="rounded-lg border border-red-300 dark:border-red-900/60 bg-red-50 dark:bg-red-950/20 p-4 text-sm text-red-900 dark:text-red-200">
            <span className="font-medium">Voided</span> {formatDateTime(run.voidedAt)} by{" "}
            {run.voidedBy}: {run.voidReason}. The run is kept on record and
            in the ledger, but does not count.
          </div>
        ) : null}
        {run.status === "awaiting_review" && !run.voidedAt ? (
          <ReviewPanel
            initiator={run.initiator}
            runId={run.id}
            nodeLabel={awaitingLabel}
            pendingNodeCount={pendingNodeCount}
            taggableSteps={taggableSteps}
          />
        ) : null}
        {run.review ? <ReviewSummary review={run.review} /> : null}
        {auditPackage ? <IntegrityPanel audit={auditPackage} /> : null}

        <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-5">
          <h2 className="font-medium text-zinc-900 dark:text-zinc-50">Decision</h2>
          {run.output ? (
            <>
              <p className="mt-2 text-lg text-zinc-900 dark:text-zinc-50">
                {run.output.decision}{" "}
                <span className="text-zinc-500 text-base">
                  {run.output.confidence === null
                    ? "(confidence not measured)"
                    : `(${Math.round(run.output.confidence * 100)}% confidence)`}
                </span>
              </p>
              <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
                {run.output.explanation}
              </p>
              <dl className="mt-4 grid grid-cols-2 gap-x-6 gap-y-2 text-sm">
                <div>
                  <dt className="text-xs uppercase tracking-wide text-zinc-500">
                    Adapter version
                  </dt>
                  <dd className="font-mono text-zinc-900 dark:text-zinc-50">
                    {run.output.adapterVersion}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs uppercase tracking-wide text-zinc-500">
                    Workflow version
                  </dt>
                  <dd className="font-mono text-zinc-900 dark:text-zinc-50">
                    {run.output.workflowVersion}
                  </dd>
                </div>
                <div className="col-span-2">
                  <dt className="text-xs uppercase tracking-wide text-zinc-500">
                    Sources
                  </dt>
                  <dd className="text-zinc-700 dark:text-zinc-300">
                    {run.output.sources.length > 0
                      ? run.output.sources.join(", ")
                      : "None — no step produced a citable source anchor."}
                  </dd>
                </div>
                <div className="col-span-2">
                  <dt className="text-xs uppercase tracking-wide text-zinc-500">
                    Decision timestamp
                  </dt>
                  <dd className="text-zinc-700 dark:text-zinc-300">
                    {formatDateTime(run.output.timestamp)}
                  </dd>
                </div>
              </dl>
            </>
          ) : run.status === "awaiting_review" ? (
            <p className="mt-2 text-sm text-zinc-500">
              No decision yet — the run is parked at {awaitingLabel} and has not
              produced an output. Approving it above resumes execution.
            </p>
          ) : (
            <p className="mt-2 text-sm text-zinc-500">No output recorded.</p>
          )}
        </div>

        <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 overflow-hidden">
          <header className="px-5 py-3 border-b border-zinc-200 dark:border-zinc-800 flex items-baseline justify-between">
            <h2 className="font-medium text-zinc-900 dark:text-zinc-50">
              Audit trail
            </h2>
            <span className="text-xs text-zinc-500">
              {run.trace.length} step{run.trace.length === 1 ? "" : "s"}
            </span>
          </header>
          {run.trace.length === 0 ? (
            <p className="px-5 py-8 text-sm text-zinc-500 text-center">
              No trace recorded for this run.
            </p>
          ) : (
            <ol className="divide-y divide-zinc-200 dark:divide-zinc-800">
              {run.trace.map((entry, i) => (
                <li
                  key={`${entry.nodeId}-${i}`}
                  className="px-5 py-3 flex items-start gap-3"
                >
                  <span className="mt-2 shrink-0 text-xs font-mono text-zinc-500 w-6 text-right">
                    {i + 1}.
                  </span>
                  <span
                    className={`mt-2 inline-block w-2 h-2 rounded-full shrink-0 ${
                      TRACE_DOT[entry.status]
                    }`}
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-baseline justify-between gap-3">
                      <p className="text-sm text-zinc-900 dark:text-zinc-50">
                        {entry.label}{" "}
                        <span className="text-zinc-500 font-mono text-xs">
                          {entry.nodeType}
                        </span>
                        {entry.synthetic ? (
                          <span
                            className="ml-2 align-middle text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-amber-200 text-amber-900 dark:bg-amber-900/50 dark:text-amber-200"
                            title="This step's output is placeholder text, not output from the component the node names."
                          >
                            placeholder
                          </span>
                        ) : null}
                      </p>
                      <span className="text-xs text-zinc-500 shrink-0 tabular-nums">
                        {entry.latencyMs ?? durationMs(entry)} ms
                      </span>
                    </div>
                    <p className={`mt-0.5 text-sm ${TRACE_TONE[entry.status]}`}>
                      {entry.summary}
                    </p>
                    <p className="mt-0.5 text-[11px] font-mono text-zinc-500">
                      {formatDateTime(entry.startedAt)}
                      {entry.adapterId ? (
                        <>
                          {" · "}
                          <span className="text-zinc-700 dark:text-zinc-300">
                            ⚡ {entry.adapterId} v{entry.adapterVersion}
                          </span>
                        </>
                      ) : null}
                      {entry.model ? (
                        <>
                          {" · "}
                          <span className="text-zinc-600 dark:text-zinc-400">
                            {entry.model}
                          </span>
                          {entry.totalTokens !== null
                            ? ` · ${entry.totalTokens} tokens`
                            : null}
                        </>
                      ) : null}
                    </p>
                    <StepEvidence entry={entry} />
                    {entry.artifact ? (
                      <ArtifactPreview
                        runId={run.id}
                        nodeId={entry.nodeId}
                        artifact={entry.artifact}
                      />
                    ) : null}
                  </div>
                </li>
              ))}
            </ol>
          )}
        </div>

        {Object.keys(run.inputs).length > 0 ? (
          <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 p-5">
            <h2 className="font-medium text-zinc-900 dark:text-zinc-50">Inputs</h2>
            <pre className="mt-2 text-xs font-mono bg-zinc-50 dark:bg-zinc-900 p-3 rounded overflow-x-auto">
              {JSON.stringify(run.inputs, null, 2)}
            </pre>
          </div>
        ) : null}
      </section>
    </div>
  );
}
