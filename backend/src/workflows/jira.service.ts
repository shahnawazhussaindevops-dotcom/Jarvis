import { config } from "../config";
import { HttpError, basicAuth, requestJson } from "../http";
import { oneOf, optionalText, requireConfirmed, text } from "../validation";
import { recordReceipt, trackedAction, type Receipt } from "./receipts";

/** The only path that creates Jira issues. Search and read stay in the read-only adapter. */

export const JIRA_PRIORITIES = ["Highest", "High", "Medium", "Low", "Lowest"] as const;

export interface TicketInput {
  summary: string;
  team: string;
  priority: (typeof JIRA_PRIORITIES)[number];
  description: string;
  acceptance: string;
  confirmed: true;
}

export function parseTicket(body: Record<string, unknown>): TicketInput {
  requireConfirmed(body.confirmed);
  return {
    summary: text(body.summary, "Summary", 180, 8),
    team: text(body.team, "Team", 60, 2),
    priority: oneOf(body.priority, JIRA_PRIORITIES, "Priority"),
    description: text(body.description, "Description", 4000, 20),
    acceptance: optionalText(body.acceptance, 2000),
    confirmed: true,
  };
}

function labelFor(team: string): string {
  return team.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "jarvis";
}

/** Atlassian Document Format: one paragraph per block of text. */
function toAdf(paragraphs: string[]) {
  return {
    type: "doc",
    version: 1,
    content: paragraphs.map((paragraph) => ({
      type: "paragraph",
      content: [{ type: "text", text: paragraph.slice(0, 4000) }],
    })),
  };
}

export async function createTicket(input: TicketInput, actor: string): Promise<Receipt> {
  if (!config.jira.email || !config.jira.apiToken) {
    throw new HttpError(503, "Jira credentials are not configured on this environment.", "unconfigured");
  }
  const project = config.jira.techInfraProject;
  const base = {
    kind: "jira" as const,
    title: `Raise ${project} task: ${input.summary}`,
    variables: { project, team: input.team, priority: input.priority },
    actor,
  };

  return trackedAction(base, async () => {
    const paragraphs = [input.description, input.acceptance ? `Acceptance criteria:\n${input.acceptance}` : ""].filter(Boolean);
    const created = await requestJson<{ key: string }>(`${config.jira.baseUrl}/rest/api/3/issue`, {
      method: "POST",
      headers: {
        Authorization: basicAuth(config.jira.email, config.jira.apiToken),
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify({
        fields: {
          project: { key: project },
          summary: input.summary,
          issuetype: { name: "Task" },
          priority: { name: input.priority },
          labels: ["jarvis-self-service", labelFor(input.team)],
          description: toAdf(paragraphs),
        },
      }),
      timeoutMs: 20_000,
    });

    return recordReceipt({
      ...base,
      status: "created",
      detail: `${created.key} created with priority ${input.priority} for team ${input.team}.`,
      url: `${config.jira.baseUrl}/browse/${created.key}`,
    });
  });
}
