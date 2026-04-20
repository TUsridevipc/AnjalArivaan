"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import useSWR from "swr";
import { me } from "@/lib/auth";
import { tokenStore, HttpError } from "@/lib/api";
import type { UserOut } from "@/types/api";

/**
 * Client-side auth state. Redirects to /login if not authenticated.
 *
 * Important: on first render `hasToken` is `false` because localStorage is
 * only accessible in the browser, after hydration. We gate the redirect on a
 * separate `ready` flag so we don't bounce a just-logged-in user back to
 * /login before the token has been read.
 */
export function useAuth(opts: { required?: boolean } = {}) {
  const required = opts.required ?? true;
  const router = useRouter();
  const [ready, setReady] = useState(false);
  const [hasToken, setHasToken] = useState(false);

  useEffect(() => {
    setHasToken(tokenStore.getAccess() !== null);
    setReady(true);
  }, []);

  const { data: user, error, isLoading, mutate } = useSWR<UserOut>(
    ready && hasToken ? "me" : null,
    me,
    { revalidateOnFocus: false, shouldRetryOnError: false }
  );

  useEffect(() => {
    if (!required) return;
    // Wait for the localStorage probe to complete before deciding anything.
    if (!ready) return;
    if (!hasToken) {
      router.replace("/login");
      return;
    }
    // Only clear + bounce on an actual auth failure (401/403). Network blips
    // or 5xx shouldn't log the user out.
    if (error instanceof HttpError && (error.status === 401 || error.status === 403)) {
      tokenStore.clear();
      router.replace("/login");
    }
  }, [ready, hasToken, error, required, router]);

  return {
    user,
    // Treat "not yet hydrated" as loading too, so pages can render a skeleton
    // instead of flashing "not logged in" content.
    isLoading: !ready || isLoading,
    error,
    refresh: mutate,
  };
}
