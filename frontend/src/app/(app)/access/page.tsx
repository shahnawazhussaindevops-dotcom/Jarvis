"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorText } from "@/lib/api";
import type { Receipt } from "@/lib/types";
import { PageHeader, Card, Field, Button, Switch, Notice, Badge } from "@/components/ui";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ReceiptList } from "@/components/ReceiptPanel";
import { classNames } from "@/lib/format";

type Provider = "gitlab" | "signoz" | "aws";

const PROVIDERS: { id: Provider; label: string; blurb: string }[] = [
  { id: "gitlab", label: "GitLab", blurb: "Project or group role through the access pipeline." },
  { id: "signoz", label: "SigNoz", blurb: "Observability team role through the access pipeline." },
  { id: "aws", label: "AWS", blurb: "Time-boxed permission set. Needs a DevOps Jira key and a justification." },
];

const GITLAB_ROLES = ["guest", "reporter", "developer", "maintainer"];
const SIGNOZ_ROLES = ["viewer", "editor", "admin"];
const AWS_SETS = ["ReadOnlyAccess", "PowerUserPreprod", "EksDeveloperView", "S3LogReader"];
const AWS_HOURS = [4, 8, 24, 72];
const EMAIL_RX = /^[A-Za-z0-9._%+-]+@(lenskart\.com|lenskart\.in)$/i;

