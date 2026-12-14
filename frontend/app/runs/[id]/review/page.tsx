import Link from "next/link";
import { notFound, redirect } from "next/navigation";

import { ReviewScreen } from "@/components/review-gate/review-screen";
import { api, type ReviewContext } from "@/lib/api";
import { pendingNodeCountFor, taggableStepsFor } from "@/lib/taggable-steps";

export default async function RunReviewPage({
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
  // Reviewed, voided or never paused: the run page says what happened.
  if (run.status !== "awaiting_review" || run.voidedAt) redirect(`/runs/${id}`);

  let context: ReviewContext;
  try {
    context = await api.reviewContext(id);
  } catch (e) {
    return (
      <div className="p-8 text-sm text-red-700">
        Could not load this review: {e instanceof Error ? e.message : String(e)}.{" "}
        <Link href={`/runs/${id}`} className="underline">
          Back to the run
        </Link>
      </div>
    );
  }
  // No review gate on this node: the plain sign-off on the run page.
  if (!context.form) redirect(`/runs/${id}`);

  const [taggableSteps, pendingNodeCount] = await Promise.all([
    taggableStepsFor(run),
    pendingNodeCountFor(run),
  ]);
  return (
    <ReviewScreen
      context={context}
      taggableSteps={taggableSteps}
      pendingNodeCount={pendingNodeCount}
    />
  );
}
