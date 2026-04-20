"use client";

import { useEffect } from "react";
import useSWR from "swr";
import { accountsApi } from "@/lib/endpoints";
import { useAccount } from "@/hooks/use-account";

export function AccountSwitcher() {
  const { data: accounts, isLoading } = useSWR(
    "/api/v1/accounts",
    accountsApi.list
  );
  const { accountId, setAccountId } = useAccount();

  // Auto-select the first ACTIVE account on load if the user has none
  // persisted yet. Without this, the <select> would *display* the first
  // account pre-selected while the store kept returning null — leaving
  // every "Sync now" / inbox fetch disabled because no account_id was set.
  // We compare case-insensitively because the backend emits the StrEnum
  // in lowercase ("active") but older code paths used "ACTIVE".
  useEffect(() => {
    if (accountId !== null) return;
    if (!accounts || accounts.length === 0) return;
    const active =
      accounts.find((a) => a.status.toUpperCase() === "ACTIVE") ?? accounts[0];
    if (active) setAccountId(active.id);
  }, [accountId, accounts, setAccountId]);

  if (isLoading) {
    return <p className="text-xs text-ink-500 px-2">Loading accounts…</p>;
  }

  if (!accounts || accounts.length === 0) {
    return (
      <div className="px-2">
        <p className="text-xs text-ink-500 mb-2">No linked Google account</p>
        <a href="/settings" className="text-xs text-brand-600 hover:underline">
          Link one in Settings →
        </a>
      </div>
    );
  }

  return (
    <div className="px-2">
      <label htmlFor="acct" className="block text-xs text-ink-500 mb-1">
        Linked account
      </label>
      <select
        id="acct"
        className="w-full text-sm border border-ink-300 rounded-md px-2 py-1.5 bg-surface text-ink-900"
        value={accountId ?? accounts[0]?.id}
        onChange={(e) => setAccountId(Number(e.target.value))}
      >
        {accounts.map((a) => (
          <option key={a.id} value={a.id}>
            {a.google_email}
            {a.status !== "ACTIVE" ? ` (${a.status.toLowerCase()})` : ""}
          </option>
        ))}
      </select>
    </div>
  );
}
