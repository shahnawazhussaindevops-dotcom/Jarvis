"use client";

import { useEffect, useState, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";
import { api } from "@/lib/api";
import type { SessionUser } from "@/lib/types";
import { SidebarNav } from "@/components/SidebarNav";
import { TopBar } from "@/components/TopBar";
import { ThreeLensMark } from "@/components/ThreeLensMark";

/**
 * The signed-in frame. Checks the session once, redirects to /login when it is missing,
 * and renders the sidebar and top bar around every page.
 */
export function AppShell({ children, thinking = false }: { children: ReactNode; thinking?: boolean }) {
  const pathname = usePathname();
  const router = useRouter();
  const [user, setUser] = useState<SessionUser | null>(null);
  const [checked, setChecked] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);

  useEffect(() => {
    setCollapsed(localStorage.getItem("jarvis_nav_collapsed") === "true");
  }, []);

  useEffect(() => {
    let cancelled = false;
    api<{ user: SessionUser }>("/auth/me")
      .then((data) => {
        if (!cancelled) {
          setUser(data.user);
          setChecked(true);
        }
      })
      .catch(() => {
        if (!cancelled) router.replace("/login");
      });
    return () => {
      cancelled = true;
    };
  }, [router]);

  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  const toggleCollapsed = () => {
    setCollapsed((current) => {
      localStorage.setItem("jarvis_nav_collapsed", String(!current));
      return !current;
    });
  };

  const signOut = async () => {
    try {
      await api("/auth/logout", { method: "POST" });
    } finally {
      router.replace("/login");
    }
  };

  if (!checked || !user) {
    return (
      <div className="flex min-h-screen items-center justify-center" role="status" aria-live="polite">
        <div className="flex flex-col items-center gap-4">
          <ThreeLensMark size={72} active label="Loading Jarvis" />
          <p className="text-sm text-muted-foreground">Checking your session…</p>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen lg:flex">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-[70] focus:rounded-xl focus:bg-card focus:px-4 focus:py-2 focus:text-foreground focus:shadow-lift">
        Skip to content
      </a>
      <SidebarNav
        collapsed={collapsed}
        onToggleCollapsed={toggleCollapsed}
        mobileOpen={mobileOpen}
        onCloseMobile={() => setMobileOpen(false)}
        thinking={thinking}
      />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar pathname={pathname} user={user} onOpenNav={() => setMobileOpen(true)} onSignOut={() => void signOut()} />
        <main id="main" tabIndex={-1} className="min-w-0 flex-1 px-4 py-6 focus:outline-none md:px-8 md:py-8">
          {children}
        </main>
      </div>
    </div>
  );
}
