import { GitBranch, KeyRound, MessageSquare, Plug, ShieldCheck, Siren, Ticket } from "lucide-react";
import type { LucideIcon } from "lucide-react";

export interface NavItem {
  href: string;
  label: string;
  description: string;
  icon: LucideIcon;
}

export const NAV_ITEMS: NavItem[] = [
  { href: "/", label: "Ask Jarvis", description: "Questions, diagnostics and handoffs", icon: MessageSquare },
  { href: "/access", label: "Access", description: "GitLab, SigNoz and AWS grants", icon: KeyRound },
  { href: "/oncall", label: "On-call", description: "Shifts and service owners", icon: Siren },
  { href: "/jira", label: "Jira", description: "Raise and search Tech Infra tasks", icon: Ticket },
  { href: "/pipelines", label: "Pipelines", description: "Preprod runs and repo scaffolding", icon: GitBranch },
  { href: "/ccb", label: "CCB", description: "Change windows and approvals", icon: ShieldCheck },
  { href: "/mcps", label: "Integrations", description: "Read-only connectors and probes", icon: Plug },
];

export function titleFor(pathname: string): string {
  if (pathname === "/") return "Ask Jarvis";
  const match = NAV_ITEMS.find((item) => item.href !== "/" && pathname.startsWith(item.href));
  return match?.label ?? "Jarvis";
}
