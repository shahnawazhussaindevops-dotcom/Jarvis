import { errorMessage } from "../sanitizer";
import { scrub } from "../rag/sanitizer";
import { runAura } from "../aura/engine";
import type { AuraAgent, TokenUsage, TraceStep } from "../aura/types";
import { record } from "./audit";
import { followUpFor, getCapability, matchCapabilities, type Capability, type Identity } from "./capabilities";
import type { GatewayMessage } from "./modelGateway";
import { routeTurn, type Path } from "./router";
import { activePending, closePending, openPending, pendingById, type Pending } from "./state";
import { verifyOutcome, type Verdict } from "./verifier";

/**
 * The Jarvis brain. One entry point for the web chat and the Slack bot. Every turn is routed to the knowledge path,
 * the request path, or both. Writes never run without a preview and an explicit confirm.
 *
 * Knowledge turns run through Aura, the reasoning layer: deterministic specialist agents gather and distil
 * facts, then one synthesis call writes the answer. The trace it returns is safe to show a user.
 */

export interface BrainTurn {
  message: string;
  history: GatewayMessage[];
  who: Identity;
  threadKey: string;
  /** Demo sessions get the seed knowledge only. No internal reads, no environment grounding, no action. */
  offlineOnly: boolean;
}

export interface BrainReply {
  reply: string;
  path: Path;
  mode: "live" | "offline" | "action";
  trace?: TraceStep[];
  agents?: AuraAgent[];
  tokens?: TokenUsage;
  skillIds?: string[];
  thinkingBudget?: number;
  latencyMs?: number;
}

const CONFIRM_RX = /^\s*(confirm|cancel)\s+([A-Za-z0-9]{6})\s*$/i;

function nonEmpty(fields: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(fields).filter(([, value]) => value !== "" && value !== undefined && value !== null));
}

function previewReply(pending: Pending, text: string): BrainReply {
  return {
    reply: `${text}\n\nReply \`confirm ${pending.id}\` to run it, or \`cancel ${pending.id}\` to drop it.`,
    path: "request",
    mode: "action",
  };
}

async function startRequest(turn: BrainTurn, message: string): Promise<BrainReply> {
  const candidates = matchCapabilities(message);
  if (candidates.length === 0) {
    record({ kind: "capability_gap", actor: turn.who.email, detail: message.slice(0, 500) });
    return {
      reply: "I don't have a governed workflow for that yet. I've logged the request for the platform team. Tell me what you're trying to achieve, and I'll point to the closest one I can run.",
      path: "request",
      mode: "action",
    };
  }
  const capability = candidates[0];
  const fields = capability.extract(message, turn.who);
  return advance(turn, capability, null, fields);
}

/** Parses the fields. Asks a follow-up when something is missing, otherwise previews, or runs a read immediately. */
async function advance(turn: BrainTurn, capability: Capability, existing: Pending | null, fields: Record<string, unknown>): Promise<BrainReply> {
  let parsed: unknown;
  try {
    parsed = capability.parse(fields);
  } catch (err) {
    const pending = existing ?? openPending(turn.who, turn.threadKey, capability.id, fields);
    pending.fields = fields;
    pending.stage = "collecting";
    return { reply: `${followUpFor(err)} Reply with that detail and I'll continue.`, path: "request", mode: "action" };
  }

  if (!capability.mutating) {
    const outcome = await capability.execute(parsed, turn.who, false);
    const verdict = await verifyOutcome(capability.id, outcome);
    record({ kind: "execution", actor: turn.who.email, capabilityId: capability.id, capabilityVersion: capability.version, status: outcome.status, verification: verdict.state, detail: outcome.detail, url: outcome.url });
    if (existing) closePending(existing.id);
    return { reply: outcome.detail, path: "request", mode: "action" };
  }

  const pending = existing ?? openPending(turn.who, turn.threadKey, capability.id, fields);
  pending.fields = fields;
  pending.parsed = parsed;
  pending.stage = "previewed";
  const summary = await previewFor(capability, parsed, turn);
  record({ kind: "preview", actor: turn.who.email, capabilityId: capability.id, capabilityVersion: capability.version, detail: summary });
  return previewReply(pending, summary);
}

async function previewFor(capability: Capability, parsed: unknown, turn: BrainTurn): Promise<string> {
  try {
    return await capability.preview(parsed, turn.who);
  } catch (err) {
    return `This action could not be previewed (${errorMessage(err)}).`;
  }
}

