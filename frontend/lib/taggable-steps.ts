import { allModes, api, type FailureOntology, type Run } from "@/lib/api";
import type { TaggableStep } from "@/components/review-panel";

/**
 * Steps a reviewer can tag: those that ran, bound to a failure ontology
 * in the graph as it executed.
 */
export async function taggableStepsFor(run: Run): Promise<TaggableStep[]> {
  const graphNodes =
    run.workflowSnapshot?.nodes ??
    (await api.workflow(run.workflowId).then((w) => w.nodes).catch(() => []));
  const executed = new Map(run.trace.map((e) => [e.nodeId, e]));
  const bound = graphNodes.filter((n) => n.failureOntologyId && executed.has(n.id));
  const ids = [...new Set(bound.map((n) => n.failureOntologyId as string))];
  const ontologies = new Map<string, FailureOntology>();
  await Promise.all(
    ids.map((oid) =>
      api
        .failureOntology(oid)
        // Both layers as one tree: a step on a project layer can be
        // tagged with generic modes and the project's own.
        .then((o) => ontologies.set(oid, { ...o, modes: allModes(o), inheritedModes: [] }))
        .catch(() => undefined),
    ),
  );
  return bound.flatMap((n) => {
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

/** How many steps an approval unblocks. Zero when the workflow is gone. */
export async function pendingNodeCountFor(run: Run): Promise<number> {
  try {
    const workflow = await api.workflow(run.workflowId);
    return Math.max(0, workflow.nodes.length - run.trace.length);
  } catch {
    return 0;
  }
}
