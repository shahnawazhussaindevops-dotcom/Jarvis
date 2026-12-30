import { config } from "../config";
import { HttpError, requestJson } from "../http";
import { companyEmail, jiraKey, oneOf, requireConfirmed, text } from "../validation";
import { recordReceipt, trackedAction, type Receipt } from "./receipts";

/**
 * Checkpoint change-control bridge. Jarvis acts as a bot user and never approves on anyone's behalf.
 * The create payload keeps the twelve-key LK Tech schema the Checkpoint API expects.
 */

export interface CcbRecord {
  code: string;
  title: string;
  status: string;
  environment: string;
  risk: string;
  windowAt: string;
  windowEndAt: string;
  systemOwner: string;
  services: { team: string; approvers: string[] }[];
  link: string;
  /** The rollback plan as written on the change record. Empty when none was recorded. */
  rollback: string;
}

export interface CcbListing {
  configured: boolean;
  ccbs: CcbRecord[];
  approvers: Record<string, string[]>;
  note: string;
}

export const CCB_ENVIRONMENTS = ["Preprod", "Production"] as const;
export const CCB_RISKS = ["Low", "Medium", "High"] as const;

export interface CcbInput {
  title: string;
  environment: (typeof CCB_ENVIRONMENTS)[number];
  risk: (typeof CCB_RISKS)[number];
  team: string;
  approver: string;
  systemOwner: string;
  windowAt: string;
  windowEndAt: string;
  description: string;
  rollback: string;
  tested: "Yes" | "No";
  project: string;
  systems: string;
  jiraKey: string;
  riskNote: string;
  confirmed: true;
}

function ensureConfigured(): { apiUrl: string; headers: Record<string, string> } {
  if (!config.checkpoint.apiUrl || !config.checkpoint.botToken) {
    throw new HttpError(503, "Checkpoint is not configured on this environment.", "unconfigured");
  }
  return {
    apiUrl: config.checkpoint.apiUrl,
    headers: {
      Authorization: `Bearer ${config.checkpoint.botToken}`,
      "Content-Type": "application/json",
      Accept: "application/json",
    },
  };
}

