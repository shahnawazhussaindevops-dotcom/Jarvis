"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Lock } from "lucide-react";
import { api, errorText } from "@/lib/api";
import type { Receipt } from "@/lib/types";
import { Badge, Button, Card, Field, Notice, PageHeader } from "@/components/ui";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { ReceiptList } from "@/components/ReceiptPanel";

const JIRA_RX = /^(SERVER|DEVOPS|SREN|INFRA|SRE|NOC)-\d{1,8}$/i;
const REF_MODES = [
  { id: "latest", label: "Retry latest" },
  { id: "branch", label: "Branch" },
  { id: "tag", label: "Tag" },
  { id: "commit", label: "Commit" },
];

type Pending = { kind: "retry" | "scaffold"; summary: string };

export default function PipelinesPage() {
  const [retry, setRetry] = useState({ projectPath: "", mode: "latest", ref: "", env: "preprod", jiraKey: "" });
  const [scaffold, setScaffold] = useState({ group: "", service: "", team: "", jiraKey: "" });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [receipts, setReceipts] = useState<Receipt[]>([]);
  const [latest, setLatest] = useState<Receipt | null>(null);

  const refresh = async () => {
    try {
      const data = await api<{ receipts: Receipt[] }>("/receipts");
      setReceipts(data.receipts.filter((r) => r.kind === "pipeline" || r.kind === "scaffold"));
    } catch {
      setReceipts([]);
    }
  };

  useEffect(() => {
    void refresh();
  }, []);

  const onRetry = (event: FormEvent) => {
    event.preventDefault();
    const e: Record<string, string> = {};
    if (!/^[A-Za-z0-9._-]+(\/[A-Za-z0-9._-]+)+$/.test(retry.projectPath.trim())) e.projectPath = "Use group/subgroup/project.";
    if (retry.mode !== "latest" && !retry.ref.trim()) e.ref = "Enter the branch, tag or commit.";
    if (retry.mode === "commit" && !/^[0-9a-f]{7,40}$/.test(retry.ref.trim())) e.ref = "Commit SHAs are 7 to 40 lowercase hex characters.";
    if (!JIRA_RX.test(retry.jiraKey.trim())) e.jiraKey = "Use a DevOps key such as SERVER-1234.";
    setErrors(e);
    setNotice(null);
    if (Object.keys(e).length) return;
    setPending({
      kind: "retry",
      summary: `${retry.mode === "latest" ? "Retry the latest pipeline" : `Start a pipeline on ${retry.ref.trim()}`} for ${retry.projectPath.trim()} on ${retry.env}, linked to ${retry.jiraKey.trim().toUpperCase()}.`,
    });
  };

  const onScaffold = (event: FormEvent) => {
    event.preventDefault();
    const e: Record<string, string> = {};
    if (!/^[A-Za-z0-9._-]+(\/[A-Za-z0-9._-]+)*$/.test(scaffold.group.trim())) e.group = "Use the GitLab group path.";
    if (!/^[a-z0-9][a-z0-9-]{1,62}$/.test(scaffold.service.trim())) e.service = "Lowercase letters, numbers and hyphens.";
    if (scaffold.team.trim().length < 2) e.team = "Name the owning team.";
    if (!JIRA_RX.test(scaffold.jiraKey.trim())) e.jiraKey = "Use a DevOps key such as SERVER-1234.";
    setErrors(e);
    setNotice(null);
    if (Object.keys(e).length) return;
    setPending({
      kind: "scaffold",
      summary: `Create a private repository ${scaffold.group.trim()}/${scaffold.service.trim()} with a starter pipeline and a preprod branch, owned by ${scaffold.team.trim()}, under ${scaffold.jiraKey.trim().toUpperCase()}.`,
    });
  };

  const run = async () => {
    if (!pending) return;
    setBusy(true);
    try {
      const data =
        pending.kind === "retry"
          ? await api<{ receipt: Receipt }>("/workflows/pipelines/retry", {
              method: "POST",
              body: { ...retry, projectPath: retry.projectPath.trim(), ref: retry.ref.trim(), jiraKey: retry.jiraKey.trim(), confirmed: true },
            })
          : await api<{ receipt: Receipt }>("/workflows/pipelines/scaffold", {
              method: "POST",
              body: { ...scaffold, confirmed: true },
            });
      setLatest(data.receipt);
      void refresh();
    } catch (err) {
      setNotice(errorText(err));
    } finally {
      setBusy(false);
      setPending(null);
    }
  };

  return (
    <div className="mx-auto max-w-6xl space-y-10">
      <PageHeader
        eyebrow="Delivery"
        title="Pipelines and repositories"
        description="Preprod and staging runs need a DevOps Jira key. Production is locked here and moves through a Checkpoint change window."
      />

      <div className="grid gap-6 lg:grid-cols-2">
        <Card as="article" className="space-y-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="font-display text-lg font-semibold text-foreground">Trigger preprod pipeline</h2>
              <p className="mt-1 text-[15px] text-muted-foreground">Retry the latest run or start one on a ref.</p>
            </div>
            <Badge tone="danger" className="gap-1.5">
              <Lock className="h-3 w-3" strokeWidth={1.75} aria-hidden="true" />
              Production locked
            </Badge>
          </div>
          <p className="rounded-xl bg-muted/70 px-4 py-3 text-sm leading-6 text-muted-foreground">
            prod and prod-in are not available here. Raise a Checkpoint CCB for production changes.
          </p>

          <form onSubmit={onRetry} className="space-y-5" noValidate>
            <Field label="Project path" htmlFor="p-project" error={errors.projectPath}>
              <input id="p-project" value={retry.projectPath} onChange={(e) => setRetry({ ...retry, projectPath: e.target.value })} className="field font-mono" placeholder="tech_infra/checkout-api" aria-invalid={Boolean(errors.projectPath)} />
            </Field>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="Mode" htmlFor="p-mode">
                <select id="p-mode" value={retry.mode} onChange={(e) => setRetry({ ...retry, mode: e.target.value })} className="field">
                  {REF_MODES.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Environment" htmlFor="p-env">
                <select id="p-env" value={retry.env} onChange={(e) => setRetry({ ...retry, env: e.target.value })} className="field">
                  <option value="preprod">preprod</option>
                  <option value="staging">staging</option>
                </select>
              </Field>
            </div>
            {retry.mode !== "latest" ? (
              <Field label={retry.mode === "commit" ? "Commit SHA" : retry.mode === "tag" ? "Tag" : "Branch"} htmlFor="p-ref" error={errors.ref}>
                <input id="p-ref" value={retry.ref} onChange={(e) => setRetry({ ...retry, ref: e.target.value })} className="field font-mono" aria-invalid={Boolean(errors.ref)} placeholder={retry.mode === "commit" ? "9f3ac21" : "main"} />
              </Field>
            ) : null}
            <Field label="DevOps Jira key" htmlFor="p-jira" error={errors.jiraKey} hint="SERVER, DEVOPS, SREN, INFRA, SRE or NOC">
              <input id="p-jira" value={retry.jiraKey} onChange={(e) => setRetry({ ...retry, jiraKey: e.target.value })} className="field font-mono uppercase" aria-invalid={Boolean(errors.jiraKey)} placeholder="SERVER-1234" />
            </Field>
            {notice ? <Notice tone="danger">{notice}</Notice> : null}
            <div className="flex justify-end">
              <Button type="submit">Review run</Button>
            </div>
          </form>
        </Card>

        <Card as="article" className="space-y-5">
          <div>
            <h2 className="font-display text-lg font-semibold text-foreground">Scaffold a private repository</h2>
            <p className="mt-1 text-[15px] text-muted-foreground">Creates the project with a starter pipeline and a preprod branch.</p>
          </div>
          <form onSubmit={onScaffold} className="space-y-5" noValidate>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="Group path" htmlFor="s-group" error={errors.group}>
                <input id="s-group" value={scaffold.group} onChange={(e) => setScaffold({ ...scaffold, group: e.target.value })} className="field font-mono" placeholder="tech_infra" aria-invalid={Boolean(errors.group)} />
              </Field>
              <Field label="Service name" htmlFor="s-service" error={errors.service}>
                <input id="s-service" value={scaffold.service} onChange={(e) => setScaffold({ ...scaffold, service: e.target.value })} className="field font-mono" placeholder="payments-webhook" aria-invalid={Boolean(errors.service)} />
              </Field>
            </div>
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="Owning team" htmlFor="s-team" error={errors.team}>
                <input id="s-team" value={scaffold.team} onChange={(e) => setScaffold({ ...scaffold, team: e.target.value })} className="field" aria-invalid={Boolean(errors.team)} />
              </Field>
              <Field label="DevOps Jira key" htmlFor="s-jira" error={errors.jiraKey}>
                <input id="s-jira" value={scaffold.jiraKey} onChange={(e) => setScaffold({ ...scaffold, jiraKey: e.target.value })} className="field font-mono uppercase" aria-invalid={Boolean(errors.jiraKey)} placeholder="SERVER-1234" />
              </Field>
            </div>
            <div className="flex justify-end">
              <Button type="submit" variant="outline">
                Review repository
              </Button>
            </div>
          </form>
        </Card>
      </div>

      <section aria-labelledby="receipts-heading" className="space-y-4">
        <h2 id="receipts-heading" className="font-display text-xl font-semibold text-foreground">
          Receipts
        </h2>
        {latest ? <ReceiptList receipts={[latest]} /> : null}
        <ReceiptList receipts={receipts.slice(0, 6)} />
      </section>

      <ConfirmDialog
        open={pending !== null}
        title={pending?.kind === "retry" ? "Confirm pipeline run" : "Confirm repository creation"}
        description={pending?.summary ?? ""}
        confirmLabel={pending?.kind === "retry" ? "Run pipeline" : "Create repository"}
        busy={busy}
        onConfirm={() => void run()}
        onCancel={() => setPending(null)}
      />
    </div>
  );
}
