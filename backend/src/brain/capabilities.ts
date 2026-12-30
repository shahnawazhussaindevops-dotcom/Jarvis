import { HttpError } from "../http";
import { owners, roster } from "../workflows/oncall.service";
import { parseAccess, submitAccess, type AccessInput } from "../workflows/access.service";
import { parseRetry, parseScaffold, scaffoldRepo, triggerPreprod, type ScaffoldInput } from "../workflows/gitlabCi.service";
import { parseTicket, createTicket } from "../workflows/jira.service";
import { parseCcb, raiseCcb } from "../workflows/ccb.service";
import { errorMessage } from "../sanitizer";
import { teamGuidance } from "./knowledge";

/**
 * Capability registry. Every governed action Jarvis can take is listed here, with its schema, its trigger
 * phrases, and the existing workflow service it wraps. Nothing outside this registry can change a system.
 *
 * Writes never run from a single message: the brain previews first, then runs only after an explicit confirm.
 */

export interface Identity {
  email: string;
  name: string;
  source: string;
}

export interface Outcome {
  status: string;
  detail: string;
  url?: string | null;
}

export interface Capability {
  id: string;
  version: string;
  ownerTeam: string;
  description: string;
  triggers: RegExp[];
  /** A message that matches this is never routed to the capability, even if a trigger matches. */
  exclude?: RegExp;
  mutating: boolean;
  dryRunSupported: boolean;
  /** Pulls likely fields out of the message. Missing fields are left out. */
  extract(message: string, who: Identity): Record<string, unknown>;
  /** Validates the fields with the same rules the web forms use. Throws HttpError with a readable message. */
  parse(fields: Record<string, unknown>): unknown;
  /** A plain-language summary of what will happen. Never calls a write endpoint except a dry run. */
  preview(parsed: unknown, who: Identity): Promise<string>;
  execute(parsed: unknown, who: Identity, dryRun: boolean): Promise<Outcome>;
}

const EMAIL_RX = /[\w.+-]+@[\w-]+\.[\w.-]+/i;
const JIRA_RX = /\b(SERVER|DEVOPS|SREN|INFRA|SRE|NOC)-\d{1,8}\b/i;
const PATH_RX = /\b([a-z0-9_.-]+(?:\/[a-z0-9_.-]+)+)\b/i;
const ROLE_RX = /\b(developer|maintainer|reporter|guest)\b/i;
const PREPROD_RX = /\bpre-?prod(?:uction)?\b|\bstaging\b/i;
const PROD_RX = /\bprod(?:uction)?\b/i;
const SIGNOZ_RX = /\bsignoz\b/i;
const SIGNOZ_ROLE_RX = /\b(viewer|editor|admin)\b/i;
const ACCOUNT_RX = /\b(\d{12})\b/;
const DURATION_RX = /\b(\d{1,2})\s*(?:h|hr|hrs|hour|hours)\b/i;
const AWS_SETS = ["ReadOnlyAccess", "PowerUserPreprod", "EksDeveloperView", "S3LogReader"] as const;
const BUNDLE_RX = /\bbundle\b|\bday[- ]?1 access\b|\/day1-access\b/i;

function emailOf(message: string, who: Identity): string {
  return message.match(EMAIL_RX)?.[0] ?? who.email;
}

function jiraOf(message: string): string {
  return (message.match(JIRA_RX)?.[0] ?? "").toUpperCase();
}

/** A group or project path. Accepts "group/project" or a bare name after "group" or "project" or "repo". */
function pathOf(message: string): string {
  const slashed = message.match(PATH_RX)?.[1];
  if (slashed) return slashed;
  return message.match(/\b(?:group|project|repo|repository)\s+([a-z0-9_.-]{2,80})\b/i)?.[1] ?? "";
}

