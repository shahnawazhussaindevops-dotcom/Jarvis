/**
 * Turns a message into intents. Slash commands and plain language map to the same intents, so
 * "/oncall-roaster-month" and "who is on call this month" take the same path.
 * Reads are answered from live data. Writes are never executed from chat: they become handoffs.
 */

export type Intent =
  | { kind: "oncall" }
  | { kind: "owners"; query: string }
  | { kind: "source-of-truth" }
  | { kind: "ccb-list" }
  | { kind: "ccb-raise" }
  | { kind: "ccb-approve" }
  | { kind: "access" }
  | { kind: "pipeline" }
  | { kind: "scaffold" };

const SLASH: Record<string, Intent["kind"]> = {
  "/oncall-roaster-month": "oncall",
  "/oncall-roaster-date": "oncall",
  "/gitlab-access": "access",
  "/gitlab-pipeline": "pipeline",
  "/gitlab-create": "scaffold",
};

const ARTICLE = "(?:(?:the|a|an|this|that|our|my)\\s+)?";
const NAME = "([a-z0-9][a-z0-9._-]{1,60})";

/** Pulls the service or team named after "owner of", "owns", "owned by" or "about". */
export function ownerQuery(message: string): string {
  const patterns = [
    new RegExp(`(?:owner|owners|owns|owned by|ownership of|owned)\\s+(?:of\\s+|for\\s+)?${ARTICLE}${NAME}`, "i"),
    new RegExp(`services?\\s+(?:owned by|of|for)\\s+${ARTICLE}${NAME}`, "i"),
    new RegExp(`\\babout\\s+${ARTICLE}${NAME}`, "i"),
  ];
  for (const pattern of patterns) {
    const match = message.match(pattern);
    if (match && !/^(service|services|team|app|the)$/i.test(match[1])) return match[1].toLowerCase();
  }
  return "";
}

/** Detects every intent in the message. Slash commands take precedence over wording. */
export function detectIntents(message: string): Intent[] {
  const found: Intent[] = [];
  const trimmed = message.trim();
  const slash = trimmed.match(/^\/([a-z-]+)(?:\s+(\S+))?/i);

  if (slash) {
    const command = `/${slash[1].toLowerCase()}`;
    const sub = (slash[2] ?? "").toLowerCase();
    if (command === "/ccb") {
      // probe and test are diagnostics: the integrations handoff covers them, so they add no data intent.
      if (["new", "create", "raise"].includes(sub)) found.push({ kind: "ccb-raise" });
      else if (!["probe", "prove", "test", "test-notify"].includes(sub)) found.push({ kind: "ccb-list" });
    } else if (SLASH[command]) {
      const kind = SLASH[command];
      if (kind === "oncall") found.push({ kind: "oncall" });
      else if (kind === "access") found.push({ kind: "access" });
      else if (kind === "pipeline") found.push({ kind: "pipeline" });
      else if (kind === "scaffold") found.push({ kind: "scaffold" });
    }
  }

  const lower = trimmed.toLowerCase();
  const add = (intent: Intent) => {
    if (!found.some((item) => item.kind === intent.kind)) found.push(intent);
  };

  if (/\b(on-?call|roster|shift|who('s| is) on)\b/.test(lower)) add({ kind: "oncall" });
  if (/\b(owner|owners|owns|owned|ownership|service catalog)\b/.test(lower)) add({ kind: "owners", query: ownerQuery(trimmed) });
  if (/\b(yaml|services\.yaml|roaster\.yaml|user\.yaml|source of truth|source-of-truth|catalog)\b/.test(lower)) {
    add({ kind: "source-of-truth" });
    add({ kind: "owners", query: ownerQuery(trimmed) });
  }
  if (/\b(raise|create|new|open|file|submit)\b.*\b(ccb|change request|change window)\b/.test(lower)) add({ kind: "ccb-raise" });
  if (/\b(ccbs?|change windows?|change requests?|change calendar)\b/.test(lower) && !found.some((i) => i.kind === "ccb-raise")) {
    add({ kind: "ccb-list" });
  }
  if (/\bapprov(e|al|ed)\b.*\b(ccb|change|window)\b|\bsign ?off\b/.test(lower)) add({ kind: "ccb-approve" });
  if (/\b(access|permission|grant|revoke)\b/.test(lower)) add({ kind: "access" });
  if (/\b(pipeline|retry|scaffold)\b/.test(lower)) add({ kind: "pipeline" });

  return found;
}
