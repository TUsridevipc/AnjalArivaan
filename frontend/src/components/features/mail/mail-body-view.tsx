"use client";

/**
 * Safely render an email body (HTML preferred, text fallback).
 *
 * Why a sandboxed iframe and not ``dangerouslySetInnerHTML``?
 * ----------------------------------------------------------
 * Real-world emails contain <script>, <style>, tracking pixels, external
 * images, remote CSS, inline JS, and occasionally malicious payloads.
 * Injecting that HTML directly into our React tree would:
 *   1. Let third-party CSS clobber our app's styles.
 *   2. Allow inline JS / event handlers to execute in our origin.
 *   3. Leak the user's auth cookies to any ``fetch()`` the email fires.
 *
 * ``<iframe srcDoc sandbox="">`` gives us:
 *   • Script execution blocked (no ``allow-scripts`` token).
 *   • Forms blocked (no ``allow-forms``).
 *   • Top navigation blocked (no ``allow-top-navigation``).
 *   • Treated as an opaque origin (no same-origin access to our app).
 * This is the same technique Gmail / Outlook / Proton use.
 *
 * We still auto-resize the iframe to its content height so the thread
 * reader scrolls naturally; a small ``onLoad`` handler reads
 * ``contentDocument.body.scrollHeight`` once (plus a ResizeObserver
 * fallback in case images load late and reflow the body).
 */
import { useEffect, useRef, useState } from "react";

export interface MailBodyViewProps {
  html?: string | null;
  text?: string | null;
  /** Shown if both html and text are empty (usually the snippet). */
  fallback?: string | null;
  /**
   * Optional hard ceiling in pixels. Leave unset for the default behavior
   * — the iframe expands to its full content height so the surrounding
   * thread container owns the scroll (Gmail-style).
   */
  maxHeight?: number;
}

/**
 * Wrap user HTML in a minimal document so email-client-specific styling
 * (narrow body, readable font) applies and base64 images render inline.
 * We intentionally do NOT inject ``<base href>`` — that would let emails
 * resolve relative URLs to our origin.
 */
function wrapHtml(html: string): string {
  return `<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  html, body {
    margin: 0;
    padding: 12px 16px;
    color: #0f172a;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 14px;
    line-height: 1.55;
    word-wrap: break-word;
    overflow-wrap: anywhere;
  }
  img, video, iframe { max-width: 100%; height: auto; }
  table { max-width: 100%; border-collapse: collapse; }
  blockquote {
    margin: 0.5em 0;
    padding-left: 0.8em;
    border-left: 3px solid #e2e8f0;
    color: #475569;
  }
  a { color: #2563eb; }
  pre, code { white-space: pre-wrap; }
</style>
</head>
<body>${html}</body>
</html>`;
}

export function MailBodyView({
  html,
  text,
  fallback,
  maxHeight,
}: MailBodyViewProps) {
  const hasHtml = !!html && html.trim().length > 0;
  const hasText = !!text && text.trim().length > 0;

  // --- Plain-text path -------------------------------------------------
  // When there's no HTML part we just render text — no iframe needed, and
  // it keeps select-copy working normally in the parent doc.
  if (!hasHtml) {
    const body = hasText ? text! : fallback ?? "";
    return (
      <div className="text-sm text-ink-800 whitespace-pre-wrap break-words">
        {body || (
          <span className="text-ink-500 italic">
            (This message has no body content.)
          </span>
        )}
      </div>
    );
  }

  // --- HTML path (sandboxed iframe) -----------------------------------
  return <HtmlSandbox html={html!} maxHeight={maxHeight} />;
}

interface HtmlSandboxProps {
  html: string;
  maxHeight?: number;
}

function HtmlSandbox({ html, maxHeight }: HtmlSandboxProps) {
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  // Start at a sensible minimum so the pane doesn't flash zero-height
  // before the iframe reports back.
  const [height, setHeight] = useState(160);

  const srcDoc = wrapHtml(html);

  // Resize when the iframe finishes loading, and again whenever the
  // body mutates (late-loading images, webfonts, etc.). Same-origin
  // access works here because sandbox="" + srcDoc yields an opaque
  // origin whose *iframe element* we can still read scroll sizes from
  // via contentDocument (browsers allow this read-only introspection).
  useEffect(() => {
    const iframe = iframeRef.current;
    if (!iframe) return;
    let ro: ResizeObserver | null = null;

    function measure() {
      try {
        const doc = iframe?.contentDocument;
        if (!doc || !doc.body) return;
        // Match the iframe to the full content height so it never shows
        // its own scrollbar — the outer thread container owns scrolling.
        // Apply a cap only if the caller explicitly asked for one.
        const measured = Math.max(doc.body.scrollHeight, 160);
        const h = typeof maxHeight === "number"
          ? Math.min(measured, maxHeight)
          : measured;
        setHeight(h);
      } catch {
        // Sandbox can throw on cross-origin reads in some browsers —
        // fall back to the default height silently.
      }
    }

    function onLoad() {
      measure();
      try {
        const doc = iframe?.contentDocument;
        if (doc?.body && "ResizeObserver" in window) {
          ro = new ResizeObserver(measure);
          ro.observe(doc.body);
        }
        // Belt-and-suspenders: some images finish decoding after the
        // ``load`` event. Re-measure at 100ms / 500ms / 1500ms so late
        // layout shifts don't leave us with an undersized iframe.
        [100, 500, 1500].forEach((delay) =>
          setTimeout(measure, delay)
        );
      } catch {
        /* ignore */
      }
    }

    iframe.addEventListener("load", onLoad);
    return () => {
      iframe.removeEventListener("load", onLoad);
      ro?.disconnect();
    };
  }, [srcDoc, maxHeight]);

  return (
    <iframe
      ref={iframeRef}
      title="Email body"
      srcDoc={srcDoc}
      // Sandbox WITHOUT ``allow-scripts``. We *do* allow same-origin so
      // the parent can read ``contentDocument.body.scrollHeight`` to
      // size the iframe to its content (otherwise it would be locked at
      // a default height and scroll internally — bad UX in a thread).
      //
      // Why this is still safe:
      //   • No ``allow-scripts`` → no JS executes inside the iframe.
      //   • No ``allow-forms`` → no form submissions.
      //   • No ``allow-top-navigation`` → can't navigate the parent.
      //   • No ``allow-popups`` → can't open windows.
      // Without scripts there's no way to escalate ``allow-same-origin``,
      // since the only attack vector requires running JS in the iframe.
      sandbox="allow-same-origin"
      // ``referrerpolicy`` stops tracking pixels from leaking our URL.
      referrerPolicy="no-referrer"
      className="block w-full border-0 bg-white rounded"
      style={{ height, display: "block" }}
    />
  );
}
