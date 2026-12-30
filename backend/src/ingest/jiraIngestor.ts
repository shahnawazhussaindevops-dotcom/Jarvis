import { config } from "../config";
import type { RagEngine, ChunkInput } from "../rag/engine";
import { scrub } from "../rag/sanitizer";
import { basicAuth, requestJson } from "../http";
import { errorMessage } from "../sanitizer";
import type { IngestState } from "../rag/storageSync";
import type { IngestSummary } from "./summary";

/**
 * Read-only Jira ingestor. It pulls recently resolved issues from the DevOps projects and distils each one into a
 * Problem, Signal, Root cause, Fix chunk. Only issues whose distilled text changed are re-indexed. Nothing is written
 * back to Jira. Credentials and tokens are scrubbed from every field before they are stored.
 */

const LOOKBACK_DAYS = 30;
const PAGE_SIZE = 50;
const MAX_PAGES = 10;
const FIELDS = ["summary", "description", "updated", "resolution", "status", "issuetype", "labels"];

interface AdfNode {
  type?: string;
  text?: string;
  content?: AdfNode[];
}

interface JiraIssue {
  key: string;
  fields: {
    summary?: string;
    description?: unknown;
    updated?: string;
    resolution?: { name?: string } | null;
    status?: { name?: string };
  };
}

interface JiraSearchPage {
  issues?: JiraIssue[];
  nextPageToken?: string;
  isLast?: boolean;
}

/** Flattens Atlassian document format, or plain text, to readable lines. */
export function adfToText(node: unknown): string {
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(adfToText).join("\n");
  if (!node || typeof node !== "object") return "";
  const current = node as AdfNode;
  if (current.type === "text" && typeof current.text === "string") return current.text;
  const inner = Array.isArray(current.content) ? current.content.map(adfToText).join(current.type === "paragraph" ? "" : "\n") : "";
  return current.type === "paragraph" || current.type === "heading" ? `${inner}\n` : inner;
}

/** The text after a label such as "Root cause:" or "Fix:". Null when the label is absent. */
function labelled(lines: string[], label: RegExp): string | null {
  for (const line of lines) {
    const match = line.match(new RegExp(`${label.source}[^:\\-]*[:\\-]\\s*(.+)`, "i"));
    if (match?.[1]) return match[1].trim().slice(0, 300);
  }
  return null;
}

export function distil(issue: JiraIssue): { title: string; text: string; updated: string } {
  const summary = scrub(issue.fields.summary ?? issue.key).trim().slice(0, 200);
  const description = scrub(adfToText(issue.fields.description)).replace(/\n{2,}/g, "\n").trim().slice(0, 4000);
  const lines = description.split("\n").map((line) => line.trim()).filter(Boolean);
  const signal = (lines[0] ?? "").slice(0, 240) || "not recorded";
  const rootCause = labelled(lines, /root\s*cause/) ?? "not recorded";
  const fix = labelled(lines, /(fix|resolution|mitigation|solution|workaround)/) ?? issue.fields.resolution?.name ?? "not recorded";
  const text = [`Problem: ${summary}`, `Signal: ${signal}`, `Root cause: ${rootCause}`, `Fix: ${scrub(fix)}`].join("\n");
  return { title: `${issue.key} ${summary}`, text, updated: issue.fields.updated ?? new Date().toISOString() };
}

/** Jira writes offsets as +0530. Date parsing is stricter, so the colon is put back first. */
export function parseJiraDate(value: string): number {
  return Date.parse(value.replace(/([+-]\d{2})(\d{2})$/, "$1:$2"));
}

function jqlTime(value: string | number): string {
  const date = new Date(typeof value === "number" ? value : parseJiraDate(value));
  if (Number.isNaN(date.getTime())) return jqlTime(Date.now());
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`;
}

async function fetchIssues(since: string): Promise<JiraIssue[]> {
  const projects = config.jira.allowedProjects.join(",");
  const jql = `project in (${projects}) AND resolution is not EMPTY AND updated >= "${since}" ORDER BY updated ASC`;
  const out: JiraIssue[] = [];
  let token: string | undefined;
  for (let page = 0; page < MAX_PAGES; page++) {
    const body: Record<string, unknown> = { jql, maxResults: PAGE_SIZE, fields: FIELDS };
    if (token) body.nextPageToken = token;
    const res = await requestJson<JiraSearchPage>(`${config.jira.baseUrl}/rest/api/3/search/jql`, {
      method: "POST",
      headers: {
        Authorization: basicAuth(config.jira.email, config.jira.apiToken),
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(body),
      timeoutMs: 20_000,
    });
    out.push(...(res.issues ?? []));
    if (res.isLast || !res.nextPageToken || (res.issues ?? []).length === 0) break;
    token = res.nextPageToken;
  }
  return out;
}

/** Ingests recently resolved DevOps issues. Skipped, with the reason, when the Jira token is not set. */
export async function syncJira(engine: RagEngine, state: IngestState, now = Date.now()): Promise<IngestSummary> {
  const summary: IngestSummary = { source: "jira", status: "ok", added: 0, updated: 0, unchanged: 0 };
  if (!config.jira.email || !config.jira.apiToken) {
    return { ...summary, status: "skipped", reason: "Jira is not configured on this environment." };
  }
  const since = state.jiraSince || jqlTime(now - LOOKBACK_DAYS * 24 * 60 * 60 * 1000);
  let issues: JiraIssue[];
  try {
    issues = await fetchIssues(since);
  } catch (err) {
    return { ...summary, status: "failed", reason: errorMessage(err) };
  }

  for (const issue of issues) {
    const distilled = distil(issue);
    const id = `jira:${issue.key}`;
    const existing = engine.get(id);
    if (existing && existing.text === distilled.text && existing.title === distilled.title) {
      summary.unchanged += 1;
      continue;
    }
    const chunk: ChunkInput = {
      id,
      docType: "rca",
      source: `Jira: ${issue.key}`,
      title: distilled.title,
      text: distilled.text,
      meta: { project: issue.key.split("-")[0].toLowerCase() },
      updatedAt: distilled.updated,
      confidence: 0.9,
    };
    const result = engine.upsert(chunk);
    if (result === "added") summary.added += 1;
    else if (result === "updated") summary.updated += 1;
    else summary.unchanged += 1;
  }

  const stamps = issues.map((issue) => parseJiraDate(issue.fields.updated ?? "")).filter((value) => !Number.isNaN(value));
  // JQL reads times in the Jira site's timezone, so the window keeps a one-day overlap. Unchanged issues are skipped anyway.
  if (stamps.length > 0) state.jiraSince = jqlTime(Math.max(...stamps) - 24 * 60 * 60 * 1000);
  return summary;
}
