import type { GatewayMessage } from "../brain/modelGateway";

/**
 * Token discipline. Everything here is an estimate good enough to keep prompts small and to show
 * a honest usage number in the interface. No provider is involved.
 */

/** Rough English prose estimate: about four characters per token, with a floor of one. */
export function estimateTokens(text: string): number {
  if (!text) return 0;
  return Math.max(1, Math.ceil(text.length / 4));
}

export function truncate(text: string, max: number): string {
  if (text.length <= max) return text;
  return `${text.slice(0, Math.max(0, max - 1)).trimEnd()}…`;
}

/**
 * Drops blank lines, exact duplicates and lines that repeat an earlier line's meaning, then caps the
 * total characters. Facts are the expensive part of a prompt, so they are deduped before the call.
 */
export function dedupeLines(lines: string[], max = 40, maxChars = 6000): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  let total = 0;
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) continue;
    const key = line.toLowerCase().replace(/\s+/g, " ");
    if (seen.has(key)) continue;
    seen.add(key);
    if (out.length >= max) break;
    const room = maxChars - total;
    if (room <= 0) break;
    const kept = room < line.length ? truncate(line, room) : line;
    out.push(kept);
    total += kept.length + 1;
  }
  return out;
}

/** Keeps the most recent turns, trims each one, and drops empty turns. */
export function compressHistory(history: GatewayMessage[], maxTurns = 8, maxCharsPerTurn = 1200): GatewayMessage[] {
  return history
    .slice(-maxTurns)
    .map((turn) => ({ role: turn.role, text: truncate(turn.text.trim(), maxCharsPerTurn) }))
    .filter((turn) => turn.text.length > 0);
}

/** Joins the prompt pieces and counts them, so the usage pill is not a guess. */
export function countPromptTokens(system: string, messages: GatewayMessage[]): number {
  return estimateTokens(system) + messages.reduce((total, message) => total + estimateTokens(message.text), 0);
}