/** The team named after the word "team", for example "team Juno Backend". Empty when none is named. */
function teamOf(message: string): string {
  const match = message.match(/\bteam\s+([A-Za-z][A-Za-z0-9 _-]{1,58}?)(?=\s+(?:as|under|with|for|jira|role|on|in|to)\b|[.,;]|\s*$)/i);
  return match?.[1].trim() ?? "";
}

function usernameOf(email: string): string {
  return email.split("@")[0].replace(/[^a-z0-9._-]/gi, "").slice(0, 60);
}

/** Every group or project path in the message, without URLs, de-duplicated in order. */
function pathsOf(message: string): string[] {
  const stripped = message.replace(/https?:\/\/\S+/gi, " ");
  const found = Array.from(stripped.matchAll(new RegExp(PATH_RX.source, "gi")), (match) => match[1]);
  return [...new Set(found)];
}

/** A SigNoz, GitLab or AWS access request. Every access provider goes through the same preview and confirm path. */
interface AccessSpec {
  id: string;
  version: string;
  description: string;
  triggers: RegExp[];
  exclude?: RegExp;
  extract(message: string, who: Identity): Record<string, unknown>;
  label(input: AccessInput): string;
}

function accessCapability(spec: AccessSpec): Capability {
  return {
    id: spec.id,
    version: spec.version,
    ownerTeam: "Tech Infra",
    description: spec.description,
    triggers: spec.triggers,
    exclude: spec.exclude,
    mutating: true,
    dryRunSupported: true,
    extract: spec.extract,
    parse(fields) {
      return parseAccess({ ...fields, confirmed: true, dryRun: true });
    },
    async preview(parsed, who) {
      const input = parsed as AccessInput;
      const receipt = await submitAccess({ ...input, dryRun: true }, who.email);
      return `${spec.label(input)}. ${receipt.detail}`;
    },
    async execute(parsed, who, dryRun) {
      const receipt = await submitAccess({ ...(parsed as AccessInput), dryRun }, who.email);
      return { status: receipt.status, detail: receipt.detail, url: receipt.url };
    },
  };
}

function describeAccess(input: AccessInput): string {
  if (input.provider === "gitlab") return `GitLab ${input.role} on ${input.target}`;
  if (input.provider === "signoz") return `SigNoz ${input.role} for team ${input.target}`;
  return `AWS ${input.permissionSet} in account ${input.accountId} for ${input.durationHours} hour(s)`;
}

const gitlabAccess = accessCapability({
  id: "access.gitlab.grant",
  version: "1.2.0",
  description: "Grant a GitLab group or project role through the access pipeline. Dry run is the preview.",
  triggers: [/\b(give|grant|provision|add|get)\b.*\b(access|permission|membership)\b/i, /\/gitlab-access\b/i],
  exclude: new RegExp(`${SIGNOZ_RX.source}|\\baws\\b|${BUNDLE_RX.source}`, "i"),
  extract(message, who) {
    const email = emailOf(message, who);
    return {
      provider: "gitlab",
      email,
      username: usernameOf(email),
      target: pathOf(message),
      role: message.match(ROLE_RX)?.[1].toLowerCase() ?? "developer",
      jiraKey: jiraOf(message),
      justification: message.slice(0, 480),
    };
  },
  label: (input) => `Access to ${input.target} as ${input.role}`,
});

const signozAccess = accessCapability({
  id: "access.signoz.grant",
  version: "1.0.0",
  description: "Grant a SigNoz team role through the access pipeline. Dry run is the preview.",
  triggers: [/\b(give|grant|provision|add|get)\b.*\bsignoz\b/i, /\/signoz-access\b/i],
  extract(message, who) {
    const email = emailOf(message, who);
    return {
      provider: "signoz",
      email,
      username: usernameOf(email),
      target: teamOf(message),
      role: message.match(SIGNOZ_ROLE_RX)?.[1].toLowerCase() ?? "viewer",
      jiraKey: jiraOf(message),
      justification: message.slice(0, 480),
    };
  },
  label: (input) => `SigNoz ${input.role} for team ${input.target}`,
});

