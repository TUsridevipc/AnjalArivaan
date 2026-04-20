"use client";

/**
 * Right pane of the two-pane /mail layout.
 *
 * Loads the full thread via SWR when a thread is selected, renders the
 * messages in chronological order, and exposes the action buttons
 * (Reply / Reply all / Forward / Summarize / AI draft / Extract task).
 *
 * Keeping this component focused on orchestration + layout, and
 * delegating real work to `MailComposer` / `ExtractTaskModal` /
 * the endpoints module — this keeps the file under ~200 lines and
 * makes the handlers easy to unit-test in isolation later.
 */
import { useState } from "react";
import useSWR from "swr";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { mailApi } from "@/lib/endpoints";
import { HttpError } from "@/lib/api";
import {
  MailComposer,
  buildInitialComposer,
  type ComposerInitial,
  type ComposerMode,
} from "./mail-composer";
import { ExtractTaskModal } from "./extract-task-modal";
import { MailMessageCard } from "./mail-message-card";
import type { MailMessageOut } from "@/types/api";

export interface MailDetailPaneProps {
  accountId: number;
  threadId: string | null;
  currentUserEmail: string | null;
  currentUserId: number | null;
  onSent?: () => void;
}

export function MailDetailPane({
  accountId,
  threadId,
  currentUserEmail,
  currentUserId,
  onSent,
}: MailDetailPaneProps) {
  const { data, isLoading } = useSWR(
    threadId && accountId ? ["thread", accountId, threadId] : null,
    () => mailApi.thread(threadId!, accountId)
  );

  const [composer, setComposer] = useState<ComposerInitial | null>(null);
  const [aiBusy, setAiBusy] = useState<"summarize" | "draft" | null>(null);
  const [summary, setSummary] = useState<string | null>(null);
  const [extractOpen, setExtractOpen] = useState<{ mailId: number } | null>(
    null
  );
  const [flash, setFlash] = useState<
    | { kind: "success"; text: string }
    | { kind: "error"; text: string }
    | null
  >(null);

  if (!threadId) {
    return (
      <div className="h-full flex items-center justify-center p-8">
        <p className="text-sm text-ink-500">
          Select a message on the left to read, reply, or extract tasks.
        </p>
      </div>
    );
  }

  if (isLoading || !data) {
    return <p className="text-sm text-ink-500 p-4">Loading thread…</p>;
  }

  const messages = Array.isArray(data.messages) ? data.messages : [];
  // The "current" message for action buttons = the most recent one,
  // since that's typically what the user wants to reply to.
  const currentMessage: MailMessageOut | null =
    messages.length > 0 ? messages[messages.length - 1] : null;

  function openComposer(mode: ComposerMode, overrideBody?: string) {
    if (!currentMessage) return;
    // Prefer the full plain-text body for the quoted history — the
    // short snippet ("preview") is fine for the list view but ugly in a
    // reply. Fall back to the snippet if the body wasn't stored.
    const quoteFor = (m: MailMessageOut): string =>
      (m.body_text && m.body_text.trim()) || m.preview;
    const initial = buildInitialComposer({
      mode,
      threadId: data.thread_id,
      threadSubject: data.subject,
      userEmail: currentUserEmail,
      currentMessage: {
        id: currentMessage.id,
        from_address: currentMessage.from_address,
        to_addresses: currentMessage.to_addresses,
        preview: quoteFor(currentMessage),
        received_at: currentMessage.received_at,
      },
      allMessages: messages.map((m) => ({
        from_address: m.from_address,
        preview: quoteFor(m),
        received_at: m.received_at,
      })),
    });
    if (overrideBody) {
      initial.body = overrideBody + "\n\n" + initial.body;
    }
    setComposer(initial);
  }

  async function summarize() {
    if (!accountId || !data.thread_id) return;
    setAiBusy("summarize");
    setFlash(null);
    try {
      const r = await mailApi.summarizeThread({
        account_id: accountId,
        thread_id: data.thread_id,
      });
      setSummary(r.summary);
    } catch (e) {
      setFlash({
        kind: "error",
        text:
          e instanceof HttpError
            ? e.detail
            : "Couldn't summarize this thread.",
      });
    } finally {
      setAiBusy(null);
    }
  }

  async function draftReply() {
    if (!accountId || !data.thread_id) return;
    setAiBusy("draft");
    setFlash(null);
    try {
      const r = await mailApi.draftReply({
        account_id: accountId,
        thread_id: data.thread_id,
        tone: "formal",
      });
      // Open the composer pre-filled with the AI draft. The user reviews,
      // edits if needed, and hits Send to actually deliver via Gmail.
      openComposer("reply", r.draft_body_html);
    } catch (e) {
      setFlash({
        kind: "error",
        text:
          e instanceof HttpError
            ? e.detail
            : "Couldn't draft a reply.",
      });
    } finally {
      setAiBusy(null);
    }
  }

  const canExtract = !!currentMessage && currentUserId !== null;

  return (
    <div className="flex flex-col h-full min-h-0">
      {/* Header + actions ------------------------------------------- */}
      <div className="border-b border-ink-100 p-4">
        <div className="flex items-start justify-between gap-3 mb-3">
          <div className="min-w-0">
            <h2 className="text-base font-semibold text-ink-900 truncate">
              {data.subject || "(no subject)"}
            </h2>
            <p className="text-xs text-ink-500 mt-0.5">
              {messages.length} message{messages.length === 1 ? "" : "s"}
              {data.participants.length > 0 &&
                ` · ${data.participants.join(", ")}`}
            </p>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            variant="secondary"
            onClick={() => openComposer("reply")}
            disabled={!currentMessage}
          >
            Reply
          </Button>
          <Button
            variant="secondary"
            onClick={() => openComposer("reply_all")}
            disabled={!currentMessage}
          >
            Reply all
          </Button>
          <Button
            variant="secondary"
            onClick={() => openComposer("forward")}
            disabled={!currentMessage}
          >
            Forward
          </Button>
          {/*
            AI actions use the same ``secondary`` variant as Reply /
            Forward so users can see at a glance that these are real
            buttons. The visual separator (``ml-auto``) still groups
            them on the right to distinguish AI actions from native
            mail actions on the left.
          */}
          <div className="ml-auto flex gap-2">
            <Button
              variant="secondary"
              loading={aiBusy === "summarize"}
              onClick={summarize}
            >
              Summarize
            </Button>
            <Button
              variant="secondary"
              loading={aiBusy === "draft"}
              onClick={draftReply}
              disabled={!currentMessage}
            >
              AI draft
            </Button>
            <Button
              variant="secondary"
              onClick={() =>
                currentMessage &&
                setExtractOpen({ mailId: currentMessage.id })
              }
              disabled={!canExtract}
            >
              Extract task
            </Button>
          </div>
        </div>

        {flash?.kind === "error" && (
          <div
            role="alert"
            className="mt-3 rounded-md border border-brand-200 bg-brand-50 px-3 py-2 text-sm text-brand-800"
          >
            {flash.text}
          </div>
        )}
        {flash?.kind === "success" && (
          <div
            role="status"
            className="mt-3 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800"
          >
            {flash.text}
          </div>
        )}

        {summary && (
          <Card className="mt-3 bg-ink-50">
            <p className="label mb-1">AI summary</p>
            <p className="text-sm text-ink-800 whitespace-pre-wrap">
              {summary}
            </p>
          </Card>
        )}
      </div>

      {/* Messages list ---------------------------------------------- */}
      {/*
        Gmail-style thread rendering:
          - Only the most recent message is expanded on open, because
            that's the message the user navigated here to read.
          - Every earlier message is a collapsed one-liner the user can
            click to expand on demand.
          - Expanded bodies size to their own content height; scrolling
            happens on this outer container (``overflow-y-auto``), so the
            reader sees a single scrollbar for the whole thread.
      */}
      <div className="flex-1 overflow-y-auto p-4 space-y-2 min-h-0">
        {messages.map((m, i) => (
          <MailMessageCard
            key={m.id}
            message={m}
            defaultExpanded={i === messages.length - 1}
          />
        ))}
      </div>

      {/* Composer / modal overlays --------------------------------- */}
      {composer && (
        <MailComposer
          accountId={accountId}
          initial={composer}
          onCancel={() => setComposer(null)}
          onSent={() => {
            setComposer(null);
            setFlash({ kind: "success", text: "Message sent." });
            onSent?.();
          }}
        />
      )}

      {extractOpen && currentUserId !== null && (
        <ExtractTaskModal
          accountId={accountId}
          mailId={extractOpen.mailId}
          defaultAssigneeUserId={currentUserId}
          onClose={() => setExtractOpen(null)}
          onCreated={() => {
            setExtractOpen(null);
            setFlash({ kind: "success", text: "Task created." });
          }}
        />
      )}
    </div>
  );
}
