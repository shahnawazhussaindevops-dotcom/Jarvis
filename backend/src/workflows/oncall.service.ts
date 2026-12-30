import { parse } from "yaml";
import { config } from "../config";
import { readSourceFile } from "../mcp/adapters/gitlab.adapter";
import { errorMessage } from "../sanitizer";

/**
 * Reads the source-of-truth YAML from the jarvis repository on every request, cached for five minutes.
 * Nothing here is hard-coded. If the token is missing, the response says so and returns no names.
 */

export interface RosterGroup {
  name: string;
  entries: string[];
}

export interface RosterResult {
  configured: boolean;
  groups: RosterGroup[];
  note: string;
}

export interface OwnerRecord {
  [field: string]: string;
}

export interface OwnersResult {
  configured: boolean;
  records: OwnerRecord[];
  total: number;
  note: string;
}

const NOT_CONFIGURED = "Source-of-truth access is not configured on this environment. Add the automation token to read the rosters.";
const MAX_RECORDS = 300;

function scalar(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return String(value);
  return "";
}

/** Flattens one level of nesting into a single readable line per entry. */
function describe(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value.flatMap((item) => describe(item));
  }
  if (value && typeof value === "object") {
    const pairs = Object.entries(value as Record<string, unknown>)
      .map(([key, inner]) => {
        const text = Array.isArray(inner) ? inner.map(scalar).filter(Boolean).join(", ") : scalar(inner);
        return text ? `${key}: ${text}` : "";
      })
      .filter(Boolean);
    return pairs.length ? [pairs.join(" | ")] : [];
  }
  const text = scalar(value);
  return text ? [text] : [];
}

export async function roster(): Promise<RosterResult> {
  if (!config.gitlab.token) {
    return { configured: false, groups: [], note: NOT_CONFIGURED };
  }
  try {
    const doc = parse(await readSourceFile("roaster.yaml")) as Record<string, unknown> | null;
    if (!doc || typeof doc !== "object") {
      return { configured: true, groups: [], note: "roaster.yaml is empty." };
    }
    const groups = Object.entries(doc)
      .filter(([name]) => /noc|devops|data\s*ops|dataops/i.test(name))
      .map(([name, value]) => ({ name, entries: describe(value).slice(0, 40) }));
    return { configured: true, groups, note: groups.length ? "" : "No NOC, DevOps or DataOps shifts were found in roaster.yaml." };
  } catch (err) {
    return { configured: true, groups: [], note: `Roster could not be read: ${errorMessage(err)}` };
  }
}

/** Collects object records from arrays at the top level, or one level below it. */
function collectRecords(doc: unknown, source: string): OwnerRecord[] {
  const arrays: unknown[][] = [];
  if (Array.isArray(doc)) {
    arrays.push(doc);
  } else if (doc && typeof doc === "object") {
    for (const value of Object.values(doc as Record<string, unknown>)) {
      if (Array.isArray(value)) arrays.push(value);
    }
  }
  const out: OwnerRecord[] = [];
  for (const list of arrays) {
    for (const item of list) {
      if (!item || typeof item !== "object") continue;
      const record: OwnerRecord = { source };
      for (const [key, value] of Object.entries(item as Record<string, unknown>)) {
        const text = Array.isArray(value) ? value.map(scalar).filter(Boolean).join(", ") : scalar(value);
        if (text) record[key] = text;
      }
      out.push(record);
    }
  }
  return out;
}

export async function owners(query: string): Promise<OwnersResult> {
  if (!config.gitlab.token) {
    return { configured: false, records: [], total: 0, note: NOT_CONFIGURED };
  }
  try {
    const services = collectRecords(parse(await readSourceFile("services.yaml")), "services.yaml");

    // user.yaml resolves owner emails into display names when it has a match.
    let names = new Map<string, string>();
    try {
      const users = collectRecords(parse(await readSourceFile("user.yaml")), "user.yaml");
      names = new Map(
        users
          .filter((user) => user.email && (user.name || user.displayName))
          .map((user) => [user.email.toLowerCase(), user.name || user.displayName] as const)
      );
    } catch {
      // Names are optional. Services still list without them.
    }

    const enriched = services.map((record) => {
      const next: OwnerRecord = { ...record };
      for (const [field, value] of Object.entries(record)) {
        if (value.includes("@") && names.has(value.toLowerCase())) {
          next[`${field}_name`] = names.get(value.toLowerCase()) ?? "";
        }
      }
      return next;
    });

    const needle = query.trim().toLowerCase();
    const matched = needle
      ? enriched.filter((record) => Object.values(record).some((value) => value.toLowerCase().includes(needle)))
      : enriched;

    return {
      configured: true,
      records: matched.slice(0, MAX_RECORDS),
      total: matched.length,
      note: enriched.length ? "" : "services.yaml has no service records.",
    };
  } catch (err) {
    return { configured: true, records: [], total: 0, note: `Owners could not be read: ${errorMessage(err)}` };
  }
}