const awsAccess = accessCapability({
  id: "access.aws.grant",
  version: "1.0.0",
  description: "Grant a time-boxed AWS permission set in one account through the access pipeline. Needs a Jira key and a justification.",
  triggers: [/\b(give|grant|provision|add|get)\b.*\baws\b/i, /\/aws-access\b/i],
  extract(message, who) {
    const email = emailOf(message, who);
    const set = AWS_SETS.find((name) => new RegExp(`\\b${name}\\b`, "i").test(message));
    const hours = message.match(DURATION_RX)?.[1];
    return {
      provider: "aws",
      email,
      username: usernameOf(email),
      accountId: message.match(ACCOUNT_RX)?.[1],
      permissionSet: set,
      durationHours: hours ? Number(hours) : undefined,
      jiraKey: jiraOf(message),
      justification: message.slice(0, 480),
    };
  },
  label: (input) => `AWS ${input.permissionSet} in account ${input.accountId} for ${input.durationHours} hour(s)`,
});

export const CAPABILITIES: Capability[] = [
  {
    id: "onboarding.newcomer.bundle",
    version: "1.0.0",
    ownerTeam: "Tech Infra",
    description: "Day-1 access bundle: GitLab developer roles on named projects, plus an optional SigNoz team role. Each item is a dry run first, and nothing runs until confirmed.",
    triggers: [BUNDLE_RX],
    mutating: true,
    dryRunSupported: true,
    extract(message, who) {
      const email = emailOf(message, who);
      return {
        email,
        username: usernameOf(email),
        gitlabTargets: pathsOf(message),
        signozTeam: SIGNOZ_RX.test(message) ? teamOf(message) : "",
        signozRole: message.match(SIGNOZ_ROLE_RX)?.[1].toLowerCase() ?? "viewer",
        justification: message.slice(0, 480),
      };
    },
    parse(fields) {
      const email = String(fields.email ?? "");
      const username = String(fields.username ?? usernameOf(email));
      const justification = String(fields.justification ?? "");
      const targets = Array.isArray(fields.gitlabTargets) ? (fields.gitlabTargets as string[]) : [];
      const items: AccessInput[] = targets.map((target) =>
        parseAccess({ provider: "gitlab", email, username, target, role: "developer", justification, confirmed: true, dryRun: true })
      );
      if (fields.signozTeam) {
        items.push(parseAccess({ provider: "signoz", email, username, target: fields.signozTeam, role: fields.signozRole ?? "viewer", justification, confirmed: true, dryRun: true }));
      }
      if (items.length === 0) {
        throw new HttpError(400, "Name the GitLab projects as group/project, or the SigNoz team, for this bundle.", "validation");
      }
      return { email, items };
    },
    async preview(parsed, who) {
      const bundle = parsed as { email: string; items: AccessInput[] };
      const lines: string[] = [];
      for (const item of bundle.items) {
        const receipt = await submitAccess({ ...item, dryRun: true }, who.email);
        lines.push(`- ${describeAccess(item)}: ${receipt.status}`);
      }
      return `Day-1 access bundle for ${bundle.email}, ${bundle.items.length} item(s):\n${lines.join("\n")}\nNothing has changed yet.`;
    },
    async execute(parsed, who, dryRun) {
      const bundle = parsed as { email: string; items: AccessInput[] };
      const results: { status: string; line: string }[] = [];
      for (const item of bundle.items) {
        try {
          const receipt = await submitAccess({ ...item, dryRun }, who.email);
          // The receipt detail is repeated only when it says something the status does not, such as a failure reason.
          const note = receipt.status === "staging_simulated" ? "" : ` ${receipt.detail}`;
          results.push({ status: receipt.status, line: `- ${describeAccess(item)}: ${receipt.status}.${note}` });
        } catch (err) {
          results.push({ status: "failed", line: `- ${describeAccess(item)}: failed. ${errorMessage(err)}` });
        }
      }
      const statuses = new Set(results.map((result) => result.status));
      const status = statuses.has("failed") ? "partial" : statuses.size === 1 ? [...statuses][0] : "partial";
      return { status, detail: `Day-1 bundle for ${bundle.email}:\n${results.map((result) => result.line).join("\n")}`, url: null };
    },
  },
  gitlabAccess,
  signozAccess,
  awsAccess,
  {
    id: "cicd.gitlab.pipeline_preprod",
    version: "1.3.0",
    ownerTeam: "DevOps",
    description: "Retry the latest preprod pipeline, or start one on a branch, with a DevOps Jira key. Production is locked.",
    triggers: [/\b(retry|restart|rerun|re-run|trigger|run|start)\b.*\bpipeline\b/i, /\/gitlab-pipeline\b/i],
    mutating: true,
    dryRunSupported: false,
    extract(message) {
      return {
        projectPath: pathOf(message),
        mode: "latest",
        ref: "",
        env: PROD_RX.test(message) && !PREPROD_RX.test(message) ? "production" : "preprod",
        jiraKey: jiraOf(message),
      };
    },
    parse(fields) {
      return parseRetry({ ...fields, confirmed: true });
    },
    async preview(parsed) {
      const input = parsed as ReturnType<typeof parseRetry>;
      return `Retry the latest preprod pipeline for ${input.projectPath} under ${input.jiraKey}. This runs live and cannot be dry-run.`;
    },
    async execute(parsed, who) {
      const receipt = await triggerPreprod(parsed as ReturnType<typeof parseRetry>, who.email);
      return { status: receipt.status, detail: receipt.detail, url: receipt.url };
    },
  },
  {
    id: "cicd.gitlab.repo_create",
    version: "1.0.0",
    ownerTeam: "DevOps",
    description: "Create a private GitLab repository with a starter pipeline and a preprod branch. Production is never wired.",
    triggers: [/\b(create|scaffold|provision|make)\b.*\b(repo|repository|gitlab project)\b/i, /\/gitlab-create\b/i],
    mutating: true,
    dryRunSupported: false,
    extract(message) {
      const path = pathOf(message);
      const slash = path.lastIndexOf("/");
      return {
        group: slash > 0 ? path.slice(0, slash) : "",
        service: slash > 0 ? path.slice(slash + 1) : "",
        team: teamOf(message),
        jiraKey: jiraOf(message),
      };
    },
    parse(fields) {
      return parseScaffold({ ...fields, confirmed: true });
    },
    async preview(parsed) {
      const input = parsed as ScaffoldInput;
      return `Create a private repository ${input.group}/${input.service} for ${input.team} with a starter pipeline and a preprod branch, under ${input.jiraKey}. This runs live and cannot be dry-run.`;
    },
    async execute(parsed, who) {
      const receipt = await scaffoldRepo(parsed as ScaffoldInput, who.email);
      return { status: receipt.status, detail: receipt.detail, url: receipt.url };
    },
  },
  {
    id: "jira.tech_infra.create",
    version: "1.1.0",
    ownerTeam: "Tech Infra",
    description: "Create a SERVER Jira task in Tech Infra with the Jarvis label.",
    triggers: [/\b(create|raise|open|file|log)\b.*\b(jira|ticket|task)\b/i],
    mutating: true,
    dryRunSupported: false,
    extract(message) {
      const summary = message.replace(/^[\s\S]*?\b(?:jira|ticket|task)\b[:\s-]*/i, "").slice(0, 180).trim() || message.slice(0, 180);
      return { summary, team: "DevOps", priority: "Medium", description: message.slice(0, 3900) };
    },
    parse(fields) {
      return parseTicket({ ...fields, confirmed: true });
    },
    async preview(parsed) {
      return `Create a Tech Infra task: "${(parsed as { summary: string }).summary}".`;
    },
    async execute(parsed, who) {
      const receipt = await createTicket({ ...(parsed as ReturnType<typeof parseTicket>), confirmed: true }, who.email);
      return { status: receipt.status, detail: receipt.detail, url: receipt.url };
    },
  },
  {
    id: "change.checkpoint.ccb_create",
    version: "1.4.0",
    ownerTeam: "SRE / Change Management",
    description: "Raise a Checkpoint change request. Jarvis never approves on anyone's behalf.",
    triggers: [/\b(raise|create|open|file|submit)\b.*\b(ccb|change request|change window)\b/i, /\/ccb\s+(new|create|raise)\b/i],
    mutating: true,
    dryRunSupported: false,
    extract(message, who) {
      return { title: message.slice(0, 120), environment: PROD_RX.test(message) ? "Production" : "Preprod", risk: "Medium", team: "DevOps", approver: who.email, systemOwner: who.email, jiraKey: jiraOf(message), description: message.slice(0, 3900) };
    },
    parse(fields) {
      return parseCcb({ ...fields, confirmed: true });
    },
    async preview(parsed) {
      const input = parsed as ReturnType<typeof parseCcb>;
      const headline = `Raise a ${input.environment} change request "${input.title}" for ${input.windowAt} to ${input.windowEndAt}.`;
      // Suggestions come from the change history. Jarvis never approves, and a missing history is simply not mentioned.
      const guidance = await teamGuidance(input.team).catch(() => null);
      if (!guidance) return headline;
      const approvers = guidance.approvers.slice(0, 3).join(", ") || "none recorded";
      const rollback = guidance.rollbacks[0] ? ` Rollback plan on record: ${guidance.rollbacks[0]}` : "";
      return `${headline} Suggested approvers for ${input.team} (from recent changes, for the approver to decide): ${approvers}.${rollback}`;
    },
    async execute(parsed, who) {
      const receipt = await raiseCcb({ ...(parsed as ReturnType<typeof parseCcb>), confirmed: true }, who.email);
      return { status: receipt.status, detail: receipt.detail, url: receipt.url };
    },
  },
  {
    id: "ops.oncall.lookup",
    version: "1.2.0",
    ownerTeam: "NOC",
    description: "Read who is on call, and who owns a service. Read-only; no confirmation needed.",
    triggers: [/\b(on-?call|roster|shift|who is on|who owns|owner of|service owner)\b/i, /\/(on-call|oncall-roaster-\w+)\b/i],
    mutating: false,
    dryRunSupported: false,
    extract(message) {
      return { query: pathOf(message) || (message.match(/\bowner(?:s)? of\s+([a-z0-9_.-]{2,80})/i)?.[1] ?? "") };
    },
    parse(fields) {
      return { query: String(fields.query ?? "") };
    },
    async preview() {
      return "Read the roster and service catalog.";
    },
    async execute(parsed) {
      const query = (parsed as { query: string }).query;
      const [shifts, catalog] = await Promise.all([roster(), owners(query)]);
      const lines: string[] = [];
      for (const group of shifts.groups) lines.push(`${group.name}: ${group.entries.slice(0, 6).join("; ")}`);
      if (!shifts.configured) lines.push(shifts.note);
      if (catalog.configured) lines.push(`${catalog.total} service record${catalog.total === 1 ? "" : "s"} matched.`);
      return { status: "read", detail: lines.join("\n") || "No data found." };
    },
  },
];

export function getCapability(id: string): Capability | undefined {
  return CAPABILITIES.find((capability) => capability.id === id);
}

/**
 * Capabilities whose trigger phrases match the message, in registry order. The bundle and provider-specific
 * grants are listed before the generic GitLab grant, and the GitLab grant excludes their words.
 */
export function matchCapabilities(message: string): Capability[] {
  return CAPABILITIES.filter(
    (capability) => capability.triggers.some((rx) => rx.test(message)) && !(capability.exclude && capability.exclude.test(message))
  );
}

/** Turns a validation failure into a short, plain follow-up question. */
export function followUpFor(err: unknown): string {
  if (err instanceof HttpError) return err.message;
  return `I need one more detail: ${errorMessage(err)}`;
}
