"use client";

import { Sun, Moon, Monitor } from "lucide-react";
import { useTheme, type ThemePreference } from "./theme-provider";
import { cn } from "@/lib/cn";

type Option = { value: ThemePreference; label: string; Icon: typeof Sun };

const OPTIONS: Option[] = [
  { value: "light", label: "Light", Icon: Sun },
  { value: "dark", label: "Dark", Icon: Moon },
  { value: "system", label: "System", Icon: Monitor },
];

/**
 * Segmented Light / Dark / System control.
 *
 * Two visual sizes:
 *   - "md" (default) — full segmented control with icon + label, used in Settings.
 *   - "sm"           — compact icon-only control, suitable for the app shell.
 */
export function ThemeToggle({
  size = "md",
  className,
}: {
  size?: "sm" | "md";
  className?: string;
}) {
  const { theme, setTheme } = useTheme();
  const compact = size === "sm";

  return (
    <div
      role="radiogroup"
      aria-label="Theme"
      className={cn(
        "inline-flex items-center rounded-lg border border-ink-200 bg-surface-2 p-1",
        className
      )}
    >
      {OPTIONS.map(({ value, label, Icon }) => {
        const active = theme === value;
        return (
          <button
            key={value}
            type="button"
            role="radio"
            aria-checked={active}
            onClick={() => setTheme(value)}
            title={`${label} theme`}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md text-xs font-medium transition-colors",
              compact ? "px-2 py-1" : "px-3 py-1.5 text-sm",
              active
                ? "bg-surface text-brand-700 shadow-sm border border-ink-200"
                : "text-ink-500 hover:text-ink-900"
            )}
          >
            <Icon size={compact ? 14 : 16} />
            {!compact && <span>{label}</span>}
          </button>
        );
      })}
    </div>
  );
}
