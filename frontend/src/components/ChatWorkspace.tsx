"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { ArrowUp, History, Square } from "lucide-react";
import { api, errorText } from "@/lib/api";
import { loadThreads, newMessage, newId, saveThreads, titleFrom } from "@/lib/threads";
import type { ChatMessage, ChatResponse, ChatThread } from "@/lib/types";
import { ThreeLensMark } from "@/components/ThreeLensMark";
import BeamStage from "@/components/auth/BeamStage";
import { MarkdownRenderer } from "@/components/MarkdownRenderer";
import { HandoffCard } from "@/components/HandoffCard";
import { SessionDrawer } from "@/components/SessionDrawer";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Notice } from "@/components/ui";
import { AuraReasoning } from "@/components/AuraReasoning";

const MAX_CHARS = 4000;

/**
 * Ask Jarvis. One assistant, no model picker, no starter prompt cards.
 * Stop cancels the in-flight request. Sessions are kept in this browser only.
 */
export function ChatWorkspace() {
  const [threads, setThreads] = useState<ChatThread[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const composerRef = useRef<HTMLTextAreaElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  const active = useMemo(() => threads.find((t) => t.id === activeId) ?? null, [threads, activeId]);
  const messages = active?.messages ?? [];

  useEffect(() => {
    setThreads(loadThreads());
    setLoaded(true);
  }, []);

  useEffect(() => {
    if (loaded) saveThreads(threads);
  }, [threads, loaded]);

  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight, behavior: "smooth" });
  }, [messages.length, sending]);

  const openDrawer = useCallback(() => setDrawerOpen(true), []);
  const closeDrawer = useCallback(() => setDrawerOpen(false), []);

  // Ctrl/Cmd+K opens sessions. "/" focuses the composer unless the user is already typing.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setDrawerOpen((open) => !open);
        return;
      }
      const typing = event.target instanceof HTMLElement && ["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName);
      if (event.key === "/" && !typing && !drawerOpen) {
        event.preventDefault();
        composerRef.current?.focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [drawerOpen]);

  // The composer grows with its text up to a limit, then scrolls.
  useEffect(() => {
    const el = composerRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [draft]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const newChat = useCallback(() => {
    setActiveId(null);
    setDrawerOpen(false);
    setNotice(null);
    window.setTimeout(() => composerRef.current?.focus(), 40);
  }, []);

  const openThread = useCallback((id: string) => {
    setActiveId(id);
    setDrawerOpen(false);
    setNotice(null);
  }, []);

  const stop = () => {
    abortRef.current?.abort();
  };

  const send = async () => {
    const text = draft.trim();
    if (!text || sending) return;
    if (text.length > MAX_CHARS) {
      setNotice(`Keep questions under ${MAX_CHARS} characters.`);
      return;
    }

    const threadId = activeId ?? newId();
    const history = (threads.find((t) => t.id === threadId)?.messages ?? []).map((m) => ({ role: m.role, content: m.content }));
    const userMessage = newMessage("user", text);
    const isNew = !activeId;

    setThreads((current) => {
      const base = current.find((t) => t.id === threadId);
      const withUser: ChatThread = base
        ? { ...base, updatedAt: new Date().toISOString(), messages: [...base.messages, userMessage] }
        : { id: threadId, title: titleFrom(text), updatedAt: new Date().toISOString(), messages: [userMessage] };
      return [withUser, ...current.filter((t) => t.id !== threadId)];
    });
    if (isNew) setActiveId(threadId);
    setDraft("");
    setNotice(null);
    setSending(true);

    const controller = new AbortController();
    abortRef.current = controller;

    const appendAssistant = (message: ChatMessage) => {
      setThreads((current) =>
        current.map((t) => (t.id === threadId ? { ...t, updatedAt: new Date().toISOString(), messages: [...t.messages, message] } : t))
      );
    };

    try {
      const data = await api<ChatResponse>("/chat", {
        method: "POST",
        body: { message: text, history },
        signal: controller.signal,
      });
      appendAssistant(
        newMessage("assistant", data.reply, {
          handoffs: data.handoffs,
          mode: data.mode,
          trace: data.trace,
          agents: data.agents,
          tokens: data.tokens,
          skills: data.skills,
          thinkingBudget: data.thinkingBudget,
          latencyMs: data.latencyMs,
        })
      );
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        appendAssistant(newMessage("assistant", "Stopped before the answer arrived. Ask again when you are ready.", { failed: true }));
      } else {
        appendAssistant(newMessage("assistant", errorText(err), { failed: true }));
      }
    } finally {
      abortRef.current = null;
      setSending(false);
      composerRef.current?.focus();
    }
  };

  const onComposerKey = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  };

  const confirmDelete = () => {
    if (!pendingDelete) return;
    setThreads((current) => current.filter((t) => t.id !== pendingDelete));
    if (activeId === pendingDelete) setActiveId(null);
    setPendingDelete(null);
  };

  const deleteTarget = threads.find((t) => t.id === pendingDelete);
  const empty = messages.length === 0 && !sending;

  return (
    <div className="mx-auto flex min-h-[calc(100vh-150px)] w-full max-w-3xl flex-col">
      <div className="flex items-center justify-between gap-3 pb-4">
        <span className="min-w-0 truncate text-sm text-muted-foreground">{active ? active.title : "New conversation"}</span>
        <button
          type="button"
          onClick={openDrawer}
          className="focus-ring hit inline-flex shrink-0 items-center gap-2 rounded-xl border border-border bg-card px-3 py-1.5 text-sm font-semibold text-foreground transition-colors duration-200 hover:bg-muted"
        >
          <History className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
          Sessions
          <kbd className="ml-1 hidden rounded-md border border-border bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground sm:inline">Ctrl K</kbd>
        </button>
      </div>

      {empty ? (
        // The Beam fills the open area with no frame, so the light runs from the top of the page to the floor.
        <div className="animate-enter relative flex min-h-[460px] flex-1 flex-col items-center justify-center overflow-hidden px-6 text-center">
          <BeamStage phase="idle" />
          <div className="relative z-10 max-w-xl [text-shadow:0_2px_28px_rgb(var(--halo))]">
            <h1 className="font-display text-[34px] font-medium leading-tight tracking-tight text-foreground md:text-[40px]">Ask Jarvis</h1>
            <p className="mx-auto mt-3 max-w-md text-[16px] leading-relaxed text-muted-foreground">
              Ask about latency, pods, topology, logs or a merge request. Answers are read-only. Changes to a system go through a confirmed workflow.
            </p>
          </div>
        </div>
      ) : (
        <div ref={listRef} className="scroll-thin flex-1 space-y-6 overflow-y-auto pb-6 pr-1" aria-live="polite" aria-relevant="additions">
          {messages.map((message) =>
            message.role === "user" ? (
              <div key={message.id} className="animate-enter flex justify-end">
                <p className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-primary px-4 py-3 text-[16px] leading-[1.6] text-primary-foreground shadow-card">
                  {message.content}
                </p>
              </div>
            ) : (
              <div key={message.id} className="animate-enter flex gap-3">
                <div className="mt-1 shrink-0">
                  <ThreeLensMark size={26} label="Jarvis reply" />
                </div>
                <div className="min-w-0 flex-1 space-y-4">
                  {message.mode ? (
                    <p className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">
                      {message.mode === "live" ? "Live analysis" : "Offline checklist"}
                    </p>
                  ) : null}
                  <div className={message.failed ? "text-muted-foreground" : undefined}>
                    <MarkdownRenderer source={message.content} />
                  </div>
                  {message.trace?.length || message.agents?.length ? (
                    <AuraReasoning
                      trace={message.trace ?? []}
                      agents={message.agents ?? []}
                      tokens={message.tokens}
                      latencyMs={message.latencyMs}
                      skillCount={message.skills?.length ?? 0}
                    />
                  ) : null}
                  {message.handoffs && message.handoffs.length > 0 ? (
                    <div className="grid gap-3 sm:grid-cols-2">
                      {message.handoffs.map((handoff) => (
                        <HandoffCard key={handoff.href + handoff.kind} handoff={handoff} />
                      ))}
                    </div>
                  ) : null}
                </div>
              </div>
            )
          )}

          {sending ? (
            <div className="flex items-center gap-3" role="status">
              <ThreeLensMark size={26} active label="Jarvis is thinking" />
              <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
                <span>Aura is thinking</span>
                <span className="hidden text-xs sm:inline">Gathering evidence · distilling signals</span>
                <span aria-hidden="true" className="inline-flex gap-1">
                  <span className="h-1.5 w-1.5 animate-dot-pulse rounded-full bg-accent" />
                  <span className="h-1.5 w-1.5 animate-dot-pulse rounded-full bg-accent [animation-delay:150ms]" />
                  <span className="h-1.5 w-1.5 animate-dot-pulse rounded-full bg-accent [animation-delay:300ms]" />
                </span>
              </span>
            </div>
          ) : null}
        </div>
      )}

      {notice ? (
        <div className="pb-3">
          <Notice tone="warn">{notice}</Notice>
        </div>
      ) : null}

      <div className="sticky bottom-0 -mx-1 bg-gradient-to-t from-background via-background to-transparent pt-3">
        <div className="rounded-2xl border border-border bg-card p-2.5 shadow-lift transition-[border-color,box-shadow] duration-200 focus-within:border-secondary/60 focus-within:ring-2 focus-within:ring-secondary/20">
          <label htmlFor="jarvis-composer" className="sr-only">
            Ask Jarvis
          </label>
          <textarea
            ref={composerRef}
            id="jarvis-composer"
            rows={1}
            value={draft}
            maxLength={MAX_CHARS + 200}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onComposerKey}
            disabled={sending}
            placeholder="Ask about a service, a pod, a merge request or a change…"
            className="scroll-thin block max-h-40 min-h-[44px] w-full resize-none bg-transparent px-2.5 py-2 text-[16px] leading-6 text-foreground placeholder:text-muted-foreground focus:outline-none disabled:opacity-70"
          />
          <div className="mt-1.5 flex items-center justify-between gap-3">
            <p className="hidden text-xs text-muted-foreground sm:block">
              Enter to send · Shift+Enter for a new line · / to focus · {draft.length > 0 ? `${draft.length}/${MAX_CHARS}` : null}
            </p>
            {sending ? (
              <button
                type="button"
                onClick={stop}
                className="focus-ring hit ml-auto inline-flex items-center gap-2 rounded-xl bg-destructive px-4 py-2 font-display text-[15px] font-semibold text-destructive-foreground transition-colors duration-200 hover:bg-destructive/90"
              >
                <Square className="h-3.5 w-3.5 fill-current" strokeWidth={1.75} aria-hidden="true" />
                Stop
              </button>
            ) : (
              <button
                type="button"
                onClick={() => void send()}
                disabled={!draft.trim()}
                aria-label="Send question"
                className="focus-ring hit ml-auto inline-flex items-center gap-2 rounded-xl bg-primary px-4 py-2 font-display text-[15px] font-semibold text-primary-foreground transition-colors duration-200 hover:bg-primary/90 disabled:opacity-40"
              >
                <ArrowUp className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                Send
              </button>
            )}
          </div>
        </div>
      </div>

      <SessionDrawer
        open={drawerOpen}
        threads={threads}
        activeId={activeId}
        onClose={closeDrawer}
        onOpen={openThread}
        onNew={newChat}
        onRequestDelete={(id) => setPendingDelete(id)}
      />

      <ConfirmDialog
        open={pendingDelete !== null}
        tone="danger"
        title="Delete this chat?"
        description={
          <>
            <span className="font-semibold text-foreground">{deleteTarget?.title ?? "This session"}</span> and its {deleteTarget?.messages.length ?? 0} messages will be removed from this browser. This cannot be undone.
          </>
        }
        confirmLabel="Delete chat"
        onConfirm={confirmDelete}
        onCancel={() => setPendingDelete(null)}
      />

    </div>
  );
}
