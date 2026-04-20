"use client";

import { useSyncExternalStore } from "react";

const KEY = "aa.activeAccountId";

/**
 * Which LinkedAccount is the UI scoped to.
 *
 * Implemented as a tiny module-level store (not per-hook ``useState``) so
 * every ``useAccount()`` consumer sees the same value at the same time —
 * setting the account in the sidebar's ``AccountSwitcher`` must immediately
 * re-render the ``/mail`` page's ``<Button disabled={!accountId}>``, etc.
 *
 * No Context provider needed: ``useSyncExternalStore`` lets React subscribe
 * any component to this single source of truth.
 */

let currentId: number | null = null;
let initialized = false;
const listeners = new Set<() => void>();

function loadFromStorage(): number | null {
  if (typeof window === "undefined") return null;
  const v = window.localStorage.getItem(KEY);
  if (!v) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getSnapshot(): number | null {
  if (!initialized && typeof window !== "undefined") {
    currentId = loadFromStorage();
    initialized = true;
  }
  return currentId;
}

// SSR: always null. React will hydrate with the real value on the client.
function getServerSnapshot(): number | null {
  return null;
}

function emit(): void {
  for (const l of listeners) l();
}

/** Set the active account and persist it. Triggers every consumer to re-render. */
export function setActiveAccountId(id: number | null): void {
  currentId = id;
  initialized = true;
  if (typeof window !== "undefined") {
    if (id === null) {
      window.localStorage.removeItem(KEY);
    } else {
      window.localStorage.setItem(KEY, String(id));
    }
  }
  emit();
}

/** Read the active account. Returns null until a linked account is selected. */
export function useAccount(): {
  accountId: number | null;
  setAccountId: (id: number) => void;
} {
  const accountId = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  return { accountId, setAccountId: setActiveAccountId };
}
