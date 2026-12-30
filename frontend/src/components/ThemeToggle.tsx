"use client";

import { Moon, Sun } from "lucide-react";
import { usePreferences } from "@/lib/preferences";
import { classNames } from "@/lib/format";

/**
 * Day and night switch. The track and the glow follow the time of day: a warm pale sky for day,
 * a deep navy with a pale moon-blue glow for night. The knob slides and the sun and moon trade places.
 * Motion is calm and is disabled by the global reduced-motion rule.
 */
export function ThemeToggle({ className }: { className?: string }) {
  const { theme, toggleTheme } = usePreferences();
  const day = theme === "light";

  return (
    <button
      type="button"
      role="switch"
      aria-checked={day}
      aria-label={day ? "Day theme. Switch to night" : "Night theme. Switch to day"}
      title={day ? "Switch to night" : "Switch to day"}
      onClick={toggleTheme}
      className={classNames(
        "focus-ring hit group relative inline-flex w-[68px] cursor-pointer items-center rounded-full border p-1 transition-colors duration-300",
        day ? "border-[#CFD9E8] bg-[#DCE7F7]" : "border-[#263248] bg-[#0B0F1C]",
        className
      )}
    >
      <span
        aria-hidden="true"
        className={classNames(
          "pointer-events-none absolute inset-0 rounded-full transition-opacity duration-500",
          day
            ? "bg-[radial-gradient(circle_at_22%_50%,rgba(255,190,70,0.30),transparent_62%)]"
            : "bg-[radial-gradient(circle_at_80%_50%,rgba(128,166,255,0.22),transparent_62%)]"
        )}
      />
      <span
        aria-hidden="true"
        className={classNames(
          "relative flex h-9 w-9 items-center justify-center rounded-full shadow-sm transition-[transform,background-color,color] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)]",
          day ? "translate-x-0 bg-[#FFFFFF] text-[#D9921A]" : "translate-x-[28px] bg-[#1A2336] text-[#9FB8FF]"
        )}
      >
        <Sun
          className={classNames(
            "absolute h-4 w-4 transition-[transform,opacity] duration-500 ease-[cubic-bezier(0.22,1,0.36,1)]",
            day ? "rotate-0 scale-100 opacity-100" : "rotate-90 scale-50 opacity-0"
          )}
          strokeWidth={1.9}
        />
        <Moon
          className={classNames(
            "absolute h-4 w-4 transition-[transform,opacity] duration-500 ease-[cubic-bezier(0.22,1,0.36,1)]",
            day ? "-rotate-90 scale-50 opacity-0" : "rotate-0 scale-100 opacity-100"
          )}
          strokeWidth={1.9}
        />
      </span>
    </button>
  );
}
