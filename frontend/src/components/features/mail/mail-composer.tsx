"use client";

/**
 * Inline composer for Reply / Reply All / Forward.
 *
 * Design notes
 * ------------
 * - Controlled component: the parent builds the initial draft (subject,
 *   to, body with quoted history) and passes it in. The composer only
 *   manages user edits + the submit flow.
 * - Threading metadata (``thread_id``, ``in_reply_to``, ``references``)
 *   rides along so the backend can preserve the conversation.
 * - Send is optimistic: on success we call ``onSent`` so the parent can
 *   close the drawer and (if desired) re-sync the inbox.
 * - AI-drafted body can be injected via ``initialDraft.body`` — we make
 *   no attempt to merge it with existing user edits; the parent decides
 *   whether to unmount/remount the composer when injecting.
 */
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { mailApi } from "@/lib/endpoints";
import { HttpError } from "@/lib/api";

export type ComposerMode = "reply" | "reply_all" | "forward";

export interface ComposerInitial {
  mode: ComposerMode;
  to: string[];
  cc: string[];
  subject: string;
  body: string;
  threadId: string | null;
  inReplyTo: string | null;
  references: string[];
}

export interface MailComposerProps {
  accountId: number;
  initial: ComposerInitial;
  onCancel: () => void;
  onSent: (result: { message_id: string; thread_id: string }) => void;
}

export function MailComposer({
  accountId,
  initial,
  onCancel,
  onSent,
}: MailComposerProps) {
  const [to, setTo] = useState(initial.to.join(", "));
  const [cc, setCc] = useState(initial.cc.join(", "));
  const [subject, setSubject] = useState(initial.subject);
  const [body, setBody] = useState(initial.body);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // If the parent mutates the initial payload (e.g. after AI draft fills
  // in the body), re-sync local state. We key the composer by mode+mailId
  // in the parent, so this mostly matters for the AI-draft injection path.
  useEffect(() => {
    setTo(initial.to.join(", "));
    setCc(initial.cc.join(", "));
    setSubject(initial.subject);
    setBody(initial.body);
  }, [initial]);

  function parseRecipients(raw: string): string[] {
    return raw
      .split(/[,;\n]/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  async function handleSend() {
    setError(null);
    const toList = parseRecipients(to);
    if (toList.length === 0) {
      setError("Add at least one recipient.");
      return;
    }
    setSending(true);
    try {
      const result = await mailApi.send({
        account_id: accountId,
        to: toList,
        cc: parseRecipients(cc),
        subject,
        body_text: body,
        thread_id: initial.threadId,
        in_reply_to: initial.inReplyTo,
        references: initial.references,
      });
      onSent(result);
    } catch (e) {
      setError(
        e instanceof HttpError
          ? e.detail
          : "Couldn't send — check your connection and try again."
      );
    } finally {
      setSending(false);
    }
  }

  const modeLabel: Record<ComposerMode, string> = {
    reply: "Reply",
    reply_all: "Reply all",
    forward: "Forward",
  };

  return (
    <div className="border-t border-ink-100 bg-ink-50 p-3 space-y-2">
      <div className="flex items-center justify-between">
        <p className="text-sm font-medium text-ink-900">
          {modeLabel[initial.mode]}
        </p>
        <button
          type="button"
          onClick={onCancel}
          className="text-xs text-ink-500 hover:text-ink-900"
        >
          Discard
        </button>
      </div>
      <Input
        label="To"
        value={to}
        onChange={(e) => setTo(e.target.value)}
        placeholder="comma-separated emails"
      />
      <Input
        label="Cc"
        value={cc}
        onChange={(e) => setCc(e.target.value)}
        placeholder="optional"
      />
      <Input
        label="Subject"
        value={subject}
        onChange={(e) => setSubject(e.target.value)}
      />
      <div>
        <p className="label">Body</p>
        <textarea
          className="input min-h-[180px] font-mono text-xs"
          value={body}
          onChange={(e) => setBody(e.target.value)}
        />
      </div>
      {error && (
        <p role="alert" className="text-xs text-brand-700">
          {error}
        </p>
      )}
      <div className="flex justify-end gap-2">
        <Button variant="secondary" onClick={onCancel} disabled={sending}>
          Cancel
        </Button>
        <Button onClick={handleSend} loading={sending}>
          Send
        </Button>
      </div>
    </div>
  );
}

/**
 * Build the initial composer payload for Reply / Reply All / Forward
 * given the current thread and the message being acted on.
 *
 * Exposed as a pure function so:
 * 1. The parent can decide when to mount the composer and
 * 2. Unit tests can assert the prefill logic (recipients, quoted body,
 *    subject prefixing) without mounting the component.
 */
export function buildInitialComposer(opts: {
  mode: ComposerMode;
  threadId: string;
  threadSubject: string;
  userEmail: string | null;
  currentMessage: {
    id: number;
    from_address: string;
    to_addresses: string[];
    gmail_msg_id?: string;
    preview: string;
    received_at: string;
  };
  allMessages?: { from_address: string; preview: string; received_at: string }[];
}): ComposerInitial {
  const { mode, threadId, threadSubject, userEmail, currentMessage } = opts;
  const lowerSelf = (userEmail || "").toLowerCase();
  const from = currentMessage.from_address.toLowerCase();
  const to = currentMessage.to_addresses.map((a) => a.toLowerCase());

  let composerTo: string[] = [];
  let composerCc: string[] = [];
  let subjectPrefix: string;

  if (mode === "forward") {
    subjectPrefix = "Fwd: ";
  } else if (mode === "reply_all") {
    subjectPrefix = "Re: ";
    composerTo = [from].filter((a) => a && a !== lowerSelf);
    composerCc = to.filter((a) => a && a !== lowerSelf && a !== from);
  } else {
    subjectPrefix = "Re: ";
    composerTo = [from].filter((a) => a && a !== lowerSelf);
  }

  const baseSubject = threadSubject || "";
  const subject = baseSubject.toLowerCase().startsWith(subjectPrefix.toLowerCase().trim())
    ? baseSubject
    : subjectPrefix + baseSubject;

  // Quoted history. For forward we include the whole thread; for reply
  // we quote just the message being replied to (keeps the draft short).
  const history = mode === "forward" ? opts.allMessages || [] : [currentMessage];
  const quoted = history
    .map(
      (m) =>
        `> On ${m.received_at}, ${m.from_address} wrote:\n> ${m.preview.replace(
          /\n/g,
          "\n> "
        )}`
    )
    .join("\n\n");

  const body = mode === "forward" ? `\n\n---- Forwarded message ----\n${quoted}` : `\n\n${quoted}`;

  // In-Reply-To needs the RFC 822 Message-Id from Gmail headers; we
  // don't currently store that, so we pass an empty string (threading
  // still works via ``thread_id``). The field is kept in the payload so
  // the backend has the option to look it up when available.
  return {
    mode,
    to: composerTo,
    cc: composerCc,
    subject,
    body,
    threadId,
    inReplyTo: mode === "forward" ? null : null,
    references: [],
  };
}
