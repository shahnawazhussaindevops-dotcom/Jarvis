"use client";

import { useEffect, useMemo, useState } from "react";
import { Search, Users } from "lucide-react";
import { api, errorText } from "@/lib/api";
import type { OwnersResponse, RosterResponse } from "@/lib/types";
import { Card, EmptyState, Notice, PageHeader, Spinner, Badge } from "@/components/ui";
import { classNames } from "@/lib/format";

const COLUMN_LIMIT = 6;

export default function OnCallPage() {
  const [roster, setRoster] = useState<RosterResponse | null>(null);
  const [rosterError, setRosterError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [owners, setOwners] = useState<OwnersResponse | null>(null);
  const [ownersBusy, setOwnersBusy] = useState(false);
  const [ownersError, setOwnersError] = useState<string | null>(null);

  useEffect(() => {
    api<RosterResponse>("/oncall/roster")
      .then(setRoster)
      .catch((err) => setRosterError(errorText(err)));
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(query.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [query]);

  useEffect(() => {
    const controller = new AbortController();
    setOwnersBusy(true);
    setOwnersError(null);
    api<OwnersResponse>(`/oncall/owners?q=${encodeURIComponent(debounced)}`, { signal: controller.signal })
      .then(setOwners)
      .catch((err) => {
        if (!(err instanceof DOMException)) setOwnersError(errorText(err));
      })
      .finally(() => setOwnersBusy(false));
    return () => controller.abort();
  }, [debounced]);

  const columns = useMemo(() => {
    const keys = new Set<string>();
    owners?.records.forEach((r) => Object.keys(r).forEach((k) => keys.add(k)));
    return [...keys].filter((k) => k !== "source").slice(0, COLUMN_LIMIT);
  }, [owners]);

  return (
    <div className="mx-auto max-w-6xl space-y-10">
      <PageHeader
        eyebrow="Who is on"
        title="On-call and owners"
        description="Shifts come from the source-of-truth roster. Owners come from the service catalog. Both are read live and cached for five minutes."
      />

      <section aria-labelledby="shifts-heading" className="space-y-4">
        <h2 id="shifts-heading" className="font-display text-xl font-semibold text-foreground">
          Shifts
        </h2>
        {rosterError ? <Notice tone="danger">{rosterError}</Notice> : null}
        {!roster && !rosterError ? <Spinner label="Reading the roster" /> : null}
        {roster && !roster.configured ? <Notice tone="warn" title="Roster not connected">{roster.note}</Notice> : null}
        {roster && roster.configured && roster.note ? <Notice tone="info">{roster.note}</Notice> : null}
        {roster && roster.groups.length > 0 ? (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {roster.groups.map((group) => (
              <Card key={group.name} as="article" className="flex flex-col">
                <div className="flex items-center justify-between gap-3">
                  <h3 className="font-display text-lg font-semibold capitalize text-foreground">{group.name}</h3>
                  <Badge tone="brand">{group.entries.length} entries</Badge>
                </div>
                <ul className="mt-4 space-y-2.5">
                  {group.entries.map((entry, i) => (
                    <li key={`${group.name}-${i}`} className="rounded-xl bg-muted/60 px-3.5 py-2.5 text-[15px] leading-6 text-foreground">
                      {entry}
                    </li>
                  ))}
                </ul>
              </Card>
            ))}
          </div>
        ) : null}
      </section>

      <section aria-labelledby="owners-heading" className="space-y-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h2 id="owners-heading" className="font-display text-xl font-semibold text-foreground">
              Service owners
            </h2>
            <p className="text-[15px] text-muted-foreground">Search by service, team, owner or email. L1, L2 and L3 contacts are included when the catalog lists them.</p>
          </div>
          <div className="relative w-full sm:w-80">
            <label htmlFor="owner-search" className="sr-only">
              Search owners
            </label>
            <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" strokeWidth={1.75} aria-hidden="true" />
            <input id="owner-search" type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search services and owners" className="field pl-10" />
          </div>
        </div>

        {ownersError ? <Notice tone="danger">{ownersError}</Notice> : null}
        {ownersBusy ? <Spinner label="Searching the catalog" /> : null}
        {owners && !owners.configured ? <Notice tone="warn" title="Catalog not connected">{owners.note}</Notice> : null}
        {owners && owners.configured && owners.records.length === 0 && !ownersBusy ? (
          <EmptyState title="No matches">{owners.note || "Try a different service or team name."}</EmptyState>
        ) : null}

        {owners && owners.records.length > 0 ? (
          <Card className="overflow-hidden p-0">
            <div className="flex items-center justify-between border-b border-border px-5 py-3">
              <p className="text-sm text-muted-foreground">
                Showing {owners.records.length} of {owners.total} records
              </p>
              <Users className="h-4 w-4 text-muted-foreground" strokeWidth={1.75} aria-hidden="true" />
            </div>
            <div className="scroll-thin overflow-x-auto">
              <table className="w-full min-w-[640px] border-collapse text-left text-[15px]">
                <caption className="sr-only">Service owners matching your search</caption>
                <thead>
                  <tr className="border-b border-border">
                    {columns.map((col) => (
                      <th key={col} scope="col" className="px-4 py-3 font-display text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">
                        {col.replace(/_/g, " ")}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {owners.records.map((record, index) => (
                    <tr key={index} className={classNames("border-b border-border/70 last:border-0 hover:bg-muted/50")}>
                      {columns.map((col) => (
                        <td key={col} className="px-4 py-3 align-top text-foreground">
                          {record[col] ?? <span className="text-muted-foreground">—</span>}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        ) : null}
      </section>
    </div>
  );
}
