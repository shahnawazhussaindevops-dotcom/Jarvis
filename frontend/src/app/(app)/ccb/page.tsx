"use client";

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { api, errorText } from "@/lib/api";
import { formatIst, localToIso } from "@/lib/format";
import type { CcbListing, Receipt } from "@/lib/types";
import { Badge, Button, Card, EmptyState, Field, Notice, PageHeader, Spinner } from "@/components/ui";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ReceiptList } from "@/components/ReceiptPanel";

const EMAIL_RX = /^[A-Za-z0-9._%+-]+@(lenskart\.com|lenskart\.in)$/i;
const JIRA_RX = /^(SERVER|DEVOPS|SREN|INFRA|SRE|NOC)-\d{1,8}$/i;

const EMPTY = {
  title: "",
  environment: "Preprod",
  risk: "Medium",
  team: "",
  approver: "",
  systemOwner: "",
  windowAt: "",
  windowEndAt: "",
  description: "",
  rollback: "",
  tested: "Yes",
  project: "",
  systems: "",
  jiraKey: "",
  riskNote: "",
};

export default function CcbPage() {
  const [listing, setListing] = useState<CcbListing | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [form, setForm] = useState(EMPTY);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<Receipt | null>(null);

  const load = async () => {
    try {
      setListing(await api<CcbListing>("/workflows/ccb"));
      setListError(null);
    } catch (err) {
      setListError(errorText(err));
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const teams = useMemo(() => Object.keys(listing?.approvers ?? {}).sort(), [listing]);
  const recommended = listing?.approvers[form.team.trim()] ?? [];

  // Recommend the approver most used for this team, but never overwrite a value the user typed.
  const onTeam = (team: string) => {
    const key = listing?.approvers[team.trim()];
    setForm((f) => ({ ...f, team, approver: f.approver || key?.[0] || "" }));
  };

  const onReview = (event: FormEvent) => {
    event.preventDefault();
    const e: Record<string, string> = {};
    if (form.title.trim().length < 5) e.title = "Give the change a title of at least 5 characters.";
    if (form.team.trim().length < 2) e.team = "Name the team.";
    if (!EMAIL_RX.test(form.approver.trim())) e.approver = "Use a company approver address.";
    if (!EMAIL_RX.test(form.systemOwner.trim())) e.systemOwner = "Use a company owner address.";
    const start = Date.parse(localToIso(form.windowAt));
    const end = Date.parse(localToIso(form.windowEndAt));
    if (Number.isNaN(start)) e.windowAt = "Pick the window start.";
    if (Number.isNaN(end) || (!Number.isNaN(start) && end <= start)) e.windowEndAt = "The end must be after the start.";
    if (!Number.isNaN(start) && !Number.isNaN(end) && end - start > 24 * 3600_000) e.windowEndAt = "A window can be at most 24 hours.";
    if (form.description.trim().length < 20) e.description = "Describe the change in at least 20 characters.";
    if (form.rollback.trim().length < 10) e.rollback = "Write the rollback plan in at least 10 characters.";
    if (form.project.trim().length < 2) e.project = "Name the project.";
    if (form.systems.trim().length < 2) e.systems = "List the affected systems.";
    if (form.jiraKey.trim() && !JIRA_RX.test(form.jiraKey.trim())) e.jiraKey = "Use a DevOps key such as SERVER-1234, or leave it blank.";
    setErrors(e);
    setNotice(null);
    if (Object.keys(e).length === 0) setConfirming(true);
  };

  const submit = async () => {
    setBusy(true);
    try {
      const data = await api<{ receipt: Receipt }>("/workflows/ccb", {
        method: "POST",
        body: {
          ...form,
          approver: form.approver.trim(),
          systemOwner: form.systemOwner.trim(),
          windowAt: localToIso(form.windowAt),
          windowEndAt: localToIso(form.windowEndAt),
          jiraKey: form.jiraKey.trim().toUpperCase(),
          confirmed: true,
        },
      });
      setReceipt(data.receipt);
      setForm(EMPTY);
      void load();
    } catch (err) {
      setNotice(errorText(err));
    } finally {
      setBusy(false);
      setConfirming(false);
    }
  };

  const input = (key: keyof typeof EMPTY) => (value: string) => setForm((f) => ({ ...f, [key]: value }));

  return (
    <div className="mx-auto max-w-6xl space-y-10">
      <PageHeader
        eyebrow="Change control"
        title="CCB and change windows"
        description="Live change records from Checkpoint. Jarvis submits as a bot user and never approves on anyone's behalf. Approval happens in Checkpoint."
      />

      <section aria-labelledby="ccb-list" className="space-y-4">
        <h2 id="ccb-list" className="font-display text-xl font-semibold text-foreground">
          Change records
        </h2>
        {!listing && !listError ? <Spinner label="Reading Checkpoint" /> : null}
        {listError ? <Notice tone="danger">{listError}</Notice> : null}
        {listing && !listing.configured ? <Notice tone="warn" title="Checkpoint not connected">{listing.note}</Notice> : null}
        {listing && listing.configured && listing.ccbs.length === 0 ? <EmptyState title="No change records">Nothing is scheduled right now.</EmptyState> : null}
        {listing && listing.ccbs.length > 0 ? (
          <Card className="overflow-hidden p-0">
            <div className="scroll-thin overflow-x-auto">
              <table className="w-full min-w-[720px] border-collapse text-left text-[15px]">
                <caption className="sr-only">Change records from Checkpoint</caption>
                <thead>
                  <tr className="border-b border-border">
                    {["Change", "Environment", "Window (IST)", "Risk", "Teams", "Status"].map((h) => (
                      <th key={h} scope="col" className="px-4 py-3 font-display text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {listing.ccbs.map((ccb) => (
                    <tr key={ccb.code} className="border-b border-border/70 last:border-0 hover:bg-muted/50">
                      <td className="px-4 py-3">
                        <span className="block font-mono text-xs text-secondary">{ccb.code}</span>
                        <span className="block font-display font-semibold text-foreground">{ccb.title}</span>
                      </td>
                      <td className="px-4 py-3 text-foreground">{ccb.environment || "n/a"}</td>
                      <td className="px-4 py-3 text-foreground">{formatIst(ccb.windowAt)}</td>
                      <td className="px-4 py-3 text-foreground">{ccb.risk || "n/a"}</td>
                      <td className="px-4 py-3 text-foreground">{ccb.services.map((s) => s.team).join(", ") || "n/a"}</td>
                      <td className="px-4 py-3">
                        <Badge tone="neutral">{ccb.status}</Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        ) : null}
      </section>

      <section aria-labelledby="raise-ccb" className="grid gap-6 lg:grid-cols-[1.4fr_1fr]">
        <Card as="article">
          <h2 id="raise-ccb" className="font-display text-lg font-semibold text-foreground">
            Raise a new CCB
          </h2>
          <p className="mt-1 text-[15px] text-muted-foreground">Approvers are recommended from the team&apos;s recent changes. You can change them.</p>
          <form onSubmit={onReview} className="mt-6 space-y-5" noValidate>
            <Field label="Title" htmlFor="c-title" error={errors.title}>
              <input id="c-title" value={form.title} onChange={(e) => input("title")(e.target.value)} className="field" maxLength={120} aria-invalid={Boolean(errors.title)} />
            </Field>
            <div className="grid gap-5 sm:grid-cols-3">
              <Field label="Environment" htmlFor="c-env">
                <select id="c-env" value={form.environment} onChange={(e) => input("environment")(e.target.value)} className="field">
                  <option>Preprod</option>
                  <option>Production</option>
                </select>
              </Field>
              <Field label="Risk" htmlFor="c-risk">
                <select id="c-risk" value={form.risk} onChange={(e) => input("risk")(e.target.value)} className="field">
                  <option>Low</option>
                  <option>Medium</option>
                  <option>High</option>
                </select>
              </Field>
              <Field label="Tested" htmlFor="c-tested">
                <select id="c-tested" value={form.tested} onChange={(e) => input("tested")(e.target.value)} className="field">
                  <option>Yes</option>
                  <option>No</option>
                </select>
              </Field>
            </div>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="Team" htmlFor="c-team" error={errors.team}>
                <input id="c-team" list="ccb-teams" value={form.team} onChange={(e) => onTeam(e.target.value)} className="field" aria-invalid={Boolean(errors.team)} />
                <datalist id="ccb-teams">
                  {teams.map((t) => (
                    <option key={t} value={t} />
                  ))}
                </datalist>
              </Field>
              <Field label="Approver" htmlFor="c-approver" error={errors.approver} hint={recommended.length > 0 ? `Recommended: ${recommended[0]}` : "Company email"}>
                <input id="c-approver" type="email" value={form.approver} onChange={(e) => input("approver")(e.target.value)} className="field" aria-invalid={Boolean(errors.approver)} />
              </Field>
            </div>
            <Field label="System owner" htmlFor="c-owner" error={errors.systemOwner}>
              <input id="c-owner" type="email" value={form.systemOwner} onChange={(e) => input("systemOwner")(e.target.value)} className="field" aria-invalid={Boolean(errors.systemOwner)} />
            </Field>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="Window start" htmlFor="c-start" error={errors.windowAt} hint="Your local time, shown in IST">
                <input id="c-start" type="datetime-local" value={form.windowAt} onChange={(e) => input("windowAt")(e.target.value)} className="field" aria-invalid={Boolean(errors.windowAt)} />
              </Field>
              <Field label="Window end" htmlFor="c-end" error={errors.windowEndAt}>
                <input id="c-end" type="datetime-local" value={form.windowEndAt} onChange={(e) => input("windowEndAt")(e.target.value)} className="field" aria-invalid={Boolean(errors.windowEndAt)} />
              </Field>
            </div>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="Project" htmlFor="c-project" error={errors.project}>
                <input id="c-project" value={form.project} onChange={(e) => input("project")(e.target.value)} className="field" aria-invalid={Boolean(errors.project)} />
              </Field>
              <Field label="Systems" htmlFor="c-systems" error={errors.systems}>
                <input id="c-systems" value={form.systems} onChange={(e) => input("systems")(e.target.value)} className="field" aria-invalid={Boolean(errors.systems)} />
              </Field>
            </div>
            <Field label="Description" htmlFor="c-desc" error={errors.description}>
              <textarea id="c-desc" rows={3} value={form.description} onChange={(e) => input("description")(e.target.value)} className="field resize-y" aria-invalid={Boolean(errors.description)} />
            </Field>
            <Field label="Rollback plan" htmlFor="c-roll" error={errors.rollback}>
              <textarea id="c-roll" rows={3} value={form.rollback} onChange={(e) => input("rollback")(e.target.value)} className="field resize-y" aria-invalid={Boolean(errors.rollback)} />
            </Field>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="DevOps Jira key" htmlFor="c-jira" error={errors.jiraKey} hint="Optional">
                <input id="c-jira" value={form.jiraKey} onChange={(e) => input("jiraKey")(e.target.value)} className="field font-mono uppercase" aria-invalid={Boolean(errors.jiraKey)} placeholder="SERVER-1234" />
              </Field>
              <Field label="Risk note" htmlFor="c-risknote" hint="Optional">
                <input id="c-risknote" value={form.riskNote} onChange={(e) => input("riskNote")(e.target.value)} className="field" maxLength={1000} />
              </Field>
            </div>
            {notice ? <Notice tone="danger">{notice}</Notice> : null}
            <div className="flex justify-end">
              <Button type="submit">Review change</Button>
            </div>
          </form>
        </Card>

        <div className="space-y-4">
          <p className="eyebrow">Latest submission</p>
          {receipt ? <ReceiptList receipts={[receipt]} /> : <EmptyState title="Nothing submitted yet">Your Checkpoint receipt appears here.</EmptyState>}
        </div>
      </section>

      <ConfirmDialog
        open={confirming}
        title="Submit this change to Checkpoint?"
        description={`“${form.title.trim()}” goes to ${form.approver.trim()} for approval in the ${form.environment} window ${formatIst(localToIso(form.windowAt))} to ${formatIst(localToIso(form.windowEndAt))}.`}
        confirmLabel="Submit to Checkpoint"
        busy={busy}
        onConfirm={() => void submit()}
        onCancel={() => setConfirming(false)}
      />
    </div>
  );
}
