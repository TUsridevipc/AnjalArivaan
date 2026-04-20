"use client";

/**
 * One message inside a thread.
 *
 * Behavior mirrors Gmail:
 *   • Clicking the header toggles the message between collapsed and
 *     expanded.
 *   • Collapsed rows show just ``from · date · short preview`` on a
 *     single line — useful when a long thread has 10+ replies and you
 *     just want to skim who's spoken.
 *   • Expanded rows show To/Cc + the full HTML/text body via
 *     ``MailBodyView`` (which sizes the iframe to fit its content).
 *
 * The parent owns the "which message starts expanded" decision — see
 * ``MailDetailPane`` which expands only the most recent message by
 * default, matching the user's expectation that the new reply is what
 * they're actually trying to read.
 */
import { useState } from "react";
import { Card } from "@/components/ui/card";
import { fmtDate } from "@/lib/format";
import { cn } from "@/lib/cn";
import { MailBodyView } from "./mail-body-view";
import type { MailMessageOut } from "@/types/api";

export interface MailMessageCardProps {
  message: MailMessageOut;
  defaultExpanded?: boolean;
}

export function MailMessageCard({
  message,
  defaultExpanded = false,
}: MailMessageCardProps) {
  const [expanded, setExpanded] = useState(defaultExpanded);

  return (
    <Card className="p-0 overflow-hidden">
      {/* Clickable header — whole row is the toggle target so the hit
          area is generous even on mobile. */}
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className={cn(
          "w-full text-left px-4 py-3 flex items-center gap-3 hover:bg-ink-50 transition",
          expanded && "border-b border-ink-100"
        )}
        aria-expanded={expanded}
        aria-label={expanded ? "Collapse message" : "Expand message"}
      >
        <span
          aria-hidden="true"
          className={cn(
            "text-ink-400 transition-transform text-xs",
            expanded && "rotate-90"
          )}
        >
          ▶
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 min-w-0">
            <p className="text-sm font-medium text-ink-900 truncate">
              {message.from_address}
            </p>
            {!expanded && (
              <p className="text-xs text-ink-500 truncate flex-1">
                — {message.preview}
              </p>
            )}
          </div>
          {expanded && (
            <p className="text-xs text-ink-600 mt-0.5 truncate">
              To: {message.to_addresses.join(", ")}
            </p>
          )}
        </div>
        <p className="text-xs text-ink-500 whitespace-nowrap shrink-0">
          {fmtDate(message.received_at)}
        </p>
      </button>

      {/* Body — rendered only when expanded so collapsed iframes don't
          all fire a load event on thread open. */}
      {expanded && (
        <div className="p-4">
          <MailBodyView
            html={message.body_html}
            text={message.body_text}
            fallback={message.preview}
          />
        </div>
      )}
    </Card>
  );
}
