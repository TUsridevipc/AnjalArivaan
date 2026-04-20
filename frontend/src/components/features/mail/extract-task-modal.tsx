"use client";

/**
 * "Extract task" modal.
 *
 * Flow
 * ----
 * 1. On open, POST /ai/extract_task with (account_id, mail_id).
 * 2. Show the LLM-suggested {title, description, assignee, due_at} in
 *    editable fields + a confidence badge.
 * 3. On "Create task", POST /tasks with the edited values.
 * 4. Close and surface success to the parent.
 *
 * The LLM can return a low-confidence guess when the email is purely
 * informational — we surface that so the user knows to double-check.
 */
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { aiApi, tasksApi } from "@/lib/endpoints";
import { HttpError } from "@/lib/api";
import type { ExtractedTaskOut } from "@/types/api";

export interface ExtractTaskModalProps {
  accountId: number;
  mailId: number;
  defaultAssigneeUserId: number;
  onClose: () => void;
  onCreated: (taskId: number) => void;
}

export function ExtractTaskModal({
  accountId,
  mailId,
  defaultAssigneeUserId,
  onClose,
  onCreated,
}: ExtractTaskModalProps) {
  const [extracted, setExtracted] = useState<ExtractedTaskOut | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [dueAt, setDueAt] = useState("");
  const [saving, setSaving] = useState(false);

  // Kick off the extraction as soon as the modal mounts. Run once per
  // (accountId, mailId) — re-extracting on every re-render would burn
  // LLM budget for no reason.
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    aiApi
      .extractTask({ account_id: accountId, mail_id: mailId })
      .then((r) => {
        if (cancelled) return;
        setExtracted(r);
        setTitle(r.title);
        setDescription(r.description);
        // Convert ISO → local datetime-input format (YYYY-MM-DDTHH:mm)
        setDueAt(r.due_at ? r.due_at.slice(0, 16) : "");
      })
      .catch((e) => {
        if (cancelled) return;
        setError(
          e instanceof HttpError
            ? e.detail
            : "Couldn't extract a task from this email."
        );
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [accountId, mailId]);

  async function handleCreate() {
    if (!title.trim()) {
      setError("Title is required.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const task = await tasksApi.createFromExtraction({
        assignee_user_id:
          extracted?.suggested_assignee_user_id ?? defaultAssigneeUserId,
        subject: title.trim(),
        description: description.trim(),
        due_at: dueAt ? new Date(dueAt).toISOString() : null,
        source_mail_id: mailId,
      });
      onCreated(task.id);
    } catch (e) {
      setError(
        e instanceof HttpError
          ? e.detail
          : "Couldn't create the task. Try again."
      );
    } finally {
      setSaving(false);
    }
  }

  const confidenceTone =
    (extracted?.confidence ?? 0) >= 0.7
      ? "text-emerald-700"
      : (extracted?.confidence ?? 0) >= 0.4
      ? "text-amber-700"
      : "text-ink-500";

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Extract task from email"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onClick={(e) => {
        // Click-outside to close, but don't swallow clicks inside the panel.
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="card w-full max-w-lg max-h-[90vh] overflow-y-auto">
        <div className="flex items-start justify-between mb-3">
          <div>
            <h2 className="text-lg font-semibold text-ink-900">
              Create task from email
            </h2>
            {extracted && (
              <p className={`text-xs mt-0.5 ${confidenceTone}`}>
                AI confidence: {(extracted.confidence * 100).toFixed(0)}%
                {extracted.confidence < 0.4 &&
                  " — please review before creating."}
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-ink-500 hover:text-ink-900"
            aria-label="Close"
          >
            ✕
          </button>
        </div>

        {loading && (
          <p className="text-sm text-ink-500 py-6 text-center">
            Asking the LLM to read this email…
          </p>
        )}

        {!loading && (
          <div className="space-y-3">
            <Input
              label="Title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
            <div>
              <label className="label">Description</label>
              <textarea
                className="input min-h-[100px] text-sm"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </div>
            <Input
              label="Due date (optional)"
              type="datetime-local"
              value={dueAt}
              onChange={(e) => setDueAt(e.target.value)}
            />
            {extracted?.suggested_assignee_email &&
              !extracted.suggested_assignee_user_id && (
                <p className="text-xs text-amber-700">
                  Suggested assignee {extracted.suggested_assignee_email}
                  {" "}isn't a registered user — the task will be assigned
                  to you instead.
                </p>
              )}
            {error && (
              <p role="alert" className="text-xs text-brand-700">
                {error}
              </p>
            )}
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="secondary" onClick={onClose} disabled={saving}>
                Cancel
              </Button>
              <Button onClick={handleCreate} loading={saving}>
                Create task
              </Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
