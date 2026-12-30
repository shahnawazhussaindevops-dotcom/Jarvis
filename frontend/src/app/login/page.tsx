"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ThreeLensMark } from "@/components/ThreeLensMark";
import LoginView from "@/components/auth/LoginView";
import { ThemeToggle } from "@/components/ThemeToggle";
import type { AuthPhase } from "@/components/auth/BeamStage";
import { api, errorText } from "@/lib/api";
import type { AuthConfig, SessionUser } from "@/lib/types";

const LOGIN_ERRORS: Record<string, string> = {
  state: "The sign-in request expired or was tampered with. Try again.",
  code: "Google did not return a sign-in code. Try again.",
  token: "Google sign-in could not be completed. Try again.",
  domain: "Sign in with a Lenskart company account (@lenskart.com or @lenskart.in).",
};

/**
 * Each stage holds at least this long, so its pulse of light can fall and ring the floor
 * before the next stage starts. The requests themselves finish in about 100 ms.
 */
const STAGE_MS = 1000;
/** The success tick stays on screen this long before the app opens. */
const WELCOME_HOLD_MS = 1800;
/** The login fades out over this long, so the app arrives as a change of view, not a cut. */
const FADE_OUT_MS = 500;

const wait = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));
/** Waits until at least `minMs` has passed since `startedAt`. */
const holdUntil = async (startedAt: number, minMs: number) => {
  const left = minMs - (Date.now() - startedAt);
  if (left > 0) await wait(left);
};

/**
 * Single sign-in button. Google SSO when the backend has it configured; otherwise the
 * one-click dev sign-in (local and staging only). Beam steps follow real requests:
 * step 0 = sign-in request running, step 1 = session issued, step 2 = session verified.
 */
export default function LoginPage() {
  const router = useRouter();
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [phase, setPhase] = useState<AuthPhase>("idle");
  const [step, setStep] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [leaving, setLeaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const code = new URLSearchParams(window.location.search).get("error");
    if (code) setError(LOGIN_ERRORS[code] ?? "Sign-in failed. Try again.");

    // Already signed in: go straight to the app.
    api<{ user: SessionUser }>("/auth/me")
      .then(() => {
        if (!cancelled) router.replace("/");
      })
      .catch(() => undefined);

    api<AuthConfig>("/auth/config")
      .then((loaded) => {
        if (!cancelled) setConfig(loaded);
      })
      .catch(() => {
        if (!cancelled) setError("Jarvis could not load sign-in options. Check that the backend is running.");
      });

    return () => {
      cancelled = true;
    };
  }, [router]);

  const unavailable = config !== null && !config.google && !config.devLogin && !config.demoLogin;

  const signInWithGoogle = () => {
    setPhase("auth");
    setStep(0);
    // Full-page redirect to Google. The callback lands on / with a session cookie set.
    window.location.assign("/api/auth/google/start");
  };

  // Dev and demo sessions share the same stages: request, session issued, session verified.
  // Each stage is paced to a visible length; the tick and welcome then play before the app opens.
  const signInWithSession = async (endpoint: "/auth/dev-login" | "/auth/demo-login") => {
    setError(null);
    setPhase("auth");
    setStep(0);
    try {
      const requestStart = Date.now();
      await api(endpoint, { method: "POST", body: {} });
      await holdUntil(requestStart, STAGE_MS);
      setStep(1);

      const sessionStart = Date.now();
      await api("/auth/me");
      await holdUntil(sessionStart, STAGE_MS);
      setStep(2);

      await holdUntil(Date.now(), STAGE_MS);
      setPhase("done");
      await wait(WELCOME_HOLD_MS);
      setLeaving(true);
      await wait(FADE_OUT_MS);
      router.replace("/");
    } catch (err) {
      setLeaving(false);
      setPhase("idle");
      setStep(0);
      setError(errorText(err));
    }
  };

  const onSignIn = () => {
    if (config?.google) {
      signInWithGoogle();
      return;
    }
    if (config?.devLogin) {
      void signInWithSession("/auth/dev-login");
      return;
    }
    if (config?.demoLogin) {
      void signInWithSession("/auth/demo-login");
    }
  };

  const logo = (
    <>
      <ThreeLensMark size={30} label="Jarvis" />
      <span className="font-display text-[20px] font-semibold tracking-tight text-foreground">Jarvis</span>
    </>
  );

  const visibleError = error ?? (unavailable ? "Sign-in is not configured on this environment." : null);

  return (
    <LoginView
      phase={phase}
      step={step}
      leaving={leaving}
      action={<ThemeToggle />}
      onSignIn={onSignIn}
      logo={logo}
      buttonLabel="Company sign in"
      disabled={config === null || unavailable}
      error={visibleError}
    />
  );
}