function str(obj: Record<string, unknown>, keys: string[]): string {
  for (const key of keys) {
    const value = obj[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return "";
}

function emailList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string" && item.includes("@"));
}

function normalise(item: unknown): CcbRecord | null {
  if (!item || typeof item !== "object") return null;
  const obj = item as Record<string, unknown>;
  const code = str(obj, ["code", "ccbCode", "id"]);
  if (!code) return null;
  const serviceRaw = Array.isArray(obj.service) ? obj.service : [];
  const services = serviceRaw
    .filter((entry): entry is Record<string, unknown> => Boolean(entry) && typeof entry === "object")
    .map((entry) => ({ team: str(entry, ["team", "name"]), approvers: emailList(entry.approvers) }))
    .filter((entry) => entry.team);
  return {
    code,
    title: str(obj, ["title", "name"]) || code,
    status: str(obj, ["status", "state"]) || "unknown",
    environment: str(obj, ["environment", "env"]),
    risk: str(obj, ["risk"]),
    windowAt: str(obj, ["windowAt", "start"]),
    windowEndAt: str(obj, ["windowEndAt", "end"]),
    systemOwner: str(obj, ["systemOwner", "owner"]),
    services,
    link: config.checkpoint.webUrl ? `${config.checkpoint.webUrl}/ccb/${encodeURIComponent(code)}` : "",
    rollback: str(obj, ["rollback", "rollbackPlan"]),
  };
}

/** Most-used approvers per team, so the create form can recommend one. */
export function approverDirectory(ccbs: CcbRecord[]): Record<string, string[]> {
  const counts = new Map<string, Map<string, number>>();
  for (const ccb of ccbs) {
    for (const service of ccb.services) {
      const teamCounts = counts.get(service.team) ?? new Map<string, number>();
      for (const approver of service.approvers) {
        teamCounts.set(approver, (teamCounts.get(approver) ?? 0) + 1);
      }
      counts.set(service.team, teamCounts);
    }
  }
  const out: Record<string, string[]> = {};
  for (const [team, teamCounts] of counts) {
    out[team] = [...teamCounts.entries()].sort((a, b) => b[1] - a[1]).map(([email]) => email);
  }
  return out;
}

export async function listCcbs(): Promise<CcbListing> {
  if (!config.checkpoint.apiUrl || !config.checkpoint.botToken) {
    return {
      configured: false,
      ccbs: [],
      approvers: {},
      note: "Checkpoint is not configured on this environment. Live change records appear here once the bot token is bound.",
    };
  }
  const { apiUrl, headers } = ensureConfigured();
  const raw = await requestJson<unknown>(`${apiUrl}/ccbs`, { headers, timeoutMs: 20_000 });
  const items = Array.isArray(raw)
    ? raw
    : raw && typeof raw === "object" && Array.isArray((raw as { items?: unknown }).items)
      ? ((raw as { items: unknown[] }).items)
      : [];
  const ccbs = items.map(normalise).filter((ccb): ccb is CcbRecord => ccb !== null);
  return { configured: true, ccbs, approvers: approverDirectory(ccbs), note: "" };
}

export function parseCcb(body: Record<string, unknown>): CcbInput {
  requireConfirmed(body.confirmed);
  const windowAt = text(body.windowAt, "Window start", 40);
  const windowEndAt = text(body.windowEndAt, "Window end", 40);
  const start = Date.parse(windowAt);
  const end = Date.parse(windowEndAt);
  if (Number.isNaN(start) || Number.isNaN(end)) {
    throw new HttpError(400, "Window start and end must be valid date times.", "validation");
  }
  if (end <= start) {
    throw new HttpError(400, "Window end must be after the start.", "validation");
  }
  if (end - start > 24 * 60 * 60 * 1000) {
    throw new HttpError(400, "A change window can be at most 24 hours.", "validation");
  }
  const rawJira = typeof body.jiraKey === "string" ? body.jiraKey.trim() : "";
  return {
    title: text(body.title, "Title", 120, 5),
    environment: oneOf(body.environment, CCB_ENVIRONMENTS, "Environment"),
    risk: oneOf(body.risk, CCB_RISKS, "Risk"),
    team: text(body.team, "Team", 80, 2),
    approver: companyEmail(body.approver, "Approver"),
    systemOwner: companyEmail(body.systemOwner, "System owner"),
    windowAt: new Date(start).toISOString(),
    windowEndAt: new Date(end).toISOString(),
    description: text(body.description, "Description", 4000, 20),
    rollback: text(body.rollback, "Rollback plan", 2000, 10),
    tested: oneOf(body.tested, ["Yes", "No"] as const, "Tested"),
    project: text(body.project, "Project", 120, 2),
    systems: text(body.systems, "Systems", 300, 2),
    jiraKey: rawJira ? jiraKey(rawJira, "Jira key", ["SERVER", "DEVOPS", "SREN", "INFRA", "SRE", "NOC"]) : "",
    riskNote: typeof body.riskNote === "string" ? body.riskNote.trim().slice(0, 1000) : "",
    confirmed: true,
  };
}

export async function raiseCcb(input: CcbInput, actor: string): Promise<Receipt> {
  const base = {
    kind: "ccb" as const,
    title: `CCB: ${input.title}`,
    variables: { ENVIRONMENT: input.environment, RISK: input.risk, WINDOW: input.windowAt, TEAM: input.team },
    actor,
  };

  return trackedAction(base, async () => {
    const { apiUrl, headers } = ensureConfigured();
    const jiraUrl = input.jiraKey ? `${config.jira.baseUrl}/browse/${input.jiraKey}` : "";
    const payload = {
      template: "general",
      title: input.title,
      environment: input.environment,
      risk: input.risk,
      businessUnit: "LK Tech",
      systemOwner: input.systemOwner,
      windowAt: input.windowAt,
      windowEndAt: input.windowEndAt,
      service: [{ team: input.team, approvers: [input.approver] }],
      people: { "Infrastructure & Platform": [], Security: [], QA: [], DevOps: [], DataOps: [] },
      developerSignoffs: [],
      data: {
        description: input.description,
        tested: input.tested,
        project: input.project,
        systems: input.systems,
        riskNote: input.riskNote,
        rollback: input.rollback,
        jira: jiraUrl,
      },
    };

    const created = await requestJson<Record<string, unknown>>(`${apiUrl}/ccbs`, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      timeoutMs: 20_000,
    });

    const code = str(created, ["code", "ccbCode", "id"]);
    return recordReceipt({
      ...base,
      status: "created",
      detail: code
        ? `${code} submitted. Approval comes from the listed approver in Checkpoint.`
        : "Submitted to Checkpoint. Approval comes from the listed approver in Checkpoint.",
      url: code && config.checkpoint.webUrl ? `${config.checkpoint.webUrl}/ccb/${encodeURIComponent(code)}` : null,
    });
  });
}
