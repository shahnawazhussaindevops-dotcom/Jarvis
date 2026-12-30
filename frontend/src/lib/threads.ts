import type { ChatMessage, ChatThread } from "./types";

/**
 * Chat sessions live in this browser's localStorage. Nothing is sent to the server for storage.
 * The list is capped so a long-lived browser cannot grow the key without limit.
 */

const KEY = "jarvis_threads_v1";
const MAX_THREADS = 40;

export function loadThreads(): ChatThread[] {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as ChatThread[];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

export function saveThreads(threads: ChatThread[]): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(threads.slice(0, MAX_THREADS)));
  } catch {
    // Quota or privacy mode. The session still works in memory.
  }
}

export function titleFrom(message: string): string {
  const clean = message.replace(/\s+/g, " ").trim();
  return clean.length > 56 ? `${clean.slice(0, 55)}…` : clean || "New chat";
}

export function newId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export function newMessage(role: ChatMessage["role"], content: string, extra: Partial<ChatMessage> = {}): ChatMessage {
  return { id: newId(), role, content, ...extra };
}
