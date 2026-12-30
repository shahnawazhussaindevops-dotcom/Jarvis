import { config } from "../config";
import { requestJson } from "../http";
import {
  accountId,
  companyEmail,
  integer,
  jiraKey,
  oneOf,
  optionalText,
  projectPath,
  requireConfirmed,
  text,
} from "../validation";
import { recordReceipt, trackedAction, type Receipt } from "./receipts";

export const ACCESS_PROVIDERS = ["gitlab", "signoz", "aws"] as const;
export type AccessProvider = (typeof ACCESS_PROVIDERS)[number];

const GITLAB_ROLES = ["guest", "reporter", "developer", "maintainer"] as const;
const SIGNOZ_ROLES = ["viewer", "editor", "admin"] as const;
const AWS_PERMISSION_SETS = ["ReadOnlyAccess", "PowerUserPreprod", "EksDeveloperView", "S3LogReader"] as const;

export interface AccessInput {
  provider: AccessProvider;
  email: string;
  username: string;
  target: string;
  role: string;
  accountId: string;
  permissionSet: string;
  durationHours: number;
  jiraKey: string;
  justification: string;
  dryRun: boolean;
  confirmed: true;
}

export function parseAccess(body: Record<string, unknown>): AccessInput {
  requireConfirmed(body.confirmed);
  const provider = oneOf(body.provider, ACCESS_PROVIDERS, "Provider");
  const base = {
    provider,
    email: companyEmail(body.email),
    username: text(body.username, "Username", 64, 2),
    dryRun: body.dryRun !== false,
    confirmed: true as const,
    justification: optionalText(body.justification, 500),
    jiraKey: "",
    target: "",
    role: "",
    accountId: "",
    permissionSet: "",
    durationHours: 0,
  };

  if (provider === "gitlab") {
    return {
      ...base,
      target: projectPath(body.target, "GitLab project or group path"),
      role: oneOf(body.role, GITLAB_ROLES, "Role"),
    };
  }
  if (provider === "signoz") {
    return {
      ...base,
      target: text(body.target, "SigNoz team", 60, 2),
      role: oneOf(body.role, SIGNOZ_ROLES, "Role"),
    };
  }
  return {
    ...base,
    accountId: accountId(body.accountId),
    permissionSet: oneOf(body.permissionSet, AWS_PERMISSION_SETS, "Permission set"),
    durationHours: integer(body.durationHours, "Duration", 1, 72),
    jiraKey: jiraKey(body.jiraKey, "Jira key", ["SERVER", "DEVOPS", "SREN", "INFRA", "SRE", "NOC"]),
    justification: text(body.justification, "Justification", 500, 10),
  };
}

/**
 * Triggers a GitLab pipeline through the Trigger API.
 * Used by the access and pipeline workflows. The token is read from config only.
 */
export async function triggerPipeline(
  project: string,
  ref: string,
  token: string,
  variables: Record<string, string>
): Promise<{ id: number; web_url: string; status: string }> {
  const form = new URLSearchParams();
  form.set("token", token);
  form.set("ref", ref);
  for (const [key, value] of Object.entries(variables)) {
    form.set(`variables[${key}]`, value);
  }
  return requestJson(`${config.gitlab.base}/api/v4/projects/${encodeURIComponent(project)}/trigger/pipeline`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: form.toString(),
    timeoutMs: 20_000,
  });
}

/** Picks the pipeline and builds the variables for the chosen provider. */
function variablesFor(input: AccessInput, actor: string): { project: string; ref: string; token: string; vars: Record<string, string> } {
  const common = {
    USER_EMAIL: input.email,
    USERNAME: input.username,
    DRY_RUN: input.dryRun ? "true" : "false",
    REQUESTED_BY: actor,
  };

  if (input.provider === "gitlab") {
    const { project, ref, token } = config.pipelines.gitlabAccess;
    return { project, ref, token, vars: { ...common, ACTION: "grant-access", TARGET_PATH: input.target, ROLE: input.role } };
  }
  if (input.provider === "signoz") {
    const { project, ref, token } = config.pipelines.signozAccess;
    return { project, ref, token, vars: { ...common, ACTION: "grant-access", TEAM: input.target, ROLE: input.role } };
  }
  const { project, ref, token } = config.pipelines.awsAccess;
  return {
    project,
    ref,
    token,
    vars: {
      ...common,
      AWS_ACCOUNT_ID: input.accountId,
      PERMISSION_SET: input.permissionSet,
      DURATION_HOURS: String(input.durationHours),
      JIRA_TICKET: input.jiraKey,
      JUSTIFICATION: input.justification,
    },
  };
}

export async function submitAccess(input: AccessInput, actor: string): Promise<Receipt> {
  const title = `${input.provider === "aws" ? "AWS" : input.provider === "signoz" ? "SigNoz" : "GitLab"} access for ${input.email}`;
  const { project, ref, token, vars } = variablesFor(input, actor);
  const base = { kind: "access" as const, title, variables: vars, actor };

  return trackedAction(base, async () => {
    if (input.dryRun) {
      return recordReceipt({
        ...base,
        status: "dry_run",
        detail: "Dry run. Nothing was changed.",
        url: null,
      });
    }

    if (!token) {
      // Without a trigger token the request is recorded but nothing reaches the target system.
      return recordReceipt({
        ...base,
        status: "staging_simulated",
        detail: "The trigger token is not bound in this environment, so this receipt is simulated. The variables show exactly what would fire.",
        url: null,
      });
    }

    const pipeline = await triggerPipeline(project, ref, token, vars);
    return recordReceipt({
      ...base,
      status: "triggered",
      detail: `Pipeline #${pipeline.id} queued (${pipeline.status}) on ${project}@${ref}.`,
      url: pipeline.web_url,
    });
  });
}
