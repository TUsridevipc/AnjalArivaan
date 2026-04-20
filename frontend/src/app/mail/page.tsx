"use client";

/**
 * Two-pane inbox.
 *
 * Layout
 * ------
 *   +------------------+----------------------------+
 *   |                  |                            |
 *   |   Message list   |   Selected thread detail   |
 *   |  (sort + filter) |   (reply / forward / ai)   |
 *   |                  |                            |
 *   +------------------+----------------------------+
 *
 * Selection is persisted in the URL (`?thread=<id>`) so the back button
 * works and URLs are shareable. The legacy `/mail/thread/[threadId]`
 * full-page route is still wired for deep-link / email-link scenarios.
 */
import { useState } from "react";
import useSWR from "swr";
import { useRouter, useSearchParams } from "next/navigation";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { useAccount } from "@/hooks/use-account";
import { authApi, mailApi } from "@/lib/endpoints";
import { HttpError } from "@/lib/api";
import { MailListPane, type MailListFilters } from "@/components/features/mail/mail-list-pane";
import { MailDetailPane } from "@/components/features/mail/mail-detail-pane";

export default function MailInboxPage() {
  const { accountId } = useAccount();
  const router = useRouter();
  const searchParams = useSearchParams();
  const selectedThreadId = searchParams.get("thread");

  const [urgentOnly, setUrgentOnly] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState<
    | { kind: "success"; text: string }
    | { kind: "error"; text: string }
    | null
  >(null);

  // Local state for sort/filter lives here (and not in the list pane)
  // because a future "save my default filters" feature will want to
  // persist these alongside the account preferences.
  const [filters, setFilters] = useState<MailListFilters>({
    sortDir: "desc",
    fromQuery: "",
    attachmentOnly: false,
  });

  const { data: items, isLoading, mutate } = useSWR(
    accountId ? ["mail", accountId, urgentOnly] : null,
    () =>
      mailApi.list({
        account_id: accountId!,
        is_urgent: urgentOnly || undefined,
        size: 50,
      })
  );

  const { data: me } = useSWR("me", () => authApi.me());

  async function syncNow() {
    if (!accountId || syncing) return;
    setSyncMsg(null);
    setSyncing(true);
    try {
      const r = await mailApi.sync({ account_id: accountId, max_results: 25 });
      if (r.ingested === 0 && r.skipped === 0 && r.fetched === 0) {
        setSyncMsg({
          kind: "success",
          text:
            "No messages returned from Gmail — your inbox may be empty, or OAuth scopes may be missing.",
        });
      } else {
        setSyncMsg({
          kind: "success",
          text: `Synced ${r.ingested} new, ${r.skipped} already-known${
            r.errors ? ` (${r.errors} errors)` : ""
          }.`,
        });
      }
      await mutate();
    } catch (e) {
      setSyncMsg({
        kind: "error",
        text:
          e instanceof HttpError
            ? e.detail
            : "Couldn't reach the sync service — try again in a moment.",
      });
    } finally {
      setSyncing(false);
    }
  }

  function selectThread(threadId: string) {
    // Push the new selection into the URL. ``replace`` (not ``push``)
    // so a rapid series of selections doesn't pollute history — users
    // expect the browser back button to leave /mail entirely, not
    // undo 20 row clicks.
    const params = new URLSearchParams(searchParams.toString());
    params.set("thread", threadId);
    router.replace(`/mail?${params.toString()}`);
  }

  return (
    <div className="flex flex-col h-[calc(100vh-4rem)]">
      <PageHeader
        title="Mail"
        subtitle="Two-pane triage with AI drafting and task extraction."
        action={
          <div className="flex gap-2">
            <Button
              variant={urgentOnly ? "primary" : "secondary"}
              onClick={() => setUrgentOnly((v) => !v)}
            >
              {urgentOnly ? "Showing urgent" : "All mail"}
            </Button>
            <Button
              variant="secondary"
              onClick={syncNow}
              loading={syncing}
              disabled={!accountId}
            >
              Sync now
            </Button>
          </div>
        }
      />

      {syncMsg?.kind === "success" && (
        <div
          role="status"
          className="mb-3 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800"
        >
          {syncMsg.text}
        </div>
      )}
      {syncMsg?.kind === "error" && (
        <div
          role="alert"
          className="mb-3 rounded-md border border-brand-200 bg-brand-50 px-3 py-2 text-sm text-brand-800"
        >
          {syncMsg.text}
        </div>
      )}

      {!accountId ? (
        <Card>
          <p className="text-sm text-ink-500">Link a Google account to see mail.</p>
        </Card>
      ) : (
        <div className="flex-1 min-h-0 card overflow-hidden p-0">
          <div className="grid grid-cols-1 md:grid-cols-[minmax(280px,360px)_1fr] h-full min-h-0">
            <div className="border-r border-ink-100 min-h-0 overflow-hidden">
              <MailListPane
                items={items}
                loading={isLoading}
                selectedThreadId={selectedThreadId}
                filters={filters}
                onFiltersChange={setFilters}
                onSelect={(m) => selectThread(m.thread_id)}
              />
            </div>
            <div className="min-h-0 overflow-hidden">
              <MailDetailPane
                accountId={accountId}
                threadId={selectedThreadId}
                currentUserEmail={me?.email ?? null}
                currentUserId={me?.id ?? null}
                onSent={() => void mutate()}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
