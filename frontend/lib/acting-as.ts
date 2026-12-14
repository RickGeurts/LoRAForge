"use client";

import { useCallback, useSyncExternalStore } from "react";

// There is no auth system (local-first, by design), so the analyst says
// who they are once and the app sends that name as the initiator of a
// run, the person voiding one, or the person changing an adapter's
// status. It is a name, not an identity: the record says who claimed to
// act, and the four-eyes check compares names.
const KEY = "lf_acting_as";
const EVENT = "lf-acting-as";

function read(): string {
  try {
    return window.localStorage.getItem(KEY) ?? "";
  } catch {
    return "";
  }
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener("storage", onChange);
  window.addEventListener(EVENT, onChange);
  return () => {
    window.removeEventListener("storage", onChange);
    window.removeEventListener(EVENT, onChange);
  };
}

export function useActingAs(): [string, (name: string) => void] {
  const name = useSyncExternalStore(subscribe, read, () => "");
  const set = useCallback((next: string) => {
    try {
      window.localStorage.setItem(KEY, next);
    } catch {
      // Private mode or storage disabled: the name lasts for this page only.
    }
    window.dispatchEvent(new Event(EVENT));
  }, []);
  return [name, set];
}
