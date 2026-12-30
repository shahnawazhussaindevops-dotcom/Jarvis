"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { PanelLeftClose, PanelLeftOpen, X } from "lucide-react";
import { NAV_ITEMS } from "@/lib/nav";
import { classNames } from "@/lib/format";
import { ThreeLensMark } from "@/components/ThreeLensMark";

interface SidebarNavProps {
  collapsed: boolean;
  onToggleCollapsed: () => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
  thinking: boolean;
}

/** Desktop rail that collapses to icons. Below 1024px it becomes an overlay drawer that always shows labels. */
export function SidebarNav({ collapsed, onToggleCollapsed, mobileOpen, onCloseMobile, thinking }: SidebarNavProps) {
  const pathname = usePathname();

  const panel = (isCollapsed: boolean, isDrawer: boolean) => (
    <div className="flex h-full flex-col">
      <div className={classNames("flex items-center gap-3 border-b border-border px-4 py-4", isCollapsed && "lg:justify-center lg:px-2")}>
        <ThreeLensMark size={30} active={thinking} label="Jarvis mark" />
        <div className={classNames("min-w-0", isCollapsed && "lg:hidden")}>
          <p className="font-display text-[17px] font-semibold leading-tight text-foreground">Jarvis</p>
          <p className="truncate text-xs text-muted-foreground">Lenskart Infra</p>
        </div>
        {isDrawer ? (
          <button
            type="button"
            onClick={onCloseMobile}
            aria-label="Close navigation"
            className="focus-ring hit ml-auto rounded-xl text-muted-foreground hover:bg-muted"
          >
            <X className="mx-auto h-5 w-5" strokeWidth={1.75} aria-hidden="true" />
          </button>
        ) : null}
      </div>

      <nav aria-label="Primary" className="flex-1 space-y-1 overflow-y-auto px-2.5 py-4 scroll-thin">
        {NAV_ITEMS.map((item) => {
          const active = item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
          const Icon = item.icon;
          const hideLabel = isCollapsed;
          return (
            <Link
              key={item.href}
              href={item.href}
              aria-current={active ? "page" : undefined}
              title={hideLabel ? item.label : undefined}
              onClick={onCloseMobile}
              className={classNames(
                "focus-ring hit group relative flex items-center gap-3 rounded-xl px-3 py-2.5 font-display text-[14.5px] font-medium transition-[background-color,color,transform] duration-200 active:scale-[0.985]",
                active
                  ? "bg-muted text-foreground before:absolute before:inset-y-2.5 before:left-0 before:w-[3px] before:rounded-full before:bg-accent"
                  : "text-muted-foreground hover:bg-muted/70 hover:text-foreground",
                isCollapsed && "lg:justify-center lg:px-0"
              )}
            >
              <Icon className="h-[18px] w-[18px] shrink-0" strokeWidth={1.75} aria-hidden="true" />
              {hideLabel ? <span className="sr-only">{item.label}</span> : <span className="truncate">{item.label}</span>}
            </Link>
          );
        })}
      </nav>

      {isDrawer ? null : (
        <div className="border-t border-border p-2.5">
          <button
            type="button"
            onClick={onToggleCollapsed}
            aria-expanded={!isCollapsed}
            aria-label={isCollapsed ? "Expand navigation" : "Collapse navigation"}
            className="focus-ring hit flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-semibold text-muted-foreground transition-colors duration-200 hover:bg-muted hover:text-foreground"
          >
            {isCollapsed ? (
              <PanelLeftOpen className="h-[18px] w-[18px]" strokeWidth={1.75} aria-hidden="true" />
            ) : (
              <PanelLeftClose className="h-[18px] w-[18px]" strokeWidth={1.75} aria-hidden="true" />
            )}
            {isCollapsed ? <span className="sr-only">Expand navigation</span> : <span>Collapse</span>}
          </button>
        </div>
      )}
    </div>
  );

  return (
    <>
      <aside
        aria-label="Sidebar"
        className={classNames(
          "sticky top-0 hidden h-screen shrink-0 border-r border-border bg-card/80 backdrop-blur transition-[width] duration-200 lg:block",
          collapsed ? "w-[76px]" : "w-[248px]"
        )}
      >
        {panel(collapsed, false)}
      </aside>

      {mobileOpen ? (
        <div className="fixed inset-0 z-50 lg:hidden">
          <button type="button" aria-label="Close navigation" onClick={onCloseMobile} className="absolute inset-0 bg-background/70 backdrop-blur-sm" />
          <aside aria-label="Sidebar" className="animate-enter relative h-full w-[272px] max-w-[86vw] border-r border-border bg-card shadow-lift">
            {panel(false, true)}
          </aside>
        </div>
      ) : null}
    </>
  );
}
