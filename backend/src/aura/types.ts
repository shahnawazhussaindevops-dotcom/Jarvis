import type { Path } from "../brain/router";

/**
 * Aura: the reasoning layer. It is a small team of deterministic specialist agents that gather and
 * distil facts, plus one synthesis call that writes the answer. The trace is safe to show a user:
 * it contains no provider, connector or playbook-internal names.
 */

export type TraceStatus = "pending" | "running" | "done" | "skipped" | "failed";

export interface TraceStep {
  id: string;
  label: string;
  detail?: string;
  status: TraceStatus;
  ms?: number;
}

export interface AuraAgent {
  id: string;
  label: string;
  detail?: string;
}

export interface TokenUsage {
  prompt: number;
  completion: number;
  total: number;
}

export interface AuraResult {
  reply: string;
  mode: "live" | "offline";
  path: Path;
  trace: TraceStep[];
  agents: AuraAgent[];
  tokens: TokenUsage;
  skillIds: string[];
  thinkingBudget: number;
  latencyMs: number;
}
