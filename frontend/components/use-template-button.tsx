"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

import { api } from "@/lib/api";

export function UseTemplateButton({
  templateId,
  projectId,
}: {
  templateId: string;
  projectId: string | null;
}) {
  const router = useRouter();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const onClick = async () => {
    setSubmitting(true);
    setError(null);
    try {
      const workflow = await api.cloneTemplate(templateId, projectId);
      router.push(`/workflows/${workflow.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Clone failed.");
      setSubmitting(false);
    }
  };

  return (
    <div className="flex items-center gap-3">
      <button
        type="button"
        onClick={onClick}
        disabled={submitting}
        className="text-sm px-3 py-1.5 rounded-md bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950 hover:opacity-90 disabled:opacity-50"
      >
        {submitting ? "Creating…" : "Use template →"}
      </button>
      {error ? (
        <span className="text-sm text-red-700 dark:text-red-300">{error}</span>
      ) : null}
    </div>
  );
}
