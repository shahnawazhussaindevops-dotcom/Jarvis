"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Plus, Search, Trash2, X } from "lucide-react";
import { formatRelative } from "@/lib/format";
import type { ChatThread } from "@/lib/types";
import { Button } from "@/components/ui";

interface SessionDrawerProps {
  open: boolean;
  threads: ChatThread[];
  activeId: string | null;
  onClose: () => void;
  onOpen: (id: string) => void;
  onNew: () => void;
  onRequestDelete: (id: string) => void;
}

/** Ctrl/Cmd+K session list with search. Deleting goes through the confirm dialog in the parent. */
export function SessionDrawer({ open, threads, activeId, onClose, onOpen, onNew, onRequestDelete }: SessionDrawerProps) {
  const [query, setQuery] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  const titleId = useId();

  useEffect(() => {
    if (open) {
      setQuery("");
      window.setTimeout(() => searchRef.current?.focus(), 30);
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return threads;
    return threads.filter(
      (thread) => thread.title.toLowerCase().includes(needle) || thread.messages.some((m) => m.content.toLowerCase().includes(needle))
    );
  }, [threads, query]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <button type="button" aria-label="Close sessions" onClick={onClose} className="absolute inset-0 bg-background/60 backdrop-blur-sm" />
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="animate-enter relative flex h-full w-full max-w-md flex-col border-l border-border bg-card shadow-lift"
      >
        <header className="flex items-center justify-between gap-3 border-b border-border px-5 py-4">
          <div>
            <p className="eyebrow">Ctrl or Cmd + K</p>
            <h2 id={titleId} className="font-display text-lg font-semibold text-foreground">
              Chat sessions
            </h2>
          </div>
          <button type="button" onClick={onClose} aria-label="Close sessions" className="focus-ring hit rounded-xl text-muted-foreground hover:bg-muted">
            <X className="mx-auto h-5 w-5" strokeWidth={1.75} aria-hidden="true" />
          </button>
        </header>

        <div className="space-y-3 px-5 py-4">
          <label htmlFor="session-search" className="sr-only">
            Search sessions
          </label>
          <div className="relative">
            <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" strokeWidth={1.75} aria-hidden="true" />
            <input
              ref={searchRef}
              id="session-search"
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search titles and messages"
              className="field pl-10"
            />
          </div>
          <Button variant="outline" className="w-full" onClick={onNew}>
            <Plus className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
            New chat
          </Button>
        </div>

        <ul className="scroll-thin flex-1 space-y-1.5 overflow-y-auto px-3 pb-6">
          {visible.length === 0 ? (
            <li className="px-3 py-8 text-center text-[15px] text-muted-foreground">{threads.length === 0 ? "No saved sessions in this browser yet." : "No session matches that search."}</li>
          ) : null}
          {visible.map((thread) => {
            const active = thread.id === activeId;
            return (
              <li key={thread.id} className={`flex items-center gap-1 rounded-xl ${active ? "bg-primary/10 dark:bg-secondary/10" : "hover:bg-muted"}`}>
                <button
                  type="button"
                  onClick={() => onOpen(thread.id)}
                  aria-current={active ? "true" : undefined}
                  className="focus-ring hit min-w-0 flex-1 rounded-xl px-3 py-2.5 text-left"
                >
                  <span className="block truncate font-display text-[15px] font-semibold text-foreground">{thread.title}</span>
                  <span className="block text-xs text-muted-foreground">
                    {thread.messages.length} messages · {formatRelative(thread.updatedAt)}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => onRequestDelete(thread.id)}
                  aria-label={`Delete chat ${thread.title}`}
                  className="focus-ring hit mr-1 rounded-xl text-muted-foreground transition-colors duration-200 hover:text-destructive"
                >
                  <Trash2 className="mx-auto h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                </button>
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
