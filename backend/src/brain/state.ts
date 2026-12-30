import { randomBytes } from "node:crypto";
import type { Identity } from "./capabilities";

/**
 * Pending actions. A request waits here until its fields are complete (collecting), then until the user
 * confirms the preview (previewed). A pending action belongs to one signed-in user and one thread, and it
 * expires after 15 minutes.
 */

export type Stage = "collecting" | "previewed";

export interface Pending {
  id: string;
  owner: string;
  threadKey: string;
  capabilityId: string;
  fields: Record<string, unknown>;
  parsed?: unknown;
  stage: Stage;
  expiresAt: number;
}

const TTL_MS = 15 * 60 * 1000;
const MAX_PENDING = 2000;
const store = new Map<string, Pending>();

function prune(now: number): void {
  for (const [id, item] of store) if (item.expiresAt <= now) store.delete(id);
  if (store.size > MAX_PENDING) {
    const oldest = [...store.values()].sort((a, b) => a.expiresAt - b.expiresAt).slice(0, store.size - MAX_PENDING);
    for (const item of oldest) store.delete(item.id);
  }
}

export function openPending(who: Identity, threadKey: string, capabilityId: string, fields: Record<string, unknown>, now = Date.now()): Pending {
  prune(now);
  const id = randomBytes(3).toString("hex").toUpperCase();
  const item: Pending = { id, owner: who.email, threadKey, capabilityId, fields, stage: "collecting", expiresAt: now + TTL_MS };
  store.set(id, item);
  return item;
}

/** The pending action for this user and thread that is still collecting or waiting for a confirm. */
export function activePending(who: Identity, threadKey: string, now = Date.now()): Pending | undefined {
  prune(now);
  return [...store.values()].find((item) => item.owner === who.email && item.threadKey === threadKey);
}

/** Looks up a pending action by id. Only its owner can see it. */
export function pendingById(who: Identity, id: string, now = Date.now()): Pending | undefined {
  prune(now);
  const item = store.get(id.toUpperCase());
  return item && item.owner === who.email ? item : undefined;
}

export function closePending(id: string): void {
  store.delete(id);
}

export function resetPending(): void {
  store.clear();
}
