import { DocumentLibrary } from "@/components/document-library";
import { PageHeader } from "@/components/page-header";
import { api, type DocumentPage } from "@/lib/api";

export default async function DocumentsPage() {
  let initial: DocumentPage | null = null;
  let error: string | null = null;
  try {
    initial = await api.documents({ status: "pending", limit: 100 });
  } catch (e) {
    error = e instanceof Error ? e.message : "Unknown error";
  }

  return (
    <div className="flex flex-col">
      <PageHeader
        title="Documents"
        description="Every document the spider has found, across all banks. Filter, then approve or reject in bulk — each verdict is training data for the relevance classifier."
      />
      <section className="px-8 py-4 max-w-6xl">
        {error || !initial ? (
          <div className="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-900 p-4 text-sm text-amber-900 dark:text-amber-200">
            Backend unreachable — start the FastAPI server on :8001. ({error})
          </div>
        ) : (
          <DocumentLibrary initial={initial} />
        )}
      </section>
    </div>
  );
}
