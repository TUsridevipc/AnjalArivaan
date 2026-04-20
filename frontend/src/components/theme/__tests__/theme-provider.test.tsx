import { describe, it, expect, beforeEach, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { ThemeProvider, useTheme } from "../theme-provider";

/**
 * Lightweight harness that exposes the context values via the DOM so we can
 * assert on them with Testing Library. Each interaction is wrapped in `act`
 * because `setTheme` mutates document.documentElement synchronously.
 */
function Harness() {
  const { theme, resolvedTheme, setTheme } = useTheme();
  return (
    <div>
      <span data-testid="pref">{theme}</span>
      <span data-testid="resolved">{resolvedTheme}</span>
      <button onClick={() => setTheme("light")}>light</button>
      <button onClick={() => setTheme("dark")}>dark</button>
      <button onClick={() => setTheme("system")}>system</button>
    </div>
  );
}

function mockSystemPrefersDark(prefersDark: boolean) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn().mockImplementation((query: string) => ({
      matches: query.includes("dark") ? prefersDark : false,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }))
  );
}

describe("ThemeProvider", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.classList.remove("dark");
    delete document.documentElement.dataset.theme;
    vi.unstubAllGlobals();
  });

  it("defaults to system preference (light when OS is light)", () => {
    mockSystemPrefersDark(false);
    render(
      <ThemeProvider>
        <Harness />
      </ThemeProvider>
    );
    expect(screen.getByTestId("pref").textContent).toBe("system");
    expect(screen.getByTestId("resolved").textContent).toBe("light");
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });

  it("resolves to dark when system preference is dark", () => {
    mockSystemPrefersDark(true);
    render(
      <ThemeProvider>
        <Harness />
      </ThemeProvider>
    );
    expect(screen.getByTestId("resolved").textContent).toBe("dark");
  });

  it("forces dark when the user picks dark, regardless of OS", () => {
    mockSystemPrefersDark(false);
    render(
      <ThemeProvider>
        <Harness />
      </ThemeProvider>
    );
    act(() => {
      screen.getByText("dark").click();
    });
    expect(screen.getByTestId("pref").textContent).toBe("dark");
    expect(screen.getByTestId("resolved").textContent).toBe("dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(window.localStorage.getItem("aa-theme")).toBe("dark");
  });

  it("persists preference to localStorage and restores it on remount", () => {
    mockSystemPrefersDark(false);
    const { unmount } = render(
      <ThemeProvider>
        <Harness />
      </ThemeProvider>
    );
    act(() => {
      screen.getByText("dark").click();
    });
    unmount();

    render(
      <ThemeProvider>
        <Harness />
      </ThemeProvider>
    );
    expect(screen.getByTestId("pref").textContent).toBe("dark");
    expect(screen.getByTestId("resolved").textContent).toBe("dark");
  });

  it("system preference can be re-selected and overrides a forced choice", () => {
    mockSystemPrefersDark(true);
    render(
      <ThemeProvider>
        <Harness />
      </ThemeProvider>
    );
    act(() => {
      screen.getByText("light").click();
    });
    expect(screen.getByTestId("resolved").textContent).toBe("light");

    act(() => {
      screen.getByText("system").click();
    });
    expect(screen.getByTestId("pref").textContent).toBe("system");
    expect(screen.getByTestId("resolved").textContent).toBe("dark");
  });
});
