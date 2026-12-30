import { formatRelative } from "@/lib/format";
import type { Receipt, ReceiptStatus } from "@/lib/types";
import { Badge, EmptyState, type Tone } from "@/components/ui";

const STATUS: Record<ReceiptStatus, { label: string; tone: Tone }> = {
  triggered: { label: "Triggered", tone: "success" },
  created: { label: "Created", tone: "success" },
  retried: { label: "Retried", tone: "success" },
  dry_run: { label: "Dry run", tone: "info" },
  staging_simulated: { label: "Simulated", tone: "warn" },
  blocked: { label: "Blocked", tone: "danger" },
  failed: { label: "Failed", tone: "danger" },
};

/** An auditable record of a governed action. Shows exactly which variables were sent. */
export function ReceiptCard({ receipt }: { receipt: Receipt }) {
  const status = STATUS[receipt.status];
  return (
    <article className="animate-enter rounded-2xl border border-border bg-card p-5 shadow-card" aria-labelledby={`receipt-${receipt.id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={status.tone}>{status.label}</Badge>
        <span className="font-mono text-xs text-muted-foreground">Receipt {receipt.id}</span>
        <span className="ml-auto text-xs text-muted-foreground">{formatRelative(receipt.createdAt)}</span>
      </div>
      <h3 id={`receipt-${receipt.id}`} className="mt-3 font-display text-base font-semibold text-foreground">
        {receipt.title}
      </h3>
      <p className="mt-1 text-[15px] leading-6 text-muted-foreground">{receipt.detail}</p>
      {receipt.url ? (
        <a href={receipt.url} target="_blank" rel="noopener noreferrer" className="focus-ring mt-2 inline-block rounded-sm text-sm font-semibold text-secondary underline underline-offset-4">
          Open in the source system
        </a>
      ) : null}
      {Object.keys(receipt.variables).length > 0 ? (
        <dl className="mt-4 grid grid-cols-1 gap-x-4 gap-y-2 rounded-xl bg-muted/60 p-3 font-mono text-[12.5px] sm:grid-cols-[max-content_1fr]">
          {Object.entries(receipt.variables).map(([key, value]) => (
            <div key={key} className="contents">
              <dt className="text-muted-foreground">{key}</dt>
              <dd className="break-all text-foreground">{value || "(empty)"}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      <p className="mt-3 text-xs text-muted-foreground">Requested by {receipt.actor}</p>
    </article>
  );
}

export function ReceiptList({ receipts, empty = "No actions yet. Confirmed actions appear here with their receipts." }: { receipts: Receipt[]; empty?: string }) {
  if (receipts.length === 0) {
    return <EmptyState title="No receipts yet">{empty}</EmptyState>;
  }
  return <div className="space-y-3">{receipts.map((receipt) => <ReceiptCard key={receipt.id} receipt={receipt} />)}</div>;
}
