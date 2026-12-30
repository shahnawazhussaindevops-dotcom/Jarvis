import crypto from "crypto";
import { scrub } from "../rag/sanitizer";
import { record, recentEntries, type AuditEntry } from "./audit";

/**
 * Feedback and capability gaps. An engineer marks an answer helpful or not. A not-helpful mark, and every request
 * Jarvis had no workflow for, go to the review queue. A platform admin can promote a reviewed lesson into the index
 * (see promotion.ts). Nothing here changes the index on its own.
 */

export interface FeedbackInput {
  helpful: boolean;
  question: string;
  reply: string;
  /** Optional channel label, for example "web" or "slack". */
  channel: string;
}

export function recordFeedback(actor: string, input: FeedbackInput): void {
  record({
    kind: "feedback",
    actor,
    status: input.helpful ? "helpful" : "not_helpful",
    detail: JSON.stringify({
      channel: input.channel.slice(0, 20),
      question: scrub(input.question).slice(0, 500),
      reply: scrub(input.reply).slice(0, 300),
    }),
  });
}

/** A stable reference for a queue item. It is derived from the ledger entry, so it survives a page reload. */
export function gapIdOf(entry: Pick<AuditEntry, "at" | "actor" | "kind" | "detail">): string {
  return crypto.createHash("sha256").update(`${entry.at}|${entry.actor}|${entry.kind}|${entry.detail}`).digest("hex").slice(0, 16);
}

export interface GapItem {
  id: string;
  at: string;
  kind: "capability_gap" | "feedback";
  actor: string;
  detail: string;
  status: "open" | "promoted";
  reviewedBy: string | null;
  reviewedAt: string | null;
}

interface Promotion {
  reviewedBy: string;
  reviewedAt: string;
}

/** Promotions recorded against each queue item. The ledger is append-only, so a promotion is a new entry. */
export function promotions(): Map<string, Promotion> {
  const out = new Map<string, Promotion>();
  for (const entry of recentEntries(1000)) {
    if (entry.kind !== "promotion") continue;
    try {
      const parsed = JSON.parse(entry.detail) as { gapId?: string };
      if (parsed.gapId) out.set(parsed.gapId, { reviewedBy: entry.actor, reviewedAt: entry.at });
    } catch {
      // A malformed promotion entry is ignored rather than breaking the queue.
    }
  }
  return out;
}

/** The review queue: requests with no governed workflow, and answers marked not helpful. Newest first. */
export function gapReport(limit = 50): GapItem[] {
  const done = promotions();
  const items: AuditEntry[] = recentEntries(1000).filter(
    (entry) => entry.kind === "capability_gap" || (entry.kind === "feedback" && entry.status === "not_helpful")
  );
  return items
    .slice(-limit)
    .reverse()
    .map((entry) => {
      const id = gapIdOf(entry);
      const promoted = done.get(id);
      return {
        id,
        at: entry.at,
        kind: entry.kind as GapItem["kind"],
        actor: entry.actor,
        detail: entry.detail,
        status: promoted ? "promoted" : "open",
        reviewedBy: promoted?.reviewedBy ?? null,
        reviewedAt: promoted?.reviewedAt ?? null,
      };
    });
}

/** Finds one queue item by its reference. Null when no item has that reference. */
export function findGap(id: string): GapItem | null {
  return gapReport(1000).find((item) => item.id === id) ?? null;
}
