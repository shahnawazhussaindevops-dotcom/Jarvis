import Link from "next/link";
import { ArrowUpRight, GitBranch, KeyRound, Plug, ShieldCheck, Siren, Ticket, type LucideIcon } from "lucide-react";
import type { Handoff, HandoffKind } from "@/lib/types";

const ICONS: Record<HandoffKind, LucideIcon> = {
  access: KeyRound,
  jira: Ticket,
  pipeline: GitBranch,
  oncall: Siren,
  ccb: ShieldCheck,
  mcp: Plug,
};

/** A governed next step Jarvis suggests. It links to the page where the action is confirmed. */
export function HandoffCard({ handoff }: { handoff: Handoff }) {
  const Icon = ICONS[handoff.kind];
  return (
    <Link
      href={handoff.href}
      className="focus-ring group flex items-start gap-3 rounded-2xl border border-border bg-card p-4 shadow-card transition-[border-color,transform,box-shadow] duration-200 hover:-translate-y-px hover:border-secondary/50 hover:shadow-lift"
    >
      <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary dark:bg-secondary/15 dark:text-secondary">
        <Icon className="h-[18px] w-[18px]" strokeWidth={1.75} aria-hidden="true" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5 font-display text-[15px] font-semibold text-foreground">
          {handoff.label}
          <ArrowUpRight className="h-4 w-4 text-muted-foreground transition-transform duration-200 group-hover:translate-x-0.5 group-hover:-translate-y-0.5" strokeWidth={1.75} aria-hidden="true" />
        </span>
        <span className="mt-0.5 block text-sm leading-6 text-muted-foreground">{handoff.reason}</span>
      </span>
    </Link>
  );
}
