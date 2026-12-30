import type { DocType } from "../rag/types";

/**
 * Seed corpus: onboarding and release governance. Always indexed, including for demo sessions.
 * Keep it factual and short. Anything time-sensitive belongs in the source-of-truth files, not here.
 */

export interface SeedDoc {
  source: string;
  docType: DocType;
  markdown: string;
}

export const SEED_DOCS: SeedDoc[] = [
  {
    source: "Onboarding guide",
    docType: "onboarding",
    markdown: `# Day one at Lenskart
## Verticals
The engineering verticals are POS, Juno, Nexs, SCM, Multiverse and Owndays. Each vertical owns its services, its on-call roster and its log table.

## Environments and the release path
Work moves from development to preprod, then to production. Preprod pipelines need a DevOps Jira key (SERVER, DEVOPS, SREN, INFRA, SRE or NOC). Production releases need an approved Checkpoint change request with a time window of at most 24 hours, a rollback plan, and T-30 minute notices to DataOps, DevOps and Tech Uptime. Production pipelines are locked in chat; raise a change request instead.

## Getting access
Ask Jarvis for GitLab, SigNoz or AWS access. Every request opens a SERVER ticket, runs as a dry run first, and returns a receipt. Access is granted for a limited time and is recorded.

## Logs and dashboards
Logs live in per-vertical ClickHouse tables. Keep log queries inside a short time window with a row limit. Dashboards show golden signals: traffic, errors, latency and saturation.

## Who to ask
Owners come from the service catalog. On-call shifts come from the roster. Ask Jarvis who is on call, or who owns a service.`,
  },
  {
    source: "Incident triage playbook",
    docType: "runbook",
    markdown: `# Triage
## First five minutes
Confirm whether request volume fell first, because a low denominator makes error percentages noisy. Compare the onset time with recent deployments and approved change windows.

## Separate client errors from outages
A 4xx response, including 401, 404 and 428, is a client or authentication problem, not a 5xx outage. Check the issuer, the token and the client before scaling anything.

## Mitigate, then fix
Name one immediate mitigation, such as rollback, a feature flag or a pool change, and one permanent fix. Do not list many equal options.`,
  },
];
