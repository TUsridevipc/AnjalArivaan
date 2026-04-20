/**
 * Inline boot script — runs synchronously in <head> before React hydrates.
 * Reads the saved preference (or falls back to the system preference) and
 * applies the `dark` class to <html> so the first paint is correct.
 *
 * Kept as a string so it can be embedded via `dangerouslySetInnerHTML`.
 * Any changes here must keep the script self-contained (no imports) and
 * resilient to storage being unavailable (e.g. cookies-only environments).
 */
export const THEME_BOOT_SCRIPT = `
(function () {
  try {
    var pref = localStorage.getItem('aa-theme');
    if (pref !== 'light' && pref !== 'dark' && pref !== 'system') pref = 'system';
    var resolved = pref;
    if (pref === 'system') {
      resolved = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    }
    var root = document.documentElement;
    if (resolved === 'dark') root.classList.add('dark');
    else root.classList.remove('dark');
    root.dataset.theme = resolved;
  } catch (_) {
    /* If localStorage is blocked, fall back to light — no harm done. */
  }
})();
`;
