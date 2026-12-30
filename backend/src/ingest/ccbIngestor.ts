import type { ChunkInput, RagEngine } from "../rag/engine";
import { scrub } from "../rag/sanitizer";
import { errorMessage } from "../sanitizer";
import { approverDirectory, listCcbs, type CcbRecord } from "../workflows/ccb.service";
import type { IngestSummary } from "./summary";

/**
 * Read-only Checkpoint ingestor. It indexes each change record, and one summary per team: the approvers the change
 * history shows for that team, and its recent changes. The request path uses the summary to suggest approvers and
 * rollback plans. Jarvis never approves anything, and nothing is written back to Checkpoint.
 */

function slug(input: string): string {
  return input.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "team";
}

function sameText(existing: { text: string; title: string } | undefined, next: ChunkInput): boolean {
  return Boolean(existing && existing.text === next.text && existing.title === next.title);
}

export function changeChunks(ccbs: CcbRecord[], now: string): ChunkInput[] {
  const out: ChunkInput[] = [];
  for (const ccb of ccbs) {
    const teams = ccb.services.map((service) => service.team).filter(Boolean);
    const rollback = scrub(ccb.rollback ?? "").slice(0, 240);
    const text = scrub(
      [
        `Change ${ccb.code}: ${ccb.title}.`,
        `Environment ${ccb.environment || "not stated"}, risk ${ccb.risk || "not stated"}, status ${ccb.status}.`,
        `Window ${ccb.windowAt || "not stated"} to ${ccb.windowEndAt || "not stated"}.`,
        `Owner ${ccb.systemOwner || "not stated"}. Teams: ${teams.join(", ") || "not listed"}.`,
        rollback ? `Rollback: ${rollback}` : "",
      ]
        .filter(Boolean)
        .join(" ")
    );
    const meta: Record<string, string> = {};
    if (teams[0]) meta.team = teams[0].toLowerCase();
    if (rollback) meta.rollback = rollback;
    if (ccb.environment) meta.environment = ccb.environment.toLowerCase();
    out.push({
      id: `ccb:${ccb.code}`,
      docType: "change_request",
      source: `Checkpoint: ${ccb.code}`,
      title: `${ccb.code} ${ccb.title}`.slice(0, 200),
      text,
      meta,
      updatedAt: now,
      confidence: 0.9,
    });
  }

  const directory = approverDirectory(ccbs);
  for (const [team, approvers] of Object.entries(directory)) {
    const codes = ccbs.filter((ccb) => ccb.services.some((service) => service.team === team)).map((ccb) => ccb.code);
    const approverList = approvers.join(", ");
    out.push({
      id: `team:${slug(team)}`,
      docType: "change_team",
      source: "Checkpoint approvers",
      title: `${team} change approvers`,
      text: scrub(
        `Team ${team}. Valid approvers from recent change records: ${approverList || "none recorded"}. Recent changes: ${codes.slice(-5).join(", ") || "none"}.`
      ),
      meta: { team: team.toLowerCase(), approvers: approverList.slice(0, 300) },
      updatedAt: now,
      confidence: 0.9,
    });
  }
  return out;
}

/** Ingests the change history. Skipped, with the reason, when Checkpoint is not configured. */
export async function syncCheckpoint(engine: RagEngine, now = new Date().toISOString()): Promise<IngestSummary> {
  const summary: IngestSummary = { source: "checkpoint", status: "ok", added: 0, updated: 0, unchanged: 0 };
  let listing;
  try {
    listing = await listCcbs();
  } catch (err) {
    return { ...summary, status: "failed", reason: errorMessage(err) };
  }
  if (!listing.configured) {
    return { ...summary, status: "skipped", reason: listing.note || "Checkpoint is not configured on this environment." };
  }
  for (const chunk of changeChunks(listing.ccbs, now)) {
    if (sameText(engine.get(chunk.id), chunk)) {
      summary.unchanged += 1;
      continue;
    }
    const result = engine.upsert(chunk);
    if (result === "added") summary.added += 1;
    else if (result === "updated") summary.updated += 1;
    else summary.unchanged += 1;
  }
  return summary;
}
