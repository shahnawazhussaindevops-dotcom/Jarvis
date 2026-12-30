import { hydrateKnowledge, knowledgeEngine, saveKnowledge } from "../brain/knowledge";
import { loadIngestState, saveIngestState } from "../rag/storageSync";
import { syncCheckpoint } from "./ccbIngestor";
import { syncJira } from "./jiraIngestor";
import type { IngestSummary } from "./summary";

/**
 * One sync pass: the Jira and Checkpoint ingestors, then the snapshot save. Used by the admin route and the worker.
 * Passes never overlap: a second call while one runs gets the same result.
 */

export interface RagSyncResult {
  jira: IngestSummary;
  checkpoint: IngestSummary;
  snapshot: { uploaded: boolean; target: string };
}

let running: Promise<RagSyncResult> | null = null;

export function runRagSync(): Promise<RagSyncResult> {
  running ??= (async () => {
    try {
      await hydrateKnowledge();
      const engine = await knowledgeEngine(true);
      const state = await loadIngestState();
      const jira = await syncJira(engine, state);
      const checkpoint = await syncCheckpoint(engine);
      await saveIngestState(state);
      const saved = await saveKnowledge(engine);
      return { jira, checkpoint, snapshot: { uploaded: saved.uploaded, target: saved.target } };
    } finally {
      running = null;
    }
  })();
  return running;
}
