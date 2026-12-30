"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

/**
 * Theme and motion preferences. Stored in localStorage only, never sent to the server.
 * Night (the Beam dark theme) is the default. Day is the same design in light colours.
 * The first paint is set by an inline script in the root layout, so there is no flash.
 */

export type Theme = "dark" | "light";

interface PreferencesValue {
  theme: Theme;
  toggleTheme: () => void;
  motionPaused: boolean;
  toggleMotion: () => void;
  reducedMotion: boolean;
  /** True when the 3D mark and transitions should animate. */
  motionOn: boolean;
}

/** New key, so a theme saved by an earlier build cannot change the look. */
export const THEME_KEY = "jarvis_theme_v2";
const MOTION_KEY = "jarvis_motion_paused";

const PreferencesContext = createContext<PreferencesValue | null>(null);

export function PreferencesProvider({ children }: { children: ReactNode }) {
  const [theme, setTheme] = useState<Theme>("dark");
  const [motionPaused, setMotionPaused] = useState(false);
  const [reducedMotion, setReducedMotion] = useState(false);

  useEffect(() => {
    setTheme(localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark");
    setMotionPaused(localStorage.getItem(MOTION_KEY) === "true");

    const query = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReducedMotion(query.matches);
    sync();
    query.addEventListener("change", sync);
    return () => query.removeEventListener("change", sync);
  }, []);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    document.documentElement.style.colorScheme = theme;
  }, [theme]);

  useEffect(() => {
    document.documentElement.classList.toggle("motion-paused", motionPaused);
  }, [motionPaused]);

  const toggleTheme = useCallback(() => {
    setTheme((current) => {
      const next: Theme = current === "dark" ? "light" : "dark";
      localStorage.setItem(THEME_KEY, next);
      return next;
    });
  }, []);

  const toggleMotion = useCallback(() => {
    setMotionPaused((current) => {
      localStorage.setItem(MOTION_KEY, String(!current));
      return !current;
    });
  }, []);

  const value = useMemo<PreferencesValue>(
    () => ({
      theme,
      toggleTheme,
      motionPaused,
      toggleMotion,
      reducedMotion,
      motionOn: !motionPaused && !reducedMotion,
    }),
    [theme, toggleTheme, motionPaused, toggleMotion, reducedMotion]
  );

  return <PreferencesContext.Provider value={value}>{children}</PreferencesContext.Provider>;
}

export function usePreferences(): PreferencesValue {
  const value = useContext(PreferencesContext);
  if (!value) throw new Error("usePreferences must be used inside PreferencesProvider.");
  return value;
}
