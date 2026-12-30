import { errorMessage } from "../sanitizer";
import { gitlabGet } from "../mcp/adapters/gitlab.adapter";
import { getIssue } from "../mcp/adapters/jiraReadonly.adapter";
import type { Outcome } from "./capabilities";
import type { Verification } from "./audit";

/**
 * Verifies the actual state after an action. A 200 from a trigger call is never enough.
 * Where a read-only check exists it runs; otherwise the result is PENDING or NOT_CHECKED, and the reason is said.
 */

export interface Verdict {
  state: Verification;
  note: string;
}

const PIPELINE_URL = /^https?:\/\/[^/]+\/(.+?)\/-\/pipelines\/(\d+)/;
const JIRA_KEY = /\/browse\/([A-Z][A-Z0-9]+-\d+)/;
const GOOD_PIPELINE = ["created", "waiting_for_resource", "preparing", "pending", "running", "success"];
const BAD_PIPELINE = ["failed", "canceled", "skipped"];
const ACCESS_IDS = ["access.gitlab.grant", "access.signoz.grant", "access.aws.grant", "onboarding.newcomer.bundle"];

/** The project path from a GitLab web link, for example "group/project". Empty when the link is not usable. */
function projectPathOf(url: string | null | undefined): string {
  if (!url) return "";
  try {
    return new URL(url).pathname.replace(/^\/+|\/+$/g, "");
  } catch {
    return "";
  }
}

export async function verifyOutcome(capabilityId: string, outcome: Outcome): Promise<Verdict> {
  if (capabilityId === "ops.oncall.lookup") {
    return { state: "NOT_CHECKED", note: "Read-only lookup. Nothing changed." };
  }

  if (ACCESS_IDS.includes(capabilityId)) {
    if (outcome.status === "dry_run") return { state: "NOT_CHECKED", note: "Preview only. Nothing changed yet." };
    // A simulated receipt means no trigger token is bound here. Nothing reached the target system, so none of it is claimed.
    if (outcome.status === "staging_simulated") {
      return { state: "NOT_CHECKED", note: "Simulated in this environment. Nothing reached the target system." };
    }
    if (outcome.status === "partial" || outcome.status === "failed") {
      return { state: "FAILED", note: "At least one access item did not start. The list above shows which." };
    }
    return { state: "PENDING", note: "The access pipeline was started. Its result shows at the link." };
  }

  if (capabilityId === "cicd.gitlab.repo_create") {
    if (outcome.status === "failed") return { state: "FAILED", note: outcome.detail };
    const path = projectPathOf(outcome.url);
    if (!path) return { state: "NOT_CHECKED", note: "No project link was returned, so the repository is not read back." };
    try {
      const project = await gitlabGet<{ id: number; visibility?: string }>(`/projects/${encodeURIComponent(path)}`);
      if (project.visibility === "private") return { state: "VERIFIED", note: `Repository ${path} exists and is private.` };
      return { state: "FAILED", note: `Repository ${path} exists but is not private. Review it now.` };
    } catch (err) {
      return { state: "NOT_CHECKED", note: `The repository could not be read back (${errorMessage(err)}).` };
    }
  }

  if (capabilityId === "cicd.gitlab.pipeline_preprod") {
    const match = outcome.url?.match(PIPELINE_URL);
    if (!match) return { state: "PENDING", note: "Pipeline started. No link was returned, so its state is not checked." };
    try {
      const [, projectPath, id] = match;
      const pipeline = await gitlabGet<{ status: string }>(`/projects/${encodeURIComponent(projectPath)}/pipelines/${id}`);
      if (BAD_PIPELINE.includes(pipeline.status)) return { state: "FAILED", note: `The pipeline reports ${pipeline.status}.` };
      if (GOOD_PIPELINE.includes(pipeline.status)) return { state: "VERIFIED", note: `The pipeline reports ${pipeline.status}.` };
      return { state: "PENDING", note: `The pipeline reports ${pipeline.status}.` };
    } catch (err) {
      return { state: "NOT_CHECKED", note: `The pipeline state could not be read (${errorMessage(err)}).` };
    }
  }

  if (capabilityId === "jira.tech_infra.create") {
    const key = outcome.url?.match(JIRA_KEY)?.[1];
    if (!key) return { state: "NOT_CHECKED", note: "No ticket key was returned." };
    try {
      await getIssue(key);
      return { state: "VERIFIED", note: `Ticket ${key} exists and can be read.` };
    } catch (err) {
      return { state: "NOT_CHECKED", note: `The ticket could not be read back (${errorMessage(err)}).` };
    }
  }

  if (capabilityId === "change.checkpoint.ccb_create") {
    return { state: "PENDING", note: "The change request is recorded. Approvals are still pending in Checkpoint." };
  }

  return { state: "NOT_CHECKED", note: "No read-back check exists for this action." };
}
