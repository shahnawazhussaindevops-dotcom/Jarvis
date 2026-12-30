"use client";

import { useState } from "react";
import { Check, ChevronDown, ChevronUp, Circle, Clock3, Sparkles } from "lucide-react";
import { classNames } from "@/lib/format";
import type { AuraAgent, AuraTraceStep, AuraTokenUsage } from "@/lib/types";

/**
 * Aura's public reasoning trace. It is deliberately a small, readable panel rather than a model or
 * provider switcher: specialists are shown as work that happened, and the answer stays the focus.
 */
export function AuraReasoning({
  trace,
  agents,
  tokens,
  latencyMs,
  skillCount = 0,
  defaultOpen = false,
}: {
  trace: AuraTraceStep[];
  agents: AuraAgent[];
  tokens?: AuraTokenUsage | null;
  latencyMs?: number;
  skillCount?: number;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  if (trace.length === 0 && agents.length === 0) return null;

  const total = tokens?.total ?? 0;
  const finished = trace.filter((step) => step.status !== "pending" && step.status !== "running").length;
  const failed = trace.some((step) => step.status === "failed");

  return (
    <section className="animate-enter overflow-hidden rounded-xl border border-border bg-muted/40" aria-label="Aura reasoning">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className="focus-ring hit flex w-full items-center justify-between gap-3 rounded-xl px-3.5 py-2 text-left transition-colors duration-200 hover:bg-muted"
      >
        <span className="flex min-w-0 items-center gap-2">
          <Sparkles className="h-4 w-4 shrink-0 text-accent" strokeWidth={1.75} aria-hidden="true" />
          <span className="truncate font-display text-sm font-semibold text-foreground">Aura reasoning</span>
          <span className="hidden rounded-full border border-border bg-card px-2 py-0.5 font-mono text-[10px] uppercase tracking-wide text-muted-foreground sm:inline">
            {finished}/{trace.length || agents.length} steps
          </span>
        </span>
        <span className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
          {tokens ? <span className="font-mono text-[11px]">{total} est. tokens</span> : null}
          {typeof latencyMs === "number" && latencyMs > 0 ? (
            <span className="hidden items-center gap-1 font-mono text-[11px] sm:flex">
              <Clock3 className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
              {latencyMs} ms
            </span>
          ) : null}
          {open ? (
            <ChevronUp className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
          ) : (
            <ChevronDown className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
          )}
        </span>
      </button>

      {open ? (
        <div className="border-t border-border px-3.5 pb-3.5 pt-3">
          <div className="grid gap-2 sm:grid-cols-2">
            {agents.map((agent) => {
              const status = trace.find((step) => step.id === agent.id)?.status ?? "done";
              return (
                <div key={agent.id} className="flex items-start gap-2 rounded-lg border border-border/80 bg-card px-3 py-2">
                  <span className="mt-1.5 shrink-0" aria-hidden="true">
                    {status === "done" ? (
                      <Check className="h-3.5 w-3.5 text-accent" strokeWidth={1.75} />
                    ) : (
                      <Circle
                        className={classNames(
                          "h-2.5 w-2.5",
                          status === "failed" ? "fill-destructive text-destructive" : "fill-muted text-muted-foreground"
                        )}
                        strokeWidth={1.75}
                      />
                    )}
                  </span>
                  <span className="min-w-0">
                    <span className="block font-display text-xs font-semibold text-foreground">{agent.label}</span>
                    {agent.detail ? <span className="block truncate text-[11px] text-muted-foreground">{agent.detail}</span> : null}
                  </span>
                </div>
              );
            })}
          </div>

          {trace.length > 0 ? (
            <ol className="mt-3 space-y-1.5">
              {trace.map((step, index) => (
                <li key={step.id} className="flex items-start gap-2 text-xs">
                  <span
                    className={classNames(
                      "mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border font-mono text-[10px]",
                      step.status === "done"
                        ? "border-accent/40 bg-accent/10 text-accent"
                        : step.status === "failed"
                          ? "border-destructive/40 bg-destructive/10 text-destructive"
                          : step.status === "running"
                            ? "border-secondary/40 bg-secondary/10 text-secondary"
                            : "border-border bg-card text-muted-foreground"
                    )}
                    aria-hidden="true"
                  >
                    {step.status === "done" ? <Check className="h-3 w-3" strokeWidth={1.75} /> : index + 1}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="font-display font-semibold text-foreground">{step.label}</span>
                    {step.detail ? <span className="ml-1.5 text-muted-foreground">{step.detail}</span> : null}
                  </span>
                  {typeof step.ms === "number" ? <span className="shrink-0 font-mono text-[10px] text-muted-foreground">{step.ms} ms</span> : null}
                </li>
              ))}
            </ol>
          ) : null}

          <p className={classNames("mt-3 flex items-center gap-1.5 text-[11px]", failed ? "text-destructive" : "text-muted-foreground")}>
            <span className={classNames("h-1.5 w-1.5 rounded-full bg-accent", !failed && "animate-pulse")} aria-hidden="true" />
            {failed ? "One check needs attention; the answer was kept safe." : "Deterministic reads, then one synthesis pass."}
            {skillCount > 0 ? <span>· {skillCount} playbook{skillCount === 1 ? "" : "s"}</span> : null}
          </p>
        </div>
      ) : null}
    </section>
  );
}
