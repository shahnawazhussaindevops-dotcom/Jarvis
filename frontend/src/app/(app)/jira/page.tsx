"use client";

import { useEffect, useState, type FormEvent } from "react";
import { ArrowUpRight, Search } from "lucide-react";
import { api, errorText } from "@/lib/api";
import type { IssueSummary, Receipt } from "@/lib/types";
import { Badge, Button, Card, EmptyState, Field, Notice, PageHeader, Spinner } from "@/components/ui";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ReceiptList } from "@/components/ReceiptPanel";

const PRIORITIES = ["Highest", "High", "Medium", "Low", "Lowest"];

export default function JiraPage() {
  // Search is read-only. Creation is a separate, confirmed action on this page.
  const [query, setQuery] = useState("");
  const [issues, setIssues] = useState<IssueSummary[] | null>(null);
  const [searchBusy, setSearchBusy] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);

  const [form, setForm] = useState({ summary: "", team: "", priority: "Medium", description: "", acceptance: "" });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<Receipt | null>(null);

  const runSearch = async (term: string) => {
    setSearchBusy(true);
    setSearchError(null);
    try {
      const data = await api<{ issues: IssueSummary[] }>(`/jira/search?q=${encodeURIComponent(term)}`);
      setIssues(data.issues);
    } catch (err) {
      setIssues([]);
      setSearchError(errorText(err));
    } finally {
      setSearchBusy(false);
    }
  };

  useEffect(() => {
    const preset = new URLSearchParams(window.location.search).get("q") ?? "";
    setQuery(preset);
    void runSearch(preset);
    // The deep link from a chat handoff is read once on mount.
  }, []);

  const onSearch = (event: FormEvent) => {
    event.preventDefault();
    void runSearch(query.trim());
  };

  const onReview = (event: FormEvent) => {
    event.preventDefault();
    const e: Record<string, string> = {};
    if (form.summary.trim().length < 8) e.summary = "Summaries need at least 8 characters.";
    if (form.team.trim().length < 2) e.team = "Name the owning team.";
    if (form.description.trim().length < 20) e.description = "Describe the work in at least 20 characters.";
    setErrors(e);
    setNotice(null);
    if (Object.keys(e).length === 0) setConfirming(true);
  };

  const create = async () => {
    setBusy(true);
    try {
      const data = await api<{ receipt: Receipt }>("/workflows/jira/create", {
        method: "POST",
        body: { ...form, confirmed: true },
      });
      setReceipt(data.receipt);
      setForm({ summary: "", team: "", priority: "Medium", description: "", acceptance: "" });
    } catch (err) {
      setNotice(errorText(err));
    } finally {
      setBusy(false);
      setConfirming(false);
    }
  };

  return (
    <div className="mx-auto max-w-6xl space-y-10">
      <PageHeader
        eyebrow="Tech Infra Jira"
        title="Raise and find tasks"
        description="Search is read-only and limited to the DevOps projects. A task is created only after you confirm it here."
      />

      <div className="grid gap-6 lg:grid-cols-[1fr_1.1fr]">
        <section aria-labelledby="create-heading" className="space-y-4">
          <Card>
            <h2 id="create-heading" className="font-display text-lg font-semibold text-foreground">
              Raise a task
            </h2>
            <p className="mt-1 text-[15px] text-muted-foreground">Created in the Tech Infra project with the Jarvis label.</p>
            <form onSubmit={onReview} className="mt-5 space-y-5" noValidate>
              <Field label="Summary" htmlFor="j-summary" error={errors.summary}>
                <input id="j-summary" value={form.summary} onChange={(e) => setForm({ ...form, summary: e.target.value })} maxLength={180} className="field" aria-invalid={Boolean(errors.summary)} />
              </Field>
              <div className="grid gap-5 sm:grid-cols-2">
                <Field label="Owning team" htmlFor="j-team" error={errors.team}>
                  <input id="j-team" value={form.team} onChange={(e) => setForm({ ...form, team: e.target.value })} maxLength={60} className="field" aria-invalid={Boolean(errors.team)} />
                </Field>
                <Field label="Priority" htmlFor="j-priority">
                  <select id="j-priority" value={form.priority} onChange={(e) => setForm({ ...form, priority: e.target.value })} className="field">
                    {PRIORITIES.map((p) => (
                      <option key={p}>{p}</option>
                    ))}
                  </select>
                </Field>
              </div>
              <Field label="Description" htmlFor="j-desc" error={errors.description}>
                <textarea id="j-desc" rows={4} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} maxLength={4000} className="field resize-y" aria-invalid={Boolean(errors.description)} />
              </Field>
              <Field label="Acceptance criteria" htmlFor="j-accept" hint="Optional">
                <textarea id="j-accept" rows={3} value={form.acceptance} onChange={(e) => setForm({ ...form, acceptance: e.target.value })} maxLength={2000} className="field resize-y" />
              </Field>
              {notice ? <Notice tone="danger">{notice}</Notice> : null}
              <div className="flex justify-end">
                <Button type="submit">Review task</Button>
              </div>
            </form>
          </Card>
          {receipt ? <ReceiptList receipts={[receipt]} /> : null}
        </section>

        <section aria-labelledby="search-heading" className="space-y-4">
          <Card>
            <h2 id="search-heading" className="font-display text-lg font-semibold text-foreground">
              Find tasks
            </h2>
            <div className="mt-1 flex items-center gap-2">
              <Badge tone="neutral">Read-only</Badge>
              <span className="text-sm text-muted-foreground">Keys such as SERVER-1234 open directly.</span>
            </div>
            <form onSubmit={onSearch} role="search" className="mt-5 flex flex-col gap-3 sm:flex-row">
              <label htmlFor="j-search" className="sr-only">
                Search Jira
              </label>
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" strokeWidth={1.75} aria-hidden="true" />
                <input id="j-search" type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search text or enter a key" className="field pl-10" />
              </div>
              <Button type="submit" variant="outline" disabled={searchBusy}>
                Search
              </Button>
            </form>

            <div className="mt-5">
              {searchBusy ? <Spinner label="Searching Jira" /> : null}
              {searchError ? <Notice tone="warn">{searchError}</Notice> : null}
              {issues && issues.length === 0 && !searchBusy && !searchError ? (
                <EmptyState title="No tasks found">Try fewer words, or check that the key is in a DevOps project.</EmptyState>
              ) : null}
              {issues && issues.length > 0 ? (
                <ul className="divide-y divide-border">
                  {issues.map((issue) => (
                    <li key={issue.key} className="py-3">
                      <a href={issue.url} target="_blank" rel="noopener noreferrer" className="focus-ring group flex items-start justify-between gap-3 rounded-lg">
                        <span className="min-w-0">
                          <span className="font-mono text-xs text-secondary">{issue.key}</span>
                          <span className="block truncate font-display text-[15px] font-semibold text-foreground">{issue.summary}</span>
                          <span className="block text-sm text-muted-foreground">
                            {issue.status} · {issue.priority} · {issue.assignee}
                          </span>
                        </span>
                        <ArrowUpRight className="mt-1 h-4 w-4 shrink-0 text-muted-foreground transition-transform duration-200 group-hover:-translate-y-0.5 group-hover:translate-x-0.5" strokeWidth={1.75} aria-hidden="true" />
                      </a>
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          </Card>
        </section>
      </div>

      <ConfirmDialog
        open={confirming}
        title="Create this Jira task?"
        description={`A task titled “${form.summary.trim()}” will be created for ${form.team.trim()} with ${form.priority} priority. This is visible to the whole DevOps team.`}
        confirmLabel="Create task"
        busy={busy}
        onConfirm={() => void create()}
        onCancel={() => setConfirming(false)}
      />
    </div>
  );
}
