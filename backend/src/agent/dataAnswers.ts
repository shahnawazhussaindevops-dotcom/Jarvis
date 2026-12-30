import { listCcbs } from "../workflows/ccb.service";
import { owners, roster, type OwnerRecord } from "../workflows/oncall.service";
import { errorMessage } from "../sanitizer";
import type { Intent } from "./intents";

/**
 * Answers the read intents from live data: the roster, the owner catalog and change windows.
 * Each source is read on its own, so one unavailable source never blocks the others.
 */

export interface DataAnswer {
  text: string;
  facts: string[];
}

const MAX_ROWS = 12;
const MAX_FACTS = 60;

function recordLine(record: OwnerRecord): string {
  return Object.entries(record)
    .filter(([key]) => key !== "source")
    .slice(0, 8)
    .map(([key, value]) => `${key}: ${value}`)
    .join(" · ");
}

async function oncallSection(facts: string[]): Promise<string> {
  try {
    const result = await roster();
    if (!result.configured || result.groups.length === 0) {
      return `**On-call roster**\n- ${result.note || "No shifts found."}`;
    }
    const lines = ["**On-call roster**"];
    for (const group of result.groups) {
      lines.push(`- ${group.name}`);
      group.entries.slice(0, MAX_ROWS).forEach((entry) => lines.push(`  - ${entry}`));
      group.entries.slice(0, MAX_FACTS).forEach((entry) => facts.push(`On-call (${group.name}): ${entry}`));
    }
    return lines.join("\n");
  } catch (err) {
    return `**On-call roster**\n- Could not be read right now (${errorMessage(err)}).`;
  }
}

async function ownersSection(query: string, facts: string[]): Promise<string> {
  try {
    const result = await owners(query);
    if (!result.configured) return `**Service owners**\n- ${result.note}`;
    if (result.records.length === 0) {
      return `**Service owners**\n- No service matches${query ? ` "${query}"` : ""} in the catalog.`;
    }
    const shown = result.records.slice(0, MAX_ROWS);
    const lines = [`**Service owners**`, `- ${result.total} match${result.total === 1 ? "" : "es"}${result.total > shown.length ? `, showing ${shown.length}` : ""}.`];
    shown.forEach((record) => lines.push(`  - ${recordLine(record)}`));
    result.records.slice(0, MAX_FACTS).forEach((record) => facts.push(`Service owner record: ${recordLine(record)}`));
    return lines.join("\n");
  } catch (err) {
    return `**Service owners**\n- Could not be read right now (${errorMessage(err)}).`;
  }
}

async function ccbSection(facts: string[]): Promise<string> {
  try {
    const listing = await listCcbs();
    if (!listing.configured) return `**Change windows**\n- ${listing.note}`;
    if (listing.ccbs.length === 0) return `**Change windows**\n- ${listing.note || "No open change windows."}`;
    const lines = ["**Change windows**"];
    listing.ccbs.slice(0, MAX_ROWS).forEach((ccb) => {
      lines.push(`- ${ccb.code} · ${ccb.title} · ${ccb.status} · ${ccb.environment} · ${ccb.windowAt} to ${ccb.windowEndAt}`);
    });
    listing.ccbs.slice(0, MAX_FACTS).forEach((ccb) => facts.push(`Change window ${ccb.code}: ${ccb.title}, ${ccb.status}, ${ccb.environment}, ${ccb.windowAt} to ${ccb.windowEndAt}`));
    return lines.join("\n");
  } catch (err) {
    return `**Change windows**\n- Could not be read right now (${errorMessage(err)}).`;
  }
}

export async function answerFromSources(intents: Intent[]): Promise<DataAnswer> {
  const facts: string[] = [];
  const sections: string[] = [];
  const kinds = new Set(intents.map((intent) => intent.kind));
  const ownerIntent = intents.find((intent): intent is Extract<Intent, { kind: "owners" }> => intent.kind === "owners");

  if (kinds.has("oncall") || kinds.has("source-of-truth")) sections.push(await oncallSection(facts));
  if (ownerIntent) sections.push(await ownersSection(ownerIntent.query, facts));
  if (kinds.has("ccb-list") || kinds.has("ccb-raise")) sections.push(await ccbSection(facts));
  if (kinds.has("ccb-approve")) {
    sections.push("**Approvals**\n- Approvals are signed by the named approvers in Checkpoint. Jarvis never approves on anyone's behalf. Open the change window to see who must sign.");
  }
  if (kinds.has("source-of-truth") && !ownerIntent) {
    sections.push("**Source of truth**\n- Ask about a service by name to read its owner record, or ask who is on call this month.");
  }

  return { text: sections.join("\n\n"), facts };
}
