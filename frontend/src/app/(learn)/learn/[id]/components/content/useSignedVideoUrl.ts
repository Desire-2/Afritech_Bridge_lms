"use client";

/**
 * Phase 4 (R2 playback): fetches a presigned GET URL for a lesson video and
 * keeps it fresh.
 *
 * - One fetch on mount, then auto-refresh 60s before `expires_in` elapses
 *   (never letting the URL die mid-playback).
 * - `refresh()` forces an immediate re-sign (used by the player when the
 *   current URL has already expired, e.g. after device sleep).
 * - Transient failures (network / 5xx) retry once after 10s; auth/permission
 *   errors surface immediately as `error`.
 *
 * The URL is ephemeral: kept in component state only, never persisted.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { StudentApiService } from "@/services/studentApi";

export interface SignedVideoUrlState {
  url: string | null;
  loading: boolean;
  error: string | null;
  refresh: () => void;
}

const REFRESH_MARGIN_MS = 60_000; // re-sign this long before expiry
const MIN_REFRESH_DELAY_MS = 15_000; // never busy-loop
const TRANSIENT_RETRY_MS = 10_000;

export function useSignedVideoUrl(
  lessonId: number | undefined,
  videoKey: string | null | undefined
): SignedVideoUrlState {
  const enabled = Boolean(videoKey && lessonId);
  const [url, setUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(enabled);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0); // bump to force a re-sign
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!enabled || !lessonId) {
      setUrl(null);
      setLoading(false);
      setError(null);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setError(null);

    const scheduleRefresh = (expiresIn: number) => {
      const delay = Math.max(expiresIn * 1000 - REFRESH_MARGIN_MS, MIN_REFRESH_DELAY_MS);
      timerRef.current = setTimeout(() => setAttempt((a) => a + 1), delay);
    };

    StudentApiService.getLessonVideoUrl(lessonId)
      .then((res) => {
        if (cancelled) return;
        setUrl(res.url);
        setError(null);
        scheduleRefresh(res.expires_in);
      })
      .catch((err: any) => {
        if (cancelled) return;
        const status: number | undefined = err?.response?.status;
        setError(err?.response?.data?.message || "Could not load the video URL.");
        // Retry once on transient failures; permanent ones (401/403/404) surface.
        if (!status || status >= 500) {
          timerRef.current = setTimeout(() => setAttempt((a) => a + 1), TRANSIENT_RETRY_MS);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, [enabled, lessonId, attempt]);

  const refresh = useCallback(() => setAttempt((a) => a + 1), []);

  return { url, loading, error, refresh };
}
