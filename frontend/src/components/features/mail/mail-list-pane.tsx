"use client";

/**
 * Left pane of the two-pane /mail layout.
 *
 * Responsibilities
 * ----------------
 * - Render a sortable/filterable list of the user's inbox messages
 *   (received-date sort, sender filter, attachment filter).
 * - Call ``onSelect(threadId, mailId)`` when the user clicks a row so
 *   the parent page can drive the right-pane detail view.
 * - Visually mark the currently selected thread.
 *
 * What this component is *not*:
 * - No data fetching — the parent owns the SWR hook so sort/filter
 *   changes don't re-fire the request. This keeps a single source of
 *   truth for the list and plays nicely with the selection state.
 */
import { Badge } from "@/components/ui/badge";
import type { MailMessageOut } from "@/types/api";
import { fmtRelative } from "@/lib/format";
import { cn } from "@/lib/cn";

export type SortDir = "desc" | "asc";

export interface MailListFilters {
  sortDir: SortDir;
  fromQuery: string;
  attachmentOnly: boolean;
}

export function applyMailListFilters(
  items: MailMessageOut[] | undefined,
  f: MailListFilters
): MailMessageOut[] {
  /**
   * Pure function so the parent (or a unit test) can verify
   * sort/filter logic without mounting the component.
   */
  if (!items || items.length === 0) return [];
  const q = f.fromQuery.trim().toLowerCase();
  const filtered = items.filter((m) => {
    if (f.attachmentOnly && !m.has_attachments) return false;
    if (q && !m.from_address.toLowerCase().includes(q)) return false;
    return true;
  });
  // Sort on a copy so React doesn't complain about mutating the cached
  // SWR response.
  const sorted = [...filtered].sort((a, b) => {
    const ta = new Date(a.received_at).getTime();
    const tb = new Date(b.received_at).getTime();
    return f.sortDir === "desc" ? tb - ta : ta - tb;
  });
  return sorted;
}

export interface MailListPaneProps {
  items: MailMessageOut[] | undefined;
  loading: boolean;
  selectedThreadId: string | null;
  filters: MailListFilters;
  onFiltersChange: (next: MailListFilters) => void;
  onSelect: (message: MailMessageOut) => void;
}

export function MailListPane({
  items,
  loading,
  selectedThreadId,
  filters,
  onFiltersChange,
  onSelect,
}: MailListPaneProps) {
  const visible = applyMailListFilters(items, filters);

  return (
    <div className="flex flex-col h-full min-h-0">
      {/* Sort / filter controls --------------------------------------- */}
      <div className="border-b border-ink-100 p-3 space-y-2">
        <div className="flex items-center gap-2">
          <button
            type="button"
            className="btn-ghost text-xs px-2 py-1"
            onClick={() =>
              onFiltersChange({
                ...filters,
                sortDir: filters.sortDir === "desc" ? "asc" : "desc",
              })
            }
            aria-label="Toggle sort direction"
          >
            Date {filters.sortDir === "desc" ? "↓ newest" : "↑ oldest"}
          </button>
          <label className="flex items-center gap-1 text-xs text-ink-600 cursor-pointer ml-auto">
            <input
              type="checkbox"
              className="rounded"
              checked={filters.attachmentOnly}
              onChange={(e) =>
                onFiltersChange({
                  ...filters,
                  attachmentOnly: e.target.checked,
                })
              }
            />
            Has attachment
          </label>
        </div>
        <input
          type="text"
          placeholder="Filter by sender…"
          className="input text-xs py-1"
          value={filters.fromQuery}
          onChange={(e) =>
            onFiltersChange({ ...filters, fromQuery: e.target.value })
          }
          aria-label="Filter by sender"
        />
      </div>

      {/* List --------------------------------------------------------- */}
      <div className="flex-1 overflow-y-auto min-h-0">
        {loading && (
          <p className="text-xs text-ink-500 p-3">Loading…</p>
        )}
        {!loading && visible.length === 0 && (
          <p className="text-xs text-ink-500 p-3">No messages match.</p>
        )}
        {visible.map((m) => {
          const isSelected = m.thread_id === selectedThreadId;
          return (
            <button
              key={m.id}
              type="button"
              onClick={() => onSelect(m)}
              className={cn(
                "w-full text-left border-b border-ink-100 px-3 py-3 hover:bg-ink-50 transition",
                isSelected && "bg-brand-50 hover:bg-brand-50"
              )}
              aria-current={isSelected ? "true" : undefined}
            >
              <div className="flex items-center gap-2 mb-1">
                {m.is_urgent && <Badge tone="urgent">Urgent</Badge>}
                {m.has_attachments && (
                  <span
                    className="text-xs text-ink-500"
                    title="Has attachment"
                    aria-label="Has attachment"
                  >
                    ⎘
                  </span>
                )}
                <p className="text-xs text-ink-500 truncate flex-1">
                  {m.from_address}
                </p>
                <p className="text-xs text-ink-500 whitespace-nowrap">
                  {fmtRelative(m.received_at)}
                </p>
              </div>
              <p className="text-sm font-medium text-ink-900 truncate">
                {m.subject || "(no subject)"}
              </p>
              <p className="text-xs text-ink-600 mt-0.5 line-clamp-1">
                {m.preview}
              </p>
            </button>
          );
        })}
      </div>
    </div>
  );
}
