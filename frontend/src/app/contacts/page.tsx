"use client";

/**
 * Contacts page — local CRUD + two-way sync with Google Contacts.
 *
 * The "Connect Google Contacts" button is the primary action: it triggers a
 * full pull from the People API for the active linked account. After the
 * first pull, the same button reads "Sync now" — semantics are unchanged
 * (idempotent re-sync), only the label adapts so a fresh user sees a clear
 * call-to-action.
 *
 * Edits and deletes mirror to Google as soon as they're saved (see
 * `ContactsService.update` / `delete`). When the backend returns a 502 with
 * a structured `code`, we surface the message verbatim so the user can act
 * (e.g. relink the account if the refresh token has been revoked).
 */
import { useMemo, useState } from "react";
import useSWR from "swr";
import { PageHeader } from "@/components/layout/page-header";
import { Card, CardHeader } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAccount } from "@/hooks/use-account";
import { contactsApi } from "@/lib/endpoints";
import { HttpError } from "@/lib/api";
import type { ContactOut } from "@/types/api";

type Toast =
  | { kind: "success"; text: string }
  | { kind: "error"; text: string };

export default function ContactsPage() {
  const { accountId } = useAccount();
  const [q, setQ] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [editing, setEditing] = useState<ContactOut | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [toast, setToast] = useState<Toast | null>(null);

  const { data, mutate, isLoading } = useSWR(
    accountId ? ["contacts", accountId] : null,
    () => contactsApi.list(accountId!)
  );

  // "Connect" the first time, "Sync now" thereafter — same endpoint either way.
  const syncLabel = useMemo(() => {
    const anyLinked = (data ?? []).some((c) => !!c.google_resource_name);
    return anyLinked ? "Sync now" : "Connect Google Contacts";
  }, [data]);

  async function handleSync() {
    if (!accountId || syncing) return;
    setToast(null);
    setSyncing(true);
    try {
      const r = await contactsApi.sync(accountId);
      const parts = [
        `${r.created} new`,
        `${r.updated} updated`,
        `${r.unchanged} unchanged`,
      ];
      if (r.errors > 0) parts.push(`${r.errors} errors`);
      setToast({
        kind: "success",
        text:
          r.fetched === 0
            ? "Google returned 0 contacts — your address book may be empty, or the People API scope wasn't granted. Try relinking the account."
            : `Synced ${r.fetched} contacts (${parts.join(", ")}).`,
      });
      await mutate();
    } catch (e) {
      setToast({
        kind: "error",
        text:
          e instanceof HttpError
            ? e.detail
            : "Couldn't reach the contacts sync service — try again in a moment.",
      });
    } finally {
      setSyncing(false);
    }
  }

  async function handleDelete(c: ContactOut) {
    if (!accountId) return;
    const ok = window.confirm(
      `Delete ${c.display_name}? ${
        c.google_resource_name
          ? "This also removes the contact from Google."
          : "This is a local-only contact."
      }`
    );
    if (!ok) return;
    setToast(null);
    try {
      await contactsApi.remove(accountId, c.id);
      setToast({ kind: "success", text: `Deleted ${c.display_name}.` });
      await mutate();
    } catch (e) {
      setToast({
        kind: "error",
        text:
          e instanceof HttpError
            ? e.detail
            : "Couldn't delete the contact — try again in a moment.",
      });
    }
  }

  const filtered = (data ?? []).filter(
    (c) =>
      !q ||
      c.display_name.toLowerCase().includes(q.toLowerCase()) ||
      c.email.toLowerCase().includes(q.toLowerCase()) ||
      (c.organization || "").toLowerCase().includes(q.toLowerCase())
  );

  return (
    <>
      <PageHeader
        title="Contacts"
        subtitle="University people & vendors — synced two-way with Google Contacts."
        action={
          <div className="flex gap-2">
            <Button
              variant="secondary"
              onClick={handleSync}
              loading={syncing}
              disabled={!accountId}
            >
              {syncLabel}
            </Button>
            <Button
              onClick={() => {
                setEditing(null);
                setShowForm((v) => !v);
              }}
              disabled={!accountId}
            >
              {showForm && !editing ? "Close" : "Add contact"}
            </Button>
          </div>
        }
      />

      {toast?.kind === "success" && (
        <div
          role="status"
          className="mb-3 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800"
        >
          {toast.text}
        </div>
      )}
      {toast?.kind === "error" && (
        <div
          role="alert"
          className="mb-3 rounded-md border border-brand-200 bg-brand-50 px-3 py-2 text-sm text-brand-800"
        >
          {toast.text}
        </div>
      )}

      {(showForm || editing) && (
        <ContactForm
          accountId={accountId}
          initial={editing}
          onCancel={() => {
            setEditing(null);
            setShowForm(false);
          }}
          onSaved={() => {
            setEditing(null);
            setShowForm(false);
            mutate();
          }}
          onError={(text) => setToast({ kind: "error", text })}
        />
      )}

      <Input
        placeholder="Search by name, email, organization…"
        value={q}
        onChange={(e) => setQ(e.target.value)}
        className="mb-4"
      />

      {!accountId && (
        <Card>
          <p className="text-sm text-ink-500">
            Link a Google account to manage contacts.
          </p>
        </Card>
      )}

      {accountId && isLoading && (
        <p className="text-sm text-ink-500">Loading…</p>
      )}

      {accountId && !isLoading && filtered.length === 0 && (
        <Card>
          <p className="text-sm text-ink-500">
            {q
              ? "No contacts match your search."
              : `No contacts yet. Click "${syncLabel}" to pull them from Google.`}
          </p>
        </Card>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {filtered.map((c) => (
          <Card key={c.id}>
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="font-medium text-ink-900 truncate">
                  {c.display_name}
                </p>
                <p className="text-sm text-ink-600 truncate">{c.email}</p>
                {c.phone_e164 && (
                  <p className="text-sm text-ink-600">{c.phone_e164}</p>
                )}
                {(c.title || c.organization) && (
                  <p className="text-xs text-ink-500 mt-1">
                    {[c.title, c.organization].filter(Boolean).join(" · ")}
                  </p>
                )}
                {c.relationship && (
                  <p className="text-xs text-brand-600 mt-1">
                    #{c.relationship}
                  </p>
                )}
                {c.note && (
                  <p className="text-xs text-ink-500 mt-2 italic">{c.note}</p>
                )}
                <p className="text-[11px] text-ink-400 mt-2">
                  {c.google_resource_name
                    ? "Linked with Google"
                    : "Local only — will push on next sync"}
                </p>
              </div>
              <div className="flex flex-col gap-1 shrink-0">
                <Button
                  variant="ghost"
                  onClick={() => {
                    setShowForm(false);
                    setEditing(c);
                  }}
                >
                  Edit
                </Button>
                <Button variant="ghost" onClick={() => handleDelete(c)}>
                  Delete
                </Button>
              </div>
            </div>
          </Card>
        ))}
      </div>
    </>
  );
}

// ---------------------------------------------------------------------------
// Add / edit form — same component handles both modes; ``initial`` is the
// existing row when editing, or null for create.
// ---------------------------------------------------------------------------

function ContactForm({
  accountId,
  initial,
  onSaved,
  onCancel,
  onError,
}: {
  accountId: number | null;
  initial: ContactOut | null;
  onSaved: () => void;
  onCancel: () => void;
  onError: (msg: string) => void;
}) {
  const [f, setF] = useState({
    display_name: initial?.display_name ?? "",
    email: initial?.email ?? "",
    phone_e164: initial?.phone_e164 ?? "",
    title: initial?.title ?? "",
    organization: initial?.organization ?? "",
    relationship: initial?.relationship ?? "",
    note: initial?.note ?? "",
  });
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!accountId) return;
    setBusy(true);
    const payload = {
      display_name: f.display_name,
      email: f.email,
      phone_e164: f.phone_e164 || null,
      title: f.title || null,
      organization: f.organization || null,
      relationship: f.relationship || null,
      note: f.note || null,
    };
    try {
      if (initial) {
        await contactsApi.update(accountId, initial.id, payload);
      } else {
        await contactsApi.create(accountId, payload);
      }
      onSaved();
    } catch (err) {
      onError(
        err instanceof HttpError
          ? err.detail
          : "Couldn't save the contact — try again in a moment."
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="mb-6">
      <CardHeader title={initial ? "Edit contact" : "Add contact"} />
      <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <Input
          label="Display name"
          required
          value={f.display_name}
          onChange={(e) => setF({ ...f, display_name: e.target.value })}
        />
        <Input
          label="Email"
          type="email"
          required
          value={f.email}
          onChange={(e) => setF({ ...f, email: e.target.value })}
        />
        <Input
          label="Phone (E.164)"
          placeholder="+919812345678"
          value={f.phone_e164 ?? ""}
          onChange={(e) => setF({ ...f, phone_e164: e.target.value })}
        />
        <Input
          label="Title"
          value={f.title ?? ""}
          onChange={(e) => setF({ ...f, title: e.target.value })}
        />
        <Input
          label="Organization"
          value={f.organization ?? ""}
          onChange={(e) => setF({ ...f, organization: e.target.value })}
        />
        <Input
          label="Relationship (tag)"
          value={f.relationship ?? ""}
          onChange={(e) => setF({ ...f, relationship: e.target.value })}
        />
        <Input
          label="Note"
          className="md:col-span-2"
          value={f.note ?? ""}
          onChange={(e) => setF({ ...f, note: e.target.value })}
        />
        <div className="md:col-span-2 flex gap-2">
          <Button type="submit" loading={busy}>
            {initial ? "Save changes" : "Save"}
          </Button>
          <Button
            type="button"
            variant="secondary"
            onClick={onCancel}
            disabled={busy}
          >
            Cancel
          </Button>
        </div>
      </form>
    </Card>
  );
}
