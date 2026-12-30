import { appendFileSync } from "node:fs";
import { config } from "../config";
import { scrub } from "../rag/sanitizer";

/**
 * Audit ledger. Every preview, execution, verification and capability gap is recorded. Text is scrubbed before it
 * is stored, so credentials never reach the ledger.
 */

export type Verification = "VERIFIED" | "PENDING" | "FAILED" | "NOT_CHECKED";

export interface AuditEntry {
  at: string;
  kind: "preview" | "execution" | "cancelled" | "capability_gap" | "knowledge" | "feedback" | "promotion";
  actor: string;
  capabilityId?: string;
  capabilityVersion?: string;
  status?: string;
  verification?: Verification;
  detail: string;
  url?: string | null;
}

const MAX_IN_MEMORY = 1000;
const entries: AuditEntry[] = [];

export function record(entry: Omit<AuditEntry, "at" | "detail"> & { detail: string }): AuditEntry {
  const clean: AuditEntry = {
    ...entry,
    at: new Date().toISOString(),
    actor: scrub(entry.actor),
    detail: scrub(entry.detail).slice(0, 1200),
    url: entry.url ? scrub(entry.url) : undefined,
  };
  entries.push(clean);
  if (entries.length > MAX_IN_MEMORY) entries.splice(0, entries.length - MAX_IN_MEMORY);
  if (config.auditLedgerPath) {
    try {
      appendFileSync(config.auditLedgerPath, `${JSON.stringify(clean)}\n`, "utf8");
    } catch {
      // A failed ledger write never blocks the user. The in-memory copy still exists.
    }
  }
  return clean;
}

export function recentEntries(limit = 50): AuditEntry[] {
  return entries.slice(-limit);
}
