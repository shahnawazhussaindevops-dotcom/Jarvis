/** Shared types for the knowledge engine. No provider or connector names belong here. */

export type DocType =
  | "service_catalog"
  | "oncall_shift"
  | "runbook"
  | "rca"
  | "instinct"
  | "onboarding"
  | "capability"
  | "change_request"
  | "change_team";

export type Channel = "bm25" | "vector" | "graph";

export interface Chunk {
  id: string;
  docType: DocType;
  /** Provenance label shown to the model, for example "services.yaml" or "Jira: SERVER-38908". */
  source: string;
  title: string;
  text: string;
  /** Structured fields for exact matching and graph edges. Keys are lowercase. */
  meta: Record<string, string>;
  /** Content hash, used to skip unchanged documents on sync. */
  hash: string;
  updatedAt: string;
  /** 0 to 1. Instinct crystals start at 0.6 and rise with confirmations. */
  confidence: number;
  supersededBy?: string;
}

export interface RetrievalHit {
  chunk: Chunk;
  score: number;
  channels: Channel[];
}

export interface RetrieveOptions {
  /** Maximum number of chunks in the packed context. Default 5. */
  k?: number;
  /** Token budget for the packed context. Default 750, hard cap 800. */
  budgetTokens?: number;
  /** Reference time in epoch milliseconds, used for freshness. */
  now?: number;
}

export interface RetrieveResult {
  hits: RetrievalHit[];
  context: string;
  tokens: number;
  latencyMs: number;
}
