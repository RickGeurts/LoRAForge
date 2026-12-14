"use client";

import { useSyncExternalStore } from "react";
import { Monitor, Moon, Sun } from "lucide-react";
import {
  readThemeChoice,
  setThemeChoice,
  subscribeTheme,
  type ThemeChoice,
} from "@/lib/theme";

const OPTIONS: { value: ThemeChoice; label: string; icon: typeof Sun }[] = [
  { value: "light", label: "Light", icon: Sun },
  { value: "system", label: "System", icon: Monitor },
  { value: "dark", label: "Dark", icon: Moon },
];

/**
 * Light / system / dark switch, pinned to the top right of every page. The
 * choice is remembered on this browser; "system" (the default) follows the
 * operating system.
 */
export function ThemeSwitch() {
  const choice = useSyncExternalStore(
    subscribeTheme,
    readThemeChoice,
    () => "system" as ThemeChoice,
  );

  return (
    <div
      role="radiogroup"
      aria-label="Colour theme"
      className="fixed top-4 right-6 z-50 flex items-center gap-0.5 rounded-full border border-zinc-200 dark:border-zinc-800 bg-white/90 dark:bg-zinc-950/90 p-1 shadow-sm backdrop-blur"
    >
      {OPTIONS.map(({ value, label, icon: Icon }) => {
        const active = choice === value;
        return (
          <button
            key={value}
            type="button"
            role="radio"
            aria-checked={active}
            aria-label={label}
            title={label === "System" ? "Follow system setting" : `${label} mode`}
            onClick={() => setThemeChoice(value)}
            className={[
              "grid place-items-center h-7 w-7 rounded-full transition-colors",
              active
                ? "bg-brand-600 text-white dark:bg-brand-300 dark:text-zinc-950"
                : "text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-50 hover:bg-zinc-100 dark:hover:bg-zinc-900",
            ].join(" ")}
          >
            <Icon size={15} aria-hidden />
          </button>
        );
      })}
    </div>
  );
}
