"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, LogOut, Menu, Pause, Play } from "lucide-react";
import { api } from "@/lib/api";
import { titleFor } from "@/lib/nav";
import { usePreferences } from "@/lib/preferences";
import type { HealthResponse, SessionUser } from "@/lib/types";
import { classNames } from "@/lib/format";
import { Badge } from "@/components/ui";
import { ThemeToggle } from "@/components/ThemeToggle";

interface TopBarProps {
  pathname: string;
  user: SessionUser;
  onOpenNav: () => void;
  onSignOut: () => void;
}

function HealthPopover() {
  const [open, setOpen] = useState(false);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    try {
      setHealth(await api<HealthResponse>("/health"));
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 30_000);
    return () => window.clearInterval(timer);
  }, [load]);

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const healthy = health?.ok && !failed;
  const live = health?.integrations.filter((item) => item.mode !== "unconfigured").length ?? 0;

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        aria-expanded={open}
        aria-haspopup="true"
        onClick={() => setOpen((v) => !v)}
        className="focus-ring hit inline-flex items-center gap-2 rounded-xl border border-border bg-card px-3 py-1.5 text-sm font-semibold text-foreground transition-colors duration-200 hover:bg-muted"
      >
        <span
          aria-hidden="true"
          className={classNames("h-2 w-2 rounded-full", healthy ? "bg-accent" : failed ? "bg-destructive" : "bg-muted-foreground")}
        />
        <span className="hidden sm:inline">Lenskart Infra</span>
        <Activity className="h-4 w-4 text-muted-foreground sm:hidden" strokeWidth={1.75} aria-hidden="true" />
        <span className="sr-only sm:not-sr-only sm:text-muted-foreground">{healthy ? "Operational" : failed ? "Unreachable" : "Checking"}</span>
      </button>

      {open ? (
        <div role="dialog" aria-label="Infrastructure health" className="animate-enter absolute right-0 z-40 mt-2 w-[320px] max-w-[88vw] rounded-2xl border border-border bg-card p-4 shadow-lift">
          <p className="eyebrow">Backend</p>
          <p className="mt-1 font-display text-base font-semibold text-foreground">
            {failed ? "Backend not reachable" : health ? `${health.service} ${health.version}` : "Checking…"}
          </p>
          {health ? (
            <>
              <p className="mt-1 text-sm text-muted-foreground">
                {live} of {health.integrations.length} integrations have credentials. Uptime {Math.round(health.uptimeSec / 60)} min.
              </p>
              <ul className="mt-3 max-h-64 space-y-1.5 overflow-y-auto scroll-thin pr-1">
                {health.integrations.map((item) => (
                  <li key={item.id} className="flex items-center justify-between gap-3 rounded-lg px-2 py-1.5 text-sm hover:bg-muted">
                    <span className="text-foreground">{item.name}</span>
                    <Badge tone={item.mode === "unconfigured" ? "neutral" : "success"}>{item.mode === "unconfigured" ? "Not configured" : "Connected"}</Badge>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          <button type="button" onClick={() => void load()} className="focus-ring hit mt-3 w-full rounded-xl border border-border text-sm font-semibold text-foreground transition-colors duration-200 hover:bg-muted">
            Check again
          </button>
        </div>
      ) : null}
    </div>
  );
}

export function TopBar({ pathname, user, onOpenNav, onSignOut }: TopBarProps) {
  const { motionPaused, toggleMotion } = usePreferences();
  const title = titleFor(pathname);
  const initials = (user.name || user.email).split(/[\s@.]+/).filter(Boolean).slice(0, 2).map((p) => p[0]?.toUpperCase()).join("");

  return (
    <header className="sticky top-0 z-30 flex items-center gap-3 border-b border-border bg-background/85 px-4 py-3 backdrop-blur md:px-8">
      <button type="button" onClick={onOpenNav} aria-label="Open navigation" className="focus-ring hit rounded-xl border border-border bg-card text-foreground lg:hidden">
        <Menu className="mx-auto h-5 w-5" strokeWidth={1.75} aria-hidden="true" />
      </button>

      <nav aria-label="Breadcrumb" className="min-w-0 flex-1">
        <ol className="flex items-center gap-2 truncate text-sm">
          <li className="hidden text-muted-foreground sm:block">Jarvis</li>
          <li aria-hidden="true" className="hidden text-muted-foreground/60 sm:block">
            /
          </li>
          <li aria-current="page" className="truncate font-display font-semibold text-foreground">
            {title}
          </li>
        </ol>
      </nav>

      <div className="flex items-center gap-2">
        <HealthPopover />
        <ThemeToggle />

        <button
          type="button"
          onClick={toggleMotion}
          aria-pressed={motionPaused}
          aria-label={motionPaused ? "Resume motion" : "Pause motion"}
          title={motionPaused ? "Resume motion" : "Pause motion"}
          className="focus-ring hit rounded-xl border border-border bg-card text-foreground transition-colors duration-200 hover:bg-muted"
        >
          {motionPaused ? <Play className="mx-auto h-4 w-4" strokeWidth={1.75} aria-hidden="true" /> : <Pause className="mx-auto h-4 w-4" strokeWidth={1.75} aria-hidden="true" />}
        </button>

        <div className="hidden items-center gap-2 rounded-xl border border-border bg-card py-1 pl-1 pr-3 md:flex">
          <span aria-hidden="true" className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary font-display text-xs font-semibold text-primary-foreground">
            {initials || "J"}
          </span>
          <span className="min-w-0 leading-tight">
            <span className="block max-w-[180px] truncate text-sm font-semibold text-foreground">{user.name}</span>
            <span className="block max-w-[180px] truncate text-xs text-muted-foreground">{user.email}</span>
          </span>
          {user.source === "dev" ? <Badge tone="warn" className="ml-1">Dev login</Badge> : null}
          {user.source === "demo" ? <Badge tone="info" className="ml-1">Demo, read-only</Badge> : null}
        </div>

        <button type="button" onClick={onSignOut} aria-label="Sign out" title="Sign out" className="focus-ring hit rounded-xl border border-border bg-card text-foreground transition-colors duration-200 hover:bg-muted">
          <LogOut className="mx-auto h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
        </button>
      </div>
    </header>
  );
}
