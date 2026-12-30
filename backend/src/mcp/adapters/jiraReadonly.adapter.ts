import { config } from "../../config";
import { HttpError, basicAuth, requestJson } from "../../http";
import { BaseAdapter, type AdapterCategory, type AdapterMode } from "./base";

/**
 * Read-only Jira access. Only GET requests exist in this module.
 * Ticket creation lives in workflows/jira.service.ts behind the confirmation gate.
 */

export interface IssueSummary {
  key: string;
  summary: string;
  status: string;
  priority: string;
  assignee: string;
  updated: string;
  url: string;
}

interface RawIssue {
  key: string;
  fields?: {
    summary?: string;
    status?: { name?: string };
    priority?: { name?: string };
    assignee?: { displayName?: string } | null;
    updated?: string;
  };
}

function headers(): Record<string, string> {
  if (!config.jira.email || !config.jira.apiToken) {
    throw new HttpError(503, "Jira credentials are not configured on this environment.", "unconfigured");
  }
  return { Authorization: basicAuth(config.jira.email, config.jira.apiToken), Accept: "application/json" };
}

function summarise(issue: RawIssue): IssueSummary {
  return {
    key: issue.key,
    summary: issue.fields?.summary ?? "",
    status: issue.fields?.status?.name ?? "Unknown",
    priority: issue.fields?.priority?.name ?? "None",
    assignee: issue.fields?.assignee?.displayName ?? "Unassigned",
    updated: issue.fields?.updated ?? "",
    url: `${config.jira.baseUrl}/browse/${issue.key}`,
  };
}

const FIELDS = "summary,status,priority,assignee,updated";

export async function getIssue(key: string): Promise<IssueSummary> {
  const raw = await requestJson<RawIssue>(
    `${config.jira.baseUrl}/rest/api/3/issue/${encodeURIComponent(key)}?fields=${FIELDS}`,
    { headers: headers(), timeoutMs: 15_000 }
  );
  return summarise(raw);
}

/** JQL is scoped to the allowed DevOps projects, and free text is escaped before it is quoted. */
export async function searchIssues(term: string, max = 20): Promise<IssueSummary[]> {
  const scope = `project in (${config.jira.allowedProjects.join(", ")})`;
  const clean = term.trim().slice(0, 120);
  const escaped = clean.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  const jql = clean === "" ? `${scope} ORDER BY updated DESC` : `${scope} AND text ~ "${escaped}" ORDER BY updated DESC`;
  const res = await requestJson<{ issues?: RawIssue[] }>(
    `${config.jira.baseUrl}/rest/api/3/search/jql?jql=${encodeURIComponent(jql)}&maxResults=${Math.min(max, 50)}&fields=${FIELDS}`,
    { headers: headers(), timeoutMs: 15_000 }
  );
  return (res.issues ?? []).map(summarise);
}

export class JiraReadonlyAdapter extends BaseAdapter {
  readonly id = "jira";
  readonly name = "Jira (read-only)";
  readonly category: AdapterCategory = "code";
  readonly defaultTools = ["Issue lookup by key", "JQL search (DevOps projects)"];

  mode(): AdapterMode {
    return this.isConfigured() ? "rest" : "unconfigured";
  }

  isConfigured(): boolean {
    return config.jira.email.length > 0 && config.jira.apiToken.length > 0;
  }

  protected async probe() {
    await requestJson(`${config.jira.baseUrl}/rest/api/3/myself`, { headers: headers(), timeoutMs: 10_000 });
    return { message: "Authenticated read access confirmed." };
  }
}
