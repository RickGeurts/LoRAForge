"use client";

import { useSyncExternalStore } from "react";
import { Moon, Sun } from "lucide-react";
import { readTheme, setTheme, subscribeTheme, type Theme } from "@/lib/theme";

/**
 * Light / dark switch, pinned to the top right of every page. Light is the
 * default; the choice is remembered on this browser.
 */
export function ThemeSwitch() {
  const theme = useSyncExternalStore(
    subscribeTheme,
    readTheme,
    () => "light" as Theme,
  );
  const dark = theme === "dark";

  return (
    <button
      type="button"
      role="switch"
      aria-checked={dark}
      aria-label="Dark mode"
      title={dark ? "Switch to light mode" : "Switch to dark mode"}
      onClick={() => setTheme(dark ? "light" : "dark")}
      className="fixed top-4 right-6 z-50 flex items-center gap-1 rounded-full border border-zinc-200 dark:border-zinc-800 bg-white/90 dark:bg-zinc-950/90 p-1 shadow-sm backdrop-blur"
    >
      <span
        className={[
          "grid place-items-center h-7 w-7 rounded-full transition-colors",
          dark
            ? "text-zinc-400"
            : "bg-brand-600 text-white",
        ].join(" ")}
      >
        <Sun size={15} aria-hidden />
      </span>
      <span
        className={[
          "grid place-items-center h-7 w-7 rounded-full transition-colors",
          dark ? "bg-brand-300 text-zinc-950" : "text-zinc-500",
        ].join(" ")}
      >
        <Moon size={15} aria-hidden />
      </span>
    </button>
  );
}
