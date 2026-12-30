import type { RagEngine } from "./engine";
import type { Chunk } from "./types";

/**
 * Instinct crystals: verified operational lessons. A newer verified rule for the same service replaces an older
 * rule that says nearly the same thing, so Jarvis never gives two conflicting answers.
 */

export const SUPERSEDE_SIMILARITY = 0.86;
const START_CONFIDENCE = 0.6;
const CONFIRMED_CONFIDENCE = 0.98;
const CONFIRM_STEP = 0.1;

export interface InstinctInput {
  id: string;
  service: string;
  topic: string;
  symptoms: string;
  rootCause: string;
  verifiedFix: string;
  keywords: string[];
  /** Defaults to the starting confidence. */
  confidence?: number;
  updatedAt?: string;
}

export function recordInstinct(engine: RagEngine, input: InstinctInput): { id: string; superseded: string[] } {
  const id = `instinct:${input.id}`;
  const service = input.service.toLowerCase();
  const text = [input.symptoms, input.rootCause, input.verifiedFix, input.keywords.join(" ")].join(". ");
  const earlier = engine
    .activeChunks()
    .filter((chunk: Chunk) => chunk.docType === "instinct" && chunk.meta.service === service && chunk.id !== id);

  engine.upsert({
    id,
    docType: "instinct",
    source: "Verified instinct",
    title: input.topic,
    text,
    meta: { service },
    updatedAt: input.updatedAt ?? new Date().toISOString(),
    confidence: input.confidence ?? START_CONFIDENCE,
  });

  const superseded: string[] = [];
  for (const old of earlier) {
    if (engine.similarity(old.id, id) > SUPERSEDE_SIMILARITY) {
      engine.supersede(old.id, id);
      superseded.push(old.id);
    }
  }
  return { id, superseded };
}

/** A confirmed instinct gains confidence, up to the ceiling. */
export function confirmInstinct(engine: RagEngine, id: string): boolean {
  const chunk = engine.get(id);
  if (!chunk || chunk.docType !== "instinct") return false;
  const confidence = Math.min(CONFIRMED_CONFIDENCE, chunk.confidence + CONFIRM_STEP);
  engine.upsert({ ...chunk, confidence });
  return true;
}
