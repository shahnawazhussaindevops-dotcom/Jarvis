import { gunzipSync, gzipSync } from "node:zlib";
import { RagEngine, type ChunkInput } from "./engine";
import type { Chunk } from "./types";

/**
 * Compressed snapshot of the knowledge index. The same bytes work for a local file (EKS volume or /tmp on Lambda)
 * and for an object-store copy. Only scrubbed chunks are ever stored, so the snapshot is safe to keep.
 */

const SNAPSHOT_VERSION = 1;

/** Active chunks only. Superseded rules stay out of the snapshot, so a restore can never bring them back. */
export function encodeSnapshot(engine: RagEngine): Buffer {
  const payload = { version: SNAPSHOT_VERSION, chunks: engine.activeChunks() };
  return gzipSync(Buffer.from(JSON.stringify(payload), "utf8"));
}

export function decodeSnapshot(bytes: Buffer): Chunk[] {
  const parsed = JSON.parse(gunzipSync(bytes).toString("utf8")) as { version: number; chunks: Chunk[] };
  if (parsed.version !== SNAPSHOT_VERSION) {
    throw new Error(`Unsupported knowledge snapshot version ${parsed.version}.`);
  }
  return parsed.chunks;
}

/** Rebuilds an engine from a snapshot. Chunks are re-indexed, and their hashes are recomputed on load. */
export function restoreEngine(bytes: Buffer, embedder?: ConstructorParameters<typeof RagEngine>[0]): RagEngine {
  const engine = new RagEngine(embedder);
  for (const chunk of decodeSnapshot(bytes)) {
    engine.upsert(chunk as ChunkInput);
  }
  return engine;
}
