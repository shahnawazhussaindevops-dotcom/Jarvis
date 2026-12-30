// Shapes returned by the backend. Kept in one place so pages and components agree.

export interface SessionUser {
  email: string;
  name: string;
  source: "google" | "dev" | "demo";
  exp: number;
}

export type IntegrationMode = "rest" | "mcp" | "unconfigured";
export type IntegrationCategory = "observability" | "infrastructure" | "code";

export interface AdapterStatus {
  id: string;
  name: string;
  category: IntegrationCategory;
  mode: IntegrationMode;
  readOnly: true;
  configured: boolean;
  ok: boolean | null;
  message: string;
  checkedAt: string;
  tools: string[];
}

export interface HealthResponse {
  ok: boolean;
  service: string;
  version: string;
  appEnv: string;
  devLogin: boolean;
  uptimeSec: number;
  integrations: { id: string; name: string; mode: IntegrationMode }[];
}

export interface AuthConfig {
  devLogin: boolean;
  demoLogin: boolean;
  google: boolean;
  allowedDomains: string[];
}

export type HandoffKind = "access" | "jira" | "pipeline" | "oncall" | "ccb" | "mcp";

export interface Handoff {
  kind: HandoffKind;
  label: string;
  href: string;
  reason: string;
}

export interface CheckedIntegration {
  id: string;
  name: string;
  ok: boolean | null;
  message: string;
}

export type AuraTraceStatus = "pending" | "running" | "done" | "skipped" | "failed";

export interface AuraTraceStep {
  id: string;
  label: string;
  detail?: string;
  status: AuraTraceStatus;
  ms?: number;
}

export interface AuraAgent {
  id: string;
  label: string;
  detail?: string;
}

export interface AuraTokenUsage {
  prompt: number;
  completion: number;
  total: number;
}

export interface ChatResponse {
  reply: string;
  mode?: "live" | "offline";
  model?: string;
  latencyMs: number;
  handoffs: Handoff[];
  checked: CheckedIntegration[];
  skills: string[];
  thinkingBudget: number;
  trace?: AuraTraceStep[];
  agents?: AuraAgent[];
  tokens?: AuraTokenUsage | null;
}

export type ReceiptStatus =
  | "triggered"
  | "created"
  | "retried"
  | "dry_run"
  | "staging_simulated"
  | "blocked"
  | "failed";

export interface Receipt {
  id: string;
  kind: "access" | "jira" | "pipeline" | "scaffold" | "ccb";
  status: ReceiptStatus;
  title: string;
  detail: string;
  url: string | null;
  variables: Record<string, string>;
  actor: string;
  createdAt: string;
}

export interface IssueSummary {
  key: string;
  summary: string;
  status: string;
  priority: string;
  assignee: string;
  updated: string;
  url: string;
}

export interface RosterGroup {
  name: string;
  entries: string[];
}

export interface RosterResponse {
  configured: boolean;
  groups: RosterGroup[];
  note: string;
}

export type OwnerRecord = Record<string, string>;

export interface OwnersResponse {
  configured: boolean;
  records: OwnerRecord[];
  total: number;
  note: string;
}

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
}

export interface CcbListing {
  configured: boolean;
  ccbs: CcbRecord[];
  approvers: Record<string, string[]>;
  note: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  handoffs?: Handoff[];
  mode?: "live" | "offline";
  failed?: boolean;
  trace?: AuraTraceStep[];
  agents?: AuraAgent[];
  tokens?: AuraTokenUsage | null;
  skills?: string[];
  thinkingBudget?: number;
  latencyMs?: number;
}

export interface ChatThread {
  id: string;
  title: string;
  updatedAt: string;
  messages: ChatMessage[];
}
