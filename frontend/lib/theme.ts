// Light / dark theme. Light is the default; the switch at the top right
// flips it and the choice is remembered in localStorage on this browser.
// The operating system's setting is deliberately ignored.

export type Theme = "light" | "dark";

export const THEME_STORAGE_KEY = "loraforge-theme";
const THEME_EVENT = "loraforge-theme-change";

/**
 * Runs inline in <head> before first paint, so a saved dark theme never
 * flashes light. Keep it dependency-free: it is injected as a string.
 */
export const THEME_INIT_SCRIPT = `(function(){try{document.documentElement.classList.toggle("dark",localStorage.getItem(${JSON.stringify(
  THEME_STORAGE_KEY,
)})==="dark");}catch(e){}})();`;

export function readTheme(): Theme {
  try {
    return localStorage.getItem(THEME_STORAGE_KEY) === "dark" ? "dark" : "light";
  } catch {
    return "light";
  }
}

export function setTheme(theme: Theme): void {
  try {
    localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch {
    // Storage can be unavailable (private mode); the choice then lasts for
    // this page only.
  }
  document.documentElement.classList.toggle("dark", theme === "dark");
  window.dispatchEvent(new Event(THEME_EVENT));
}

/** Subscribe to theme changes made in this tab or in another tab. */
export function subscribeTheme(onChange: () => void): () => void {
  const onStorage = (event: StorageEvent) => {
    if (event.key !== THEME_STORAGE_KEY) return;
    document.documentElement.classList.toggle("dark", readTheme() === "dark");
    onChange();
  };
  window.addEventListener(THEME_EVENT, onChange);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(THEME_EVENT, onChange);
    window.removeEventListener("storage", onStorage);
  };
}
