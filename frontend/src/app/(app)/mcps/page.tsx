"use client";

import { useCallback, useEffect, useState } from "react";
import { Lock, RefreshCw } from "lucide-react";
import { api, errorText } from "@/lib/api";
import { formatRelative } from "@/lib/format";
import type { AdapterStatus, IntegrationCategory } from "@/lib/types";
import { Badge, Button, Card, Notice, PageHeader, Spinner, type Tone } from "@/components/ui";

const CATEGORIES: { id: IntegrationCategory; label: string; blurb: string }[] = [
  { id: "observability", label: "Observability", blurb: "Golden signals, traces, metrics and scoped logs." },
  { id: "infrastructure", label: "Infrastructure & Edge", blurb: "Topology, WAF, CDN and edge error diagnostics." },
  { id: "code", label: "Code & Knowledge", blurb: "Source of truth, ticket reads, code search and review." },
];

function stateOf(status: AdapterStatus): { label: string; tone: Tone } {
  if (!status.configured) return { label: "Not configured", tone: "neutral" };
  if (status.ok === true) return { label: "Reachable", tone: "success" };
  if (status.ok === false) return { label: "Unreachable", tone: "danger" };
  return { label: "Configured", tone: "info" };
}

export default function IntegrationsPage() {
  const [statuses, setStatuses] = useState<AdapterStatus[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [probing, setProbing] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const data = await api<{ statuses: AdapterStatus[] }>("/mcps");
      setStatuses(data.statuses);
      setError(null);
    } catch (err) {
      setError(errorText(err));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const probe = async (id: string) => {
    setProbing(id);
    try {
      const data = await api<{ status: AdapterStatus }>(`/mcps/${encodeURIComponent(id)}/probe`, { method: "POST" });
      setStatuses((current) => current?.map((s) => (s.id === id ? data.status : s)) ?? null);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setProbing(null);
    }
  };

  const configuredCount = statuses?.filter((s) => s.configured).length ?? 0;

  return (
    <div className="mx-auto max-w-6xl space-y-10">
      <PageHeader
        eyebrow="Integrations"
        title="Connected sources"
        description="Every integration is read-only. The write guard blocks any tool that creates, changes or deletes, so a probe can never change a system."
        actions={
          <Button variant="outline" onClick={() => void load()}>
            <RefreshCw className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
            Refresh
          </Button>
        }
      />

      <div className="flex flex-wrap items-center gap-3">
        <Badge tone="success">
          <Lock className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
          Read-only guard active
        </Badge>
        {statuses ? (
          <span className="text-sm text-muted-foreground">
            {configuredCount} of {statuses.length} integrations have credentials on this environment.
          </span>
        ) : null}
      </div>

      {error ? <Notice tone="danger">{error}</Notice> : null}
      {!statuses && !error ? <Spinner label="Checking integrations" /> : null}

      {statuses
        ? CATEGORIES.map((category) => {
            const items = statuses.filter((s) => s.category === category.id);
            if (items.length === 0) return null;
            return (
              <section key={category.id} aria-labelledby={`cat-${category.id}`} className="space-y-4">
                <div>
                  <h2 id={`cat-${category.id}`} className="font-display text-xl font-semibold text-foreground">
                    {category.label}
                  </h2>
                  <p className="text-[15px] text-muted-foreground">{category.blurb}</p>
                </div>
                <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                  {items.map((status) => {
                    const state = stateOf(status);
                    return (
                      <Card key={status.id} as="article" className="flex flex-col">
                        <div className="flex items-start justify-between gap-3">
                          <h3 className="font-display text-lg font-semibold text-foreground">{status.name}</h3>
                          <Badge tone={state.tone}>{state.label}</Badge>
                        </div>
                        <p className="mt-2 text-sm leading-6 text-muted-foreground">{status.message}</p>
                        <ul className="mt-4 space-y-1.5 text-sm text-foreground">
                          {status.tools.map((tool) => (
                            <li key={tool} className="flex gap-2">
                              <span aria-hidden="true" className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-accent" />
                              {tool}
                            </li>
                          ))}
                        </ul>
                        <div className="mt-auto flex flex-col gap-3 pt-5">
                          <div className="flex items-center gap-2 text-xs text-muted-foreground">
                            <Lock className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
                            Guard: read-only · checked {formatRelative(status.checkedAt)}
                          </div>
                          <Button variant="outline" disabled={!status.configured || probing !== null} onClick={() => void probe(status.id)} aria-busy={probing === status.id}>
                            {probing === status.id ? "Probing…" : "Run Read-Only Diagnostic Probe"}
                          </Button>
                        </div>
                      </Card>
                    );
                  })}
                </div>
              </section>
            );
          })
        : null}
    </div>
  );
}
