import { config } from "../config";
import { chunkMarkdown, chunkRoster, chunkServiceCatalog } from "../rag/chunkers";
import { RagEngine, type ChunkInput } from "../rag/engine";
import { decodeSnapshot, encodeSnapshot } from "../rag/snapshot";
import { loadIndexBytes, persistIndex, type SaveResult } from "../rag/storageSync";
import type { Chunk, DocType } from "../rag/types";
import { readSourceFile } from "../mcp/adapters/gitlab.adapter";
import { errorMessage } from "../sanitizer";
import { SEED_DOCS } from "./seedKnowledge";

/**
 * Builds the retrieval index. The seed corpus is always present. Source-of-truth files are added only for
 * internal sessions, and only when their token is configured. Demo sessions never see internal data.
 *
 * Some chunks are not regenerated from any source: reviewed instincts, Jira lessons and change records. Those are
 * kept in the saved snapshot and re-applied on every rebuild, so a rebuild never drops them.
 */

const TTL_MS = 15 * 60 * 1000;
const TS = "2026-12-29T00:00:00Z";
export const PERSISTENT_TYPES: ReadonlySet<DocType> = new Set<DocType>(["instinct", "rca", "change_request", "change_team"]);

let seedEngine: RagEngine | null = null;
let internal: { engine: RagEngine; builtAt: number } | null = null;
const notes: string[] = [];
let persisted: Chunk[] = [];
let hydrated: Promise<void> | null = null;

function seedOnly(): RagEngine {
  const engine = new RagEngine();
  for (const doc of SEED_DOCS) {
    for (const chunk of chunkMarkdown(doc.markdown, doc.source, doc.docType, TS)) engine.upsert(chunk);
  }
  return engine;
}

/** Loads the saved index once per process, keeping only the chunks that no source regenerates. */
export function hydrateKnowledge(): Promise<void> {
  hydrated ??= (async () => {
    const bytes = await loadIndexBytes();
    if (!bytes) return;
    try {
      persisted = decodeSnapshot(bytes).filter((chunk) => PERSISTENT_TYPES.has(chunk.docType));
    } catch (err) {
      notes.push(`saved index could not be read: ${errorMessage(err)}`);
    }
  })();
  return hydrated;
}

function commitPersistent(engine: RagEngine): void {
  persisted = engine.activeChunks().filter((chunk) => PERSISTENT_TYPES.has(chunk.docType));
}

/** Writes the current internal index to the snapshot store. Used after promotions and ingest runs. */
export async function saveKnowledge(engine: RagEngine): Promise<SaveResult> {
  commitPersistent(engine);
  return persistIndex(encodeSnapshot(engine));
}

export async function knowledgeEngine(includeInternal: boolean): Promise<RagEngine> {
  if (!includeInternal) {
    seedEngine ??= seedOnly();
    return seedEngine;
  }
  if (internal && Date.now() - internal.builtAt < TTL_MS) return internal.engine;

  await hydrateKnowledge();
  const engine = seedOnly();
  for (const chunk of persisted) engine.upsert(chunk as ChunkInput);

  if (config.gitlab.token) {
    // Source files are read internally; user-facing labels stay generic.
    const sources = [
      { file: "services.yaml", label: "Service catalog", build: chunkServiceCatalog },
      { file: "roaster.yaml", label: "On-call roster", build: chunkRoster },
    ] as const;
    for (const { file, label, build } of sources) {
      try {
        const text = await readSourceFile(file);
        const chunks = build(text, label, new Date().toISOString());
        for (const chunk of chunks) engine.upsert(chunk);
      } catch (err) {
        notes.push(`${label}: ${errorMessage(err)}`);
      }
    }
  }
  internal = { engine, builtAt: Date.now() };
  commitPersistent(engine);
  persistIndex(encodeSnapshot(engine)).catch((err) => notes.push(`snapshot save failed: ${errorMessage(err)}`));
  return engine;
}

/** Forgets the cache, so the next question rebuilds the index. Used after a source-of-truth change. */
export function resetKnowledge(): void {
  internal = null;
}

export function knowledgeNotes(): string[] {
  return notes.slice(-10);
}

export interface TeamGuidance {
  team: string;
  /** Approvers seen on recent change records for this team, most used first. Suggestions only: Jarvis never approves. */
  approvers: string[];
  /** Rollback plans written on this team's recent change records. */
  rollbacks: string[];
}

/** What the request path can suggest for a team: valid approvers and rollback plans from the change history. */
export async function teamGuidance(team: string): Promise<TeamGuidance | null> {
  const engine = await knowledgeEngine(true);
  const key = team.trim().toLowerCase();
  if (!key) return null;
  const chunks = engine.activeChunks();
  const teamChunk = chunks.find((chunk) => chunk.docType === "change_team" && chunk.meta.team === key);
  if (!teamChunk) return null;
  const approvers = (teamChunk.meta.approvers ?? "").split(", ").filter(Boolean);
  const rollbacks = chunks
    .filter((chunk) => chunk.docType === "change_request" && chunk.meta.team === key && chunk.meta.rollback)
    .slice(0, 3)
    .map((chunk) => chunk.meta.rollback);
  return { team: teamChunk.title, approvers, rollbacks };
}