export default function AccessPage() {
  const [provider, setProvider] = useState<Provider>("gitlab");
  const [form, setForm] = useState({
    email: "",
    username: "",
    target: "",
    role: "developer",
    accountId: "",
    permissionSet: "ReadOnlyAccess",
    durationHours: 4,
    jiraKey: "",
    justification: "",
  });
  const [dryRun, setDryRun] = useState(true);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [pending, setPending] = useState<{ summary: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [receipts, setReceipts] = useState<Receipt[]>([]);
  const [latest, setLatest] = useState<Receipt | null>(null);

  const refresh = useCallback(async () => {
    try {
      const data = await api<{ receipts: Receipt[] }>("/receipts");
      setReceipts(data.receipts.filter((r) => r.kind === "access"));
    } catch {
      setReceipts([]);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const set = (key: keyof typeof form) => (value: string | number) => setForm((f) => ({ ...f, [key]: value }));

  const validate = (): Record<string, string> => {
    const e: Record<string, string> = {};
    if (!EMAIL_RX.test(form.email.trim())) e.email = "Use a company address ending in @lenskart.com or @lenskart.in.";
    if (form.username.trim().length < 2) e.username = "Enter the account username.";
    if (provider === "gitlab" && !/^[A-Za-z0-9._-]+(\/[A-Za-z0-9._-]+)+$/.test(form.target.trim())) e.target = "Use group/subgroup/project.";
    if (provider === "signoz" && form.target.trim().length < 2) e.target = "Enter the SigNoz team name.";
    if (provider === "aws") {
      if (!/^\d{12}$/.test(form.accountId.trim())) e.accountId = "AWS account IDs are 12 digits.";
      if (!/^(SERVER|DEVOPS|SREN|INFRA|SRE|NOC)-\d+$/i.test(form.jiraKey.trim())) e.jiraKey = "Use a DevOps key such as SERVER-1234.";
      if (form.justification.trim().length < 10) e.justification = "Give a short justification (at least 10 characters).";
    }
    return e;
  };

  const onReview = (event: FormEvent) => {
    event.preventDefault();
    const found = validate();
    setErrors(found);
    setNotice(null);
    if (Object.keys(found).length > 0) return;
    const scope =
      provider === "aws"
        ? `${form.permissionSet} on account ${form.accountId} for ${form.durationHours} h`
        : provider === "gitlab"
          ? `${form.role} on ${form.target}`
          : `${form.role} on team ${form.target}`;
    setPending({
      summary: `Grant ${form.email.trim()} ${scope} in ${PROVIDERS.find((p) => p.id === provider)?.label}. ${dryRun ? "Dry run is on, so nothing changes." : "Dry run is off, so the access pipeline will fire."}`,
    });
  };

  const run = async () => {
    setBusy(true);
    try {
      const base = { provider, email: form.email.trim(), username: form.username.trim(), dryRun, confirmed: true };
      const body =
        provider === "aws"
          ? { ...base, accountId: form.accountId.trim(), permissionSet: form.permissionSet, durationHours: form.durationHours, jiraKey: form.jiraKey.trim().toUpperCase(), justification: form.justification.trim() }
          : { ...base, target: form.target.trim(), role: form.role };
      const data = await api<{ receipt: Receipt }>("/workflows/access", { method: "POST", body });
      setLatest(data.receipt);
      setPending(null);
      void refresh();
    } catch (err) {
      setNotice(errorText(err));
      setPending(null);
    } finally {
      setBusy(false);
    }
  };

  const roles = provider === "gitlab" ? GITLAB_ROLES : SIGNOZ_ROLES;

  return (
    <div className="mx-auto max-w-5xl space-y-8">
      <PageHeader
        eyebrow="Governed access"
        title="Request access"
        description="Access goes through the approved pipelines. Dry run is on by default, so you can review exactly what would fire before anything changes."
      />

      <div className="grid gap-6 lg:grid-cols-[1.25fr_1fr]">
        <Card as="div" className="space-y-6">
          <div role="tablist" aria-label="Access target" className="grid grid-cols-3 gap-1.5 rounded-2xl border border-border bg-muted/60 p-1.5">
            {PROVIDERS.map((p) => (
              <button
                key={p.id}
                id={`tab-${p.id}`}
                role="tab"
                type="button"
                aria-selected={provider === p.id}
                aria-controls="access-panel"
                onClick={() => {
                  setProvider(p.id);
                  setErrors({});
                }}
                className={classNames(
                  "focus-ring hit rounded-xl font-display text-[15px] font-semibold transition-[background-color,color,box-shadow] duration-200",
                  provider === p.id ? "bg-card text-foreground shadow-card" : "text-muted-foreground hover:text-foreground"
                )}
              >
                {p.label}
              </button>
            ))}
          </div>
          <p className="-mt-2 text-[15px] text-muted-foreground">{PROVIDERS.find((p) => p.id === provider)?.blurb}</p>

          <form id="access-panel" role="tabpanel" aria-labelledby={`tab-${provider}`} onSubmit={onReview} className="space-y-5" noValidate>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="Company email" htmlFor="a-email" error={errors.email}>
                <input id="a-email" type="email" required value={form.email} onChange={(e) => set("email")(e.target.value)} className="field" aria-invalid={Boolean(errors.email)} aria-describedby={errors.email ? "a-email-error" : undefined} placeholder="you@lenskart.com" />
              </Field>
              <Field label="Username" htmlFor="a-username" error={errors.username}>
                <input id="a-username" type="text" required value={form.username} onChange={(e) => set("username")(e.target.value)} className="field" aria-invalid={Boolean(errors.username)} placeholder="jane.doe" maxLength={64} />
              </Field>
            </div>

            {provider === "aws" ? (
              <div className="grid gap-5 sm:grid-cols-2">
                <Field label="AWS account ID" htmlFor="a-account" error={errors.accountId} hint="12 digits">
                  <input id="a-account" inputMode="numeric" value={form.accountId} onChange={(e) => set("accountId")(e.target.value)} className="field font-mono" aria-invalid={Boolean(errors.accountId)} placeholder="964059510816" maxLength={12} />
                </Field>
                <Field label="Permission set" htmlFor="a-set">
                  <select id="a-set" value={form.permissionSet} onChange={(e) => set("permissionSet")(e.target.value)} className="field">
                    {AWS_SETS.map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="Duration" htmlFor="a-hours">
                  <select id="a-hours" value={form.durationHours} onChange={(e) => set("durationHours")(Number(e.target.value))} className="field">
                    {AWS_HOURS.map((h) => (
                      <option key={h} value={h}>
                        {h} hours
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="DevOps Jira key" htmlFor="a-jira" error={errors.jiraKey} hint="SERVER, DEVOPS, SREN, INFRA, SRE or NOC">
                  <input id="a-jira" value={form.jiraKey} onChange={(e) => set("jiraKey")(e.target.value)} className="field font-mono uppercase" aria-invalid={Boolean(errors.jiraKey)} placeholder="SERVER-1234" maxLength={20} />
                </Field>
                <div className="sm:col-span-2">
                  <Field label="Justification" htmlFor="a-just" error={errors.justification}>
                    <textarea id="a-just" rows={3} value={form.justification} onChange={(e) => set("justification")(e.target.value)} className="field resize-y" aria-invalid={Boolean(errors.justification)} maxLength={500} />
                  </Field>
                </div>
              </div>
            ) : (
              <div className="grid gap-5 sm:grid-cols-2">
                <Field label={provider === "gitlab" ? "Project or group path" : "SigNoz team"} htmlFor="a-target" error={errors.target} hint={provider === "gitlab" ? "group/subgroup/project" : undefined}>
                  <input id="a-target" value={form.target} onChange={(e) => set("target")(e.target.value)} className="field font-mono" aria-invalid={Boolean(errors.target)} placeholder={provider === "gitlab" ? "tech_infra/jarvis" : "platform"} />
                </Field>
                <Field label="Role" htmlFor="a-role">
                  <select id="a-role" value={form.role} onChange={(e) => set("role")(e.target.value)} className="field">
                    {roles.map((r) => (
                      <option key={r} value={r}>
                        {r}
                      </option>
                    ))}
                  </select>
                </Field>
              </div>
            )}

            <Switch checked={dryRun} onChange={setDryRun} label="Dry run" description="Record the request without changing anything. Turn off to fire the access pipeline." />

            {notice ? <Notice tone="danger">{notice}</Notice> : null}

            <div className="flex flex-col-reverse gap-3 sm:flex-row sm:items-center sm:justify-between">
              <p className="text-sm text-muted-foreground">Review opens a confirmation first. Cancel is the default.</p>
              <Button type="submit" className="w-full sm:w-auto">
                Review request
              </Button>
            </div>
          </form>
        </Card>

        <div className="space-y-4">
          <p className="eyebrow">Latest receipt</p>
          {latest ? <ReceiptList receipts={[latest]} /> : <ReceiptList receipts={[]} empty="Your receipt appears here after you confirm a request." />}
          <div className="flex items-center gap-2 pt-2">
            <Badge tone="neutral">{receipts.length} recorded</Badge>
          </div>
          {receipts.length > 0 ? <ReceiptList receipts={receipts.slice(0, 5)} /> : null}
        </div>
      </div>

      <ConfirmDialog
        open={pending !== null}
        title="Confirm access request"
        description={pending?.summary ?? ""}
        confirmLabel={dryRun ? "Record dry run" : "Fire access pipeline"}
        tone={dryRun ? "default" : "danger"}
        busy={busy}
        onConfirm={() => void run()}
        onCancel={() => setPending(null)}
      />
    </div>
  );
}
