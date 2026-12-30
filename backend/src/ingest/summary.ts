/** The result of one ingest pass over one source. Counts only, never record contents. */
export interface IngestSummary {
  source: "jira" | "checkpoint";
  status: "ok" | "skipped" | "failed";
  reason?: string;
  added: number;
  updated: number;
  unchanged: number;
}
