import { HttpError } from "../http";
import { recordInstinct } from "../rag/instincts";
import { scrub } from "../rag/sanitizer";
import { errorMessage } from "../sanitizer";
import { serviceSlug, text } from "../validation";
import { record } from "./audit";
import { findGap } from "./feedback";
import { knowledgeEngine, saveKnowledge } from "./knowledge";

/**
 * Reviewed instinct promotion. Automatic promotion is off. A platform admin reads a queue item, writes the verified
 * lesson, and promotes it. The lesson becomes an instinct crystal in the index. An older lesson for the same service
 * that says nearly the same thing is superseded, so Jarvis never gives two conflicting answers.
 */

export interface LessonInput {
  topic: string;
  service: string;
  symptoms: string;
  rootCause: string;
  verifiedFix: string;
  keywords: string[];
  confidence: number;
}

const DEFAULT_CONFIDENCE = 0.8;

export function parseLesson(body: Record<string, unknown>): LessonInput {
  const keywords = Array.isArray(body.keywords)
    ? body.keywords
        .filter((item): item is string => typeof item === "string")
        .map((item) => scrub(item).trim().toLowerCase().slice(0, 40))
        .filter(Boolean)
        .slice(0, 12)
    : [];
  const raw = typeof body.confidence === "number" ? body.confidence : DEFAULT_CONFIDENCE;
  return {
    topic: scrub(text(body.topic, "Topic", 120, 3)),
    service: serviceSlug(body.service),
    symptoms: scrub(text(body.symptoms, "Symptoms", 600, 10)),
    rootCause: scrub(text(body.rootCause, "Root cause", 600, 10)),
    verifiedFix: scrub(text(body.verifiedFix, "Verified fix", 1000, 10)),
    keywords,
    confidence: Math.min(0.98, Math.max(0.6, Number.isFinite(raw) ? raw : DEFAULT_CONFIDENCE)),
  };
}

function slug(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "lesson";
}

export interface PromotionResult {
  instinctId: string;
  superseded: string[];
  saved: boolean;
  target: string;
}

export async function promoteLesson(gapId: string, lesson: LessonInput, reviewer: string): Promise<PromotionResult> {
  const gap = findGap(gapId);
  if (!gap) throw new HttpError(404, "That review item does not exist.", "not_found");
  if (gap.status === "promoted") throw new HttpError(409, "That item was already promoted.", "conflict");

  const engine = await knowledgeEngine(true);
  const key = `${lesson.service}-${slug(lesson.topic)}-${Date.now().toString(36)}`;
  const result = recordInstinct(engine, {
    id: key,
    service: lesson.service,
    topic: lesson.topic,
    symptoms: lesson.symptoms,
    rootCause: lesson.rootCause,
    verifiedFix: lesson.verifiedFix,
    keywords: lesson.keywords,
    confidence: lesson.confidence,
  });

  let saved = true;
  let target = "";
  try {
    const persisted = await saveKnowledge(engine);
    target = persisted.target;
  } catch (err) {
    // The lesson is live in this process. The caller is told it is not yet saved, so nobody assumes it is durable.
    saved = false;
    target = errorMessage(err);
  }

  record({
    kind: "promotion",
    actor: reviewer,
    status: "promoted",
    detail: JSON.stringify({ gapId, instinctId: result.id, superseded: result.superseded, saved }),
  });
  return { instinctId: result.id, superseded: result.superseded, saved, target: scrub(target) };
}