async function continueRequest(turn: BrainTurn, pending: Pending, message: string): Promise<BrainReply> {
  const capability = getCapability(pending.capabilityId);
  if (!capability) {
    closePending(pending.id);
    return { reply: "That action is no longer available. Start it again.", path: "request", mode: "action" };
  }
  const merged = { ...pending.fields, ...nonEmpty(capability.extract(message, turn.who)) };
  return advance(turn, capability, pending, merged);
}

async function confirmRequest(turn: BrainTurn, id: string): Promise<BrainReply> {
  const pending = pendingById(turn.who, id);
  if (!pending) {
    return { reply: "That action has expired or isn't yours. Start it again.", path: "request", mode: "action" };
  }
  if (pending.stage !== "previewed") {
    return { reply: "That action isn't ready yet. Tell me the missing detail first.", path: "request", mode: "action" };
  }
  const capability = getCapability(pending.capabilityId);
  if (!capability) {
    closePending(pending.id);
    return { reply: "That action is no longer available. Start it again.", path: "request", mode: "action" };
  }

  let outcome;
  let verdict: Verdict;
  try {
    outcome = await capability.execute(pending.parsed, turn.who, false);
    verdict = await verifyOutcome(capability.id, outcome);
  } catch (err) {
    const detail = scrub(errorMessage(err));
    record({ kind: "execution", actor: turn.who.email, capabilityId: capability.id, capabilityVersion: capability.version, status: "failed", verification: "FAILED", detail });
    closePending(pending.id);
    return { reply: `That did not run. ${detail}`, path: "request", mode: "action" };
  }

  record({ kind: "execution", actor: turn.who.email, capabilityId: capability.id, capabilityVersion: capability.version, status: outcome.status, verification: verdict.state, detail: outcome.detail, url: outcome.url });
  closePending(pending.id);
  const link = outcome.url ? `\n${outcome.url}` : "";
  return { reply: `${outcome.detail}\nStatus: ${outcome.status}. Verification: ${verdict.state.toLowerCase().replace("_", " ")}. ${verdict.note}${link}`, path: "request", mode: "action" };
}

function cancelRequest(turn: BrainTurn, id: string): BrainReply {
  const pending = pendingById(turn.who, id);
  if (!pending) return { reply: "There is nothing with that id to cancel.", path: "request", mode: "action" };
  record({ kind: "cancelled", actor: turn.who.email, capabilityId: pending.capabilityId, detail: `Cancelled ${pending.id}` });
  closePending(pending.id);
  return { reply: "Cancelled. Nothing was changed.", path: "request", mode: "action" };
}

/** Runs the Aura team for one knowledge turn and keeps its trace for the interface. */
async function knowledgeAnswer(turn: BrainTurn, message: string): Promise<BrainReply> {
  const aura = await runAura({ message, history: turn.history, offlineOnly: turn.offlineOnly });
  record({
    kind: "knowledge",
    actor: turn.who.email,
    detail: `${aura.skillIds.length} playbooks, ${aura.tokens.total} tokens, ${aura.agents.length} agents, ${aura.trace.length} steps`,
  });
  return {
    reply: aura.reply,
    path: aura.path,
    mode: aura.mode,
    trace: aura.trace,
    agents: aura.agents,
    tokens: aura.tokens,
    skillIds: aura.skillIds,
    thinkingBudget: aura.thinkingBudget,
    latencyMs: aura.latencyMs,
  };
}

export async function handleTurn(turn: BrainTurn): Promise<BrainReply> {
  const message = scrub(turn.message).trim();

  const control = message.match(CONFIRM_RX);
  if (control) {
    return control[1].toLowerCase() === "confirm" ? confirmRequest(turn, control[2]) : cancelRequest(turn, control[2]);
  }

  const route = routeTurn(message);
  const open = activePending(turn.who, turn.threadKey);
  if (open && open.stage === "collecting" && matchCapabilities(message).every((capability) => capability.id === open.capabilityId)) {
    return continueRequest(turn, open, message);
  }

  if (route.path === "knowledge") return knowledgeAnswer(turn, message);

  if (turn.offlineOnly) {
    const explain = await knowledgeAnswer(turn, message);
    return { reply: `${explain.reply}\n\nActions are available after company sign-in.`, path: "knowledge", mode: explain.mode };
  }

  const action = await startRequest(turn, message);
  if (route.path === "request") return action;

  const explain = await knowledgeAnswer(turn, message);
  return {
    reply: `${action.reply}\n\n${explain.reply}`,
    path: "hybrid_onboarding",
    mode: action.mode === "action" ? "action" : explain.mode,
    trace: explain.trace,
    agents: explain.agents,
    tokens: explain.tokens,
    skillIds: explain.skillIds,
    thinkingBudget: explain.thinkingBudget,
    latencyMs: explain.latencyMs,
  };
}
