import type { Metadata } from "next";
import "./globals.css";
import { ThemeProvider } from "@/components/theme/theme-provider";
import { THEME_BOOT_SCRIPT } from "@/components/theme/theme-script";

export const metadata: Metadata = {
  title: "AnjalArivaan — Takshashila University",
  description:
    "Personal assistant for Takshashila University — mail triage, meetings, travel, tasks, and AI-assisted briefings.",
  robots: { index: false, follow: false }, // internal-only app
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  // `suppressHydrationWarning` is required because the boot script mutates the
  // <html> class before React hydrates (to avoid a light-flash in dark mode).
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        {/* Applies the right theme class before first paint. */}
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT_SCRIPT }} />
      </head>
      <body>
        <ThemeProvider>{children}</ThemeProvider>
      </body>
    </html>
  );
}
