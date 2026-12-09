import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, registerVideoView } from "../api";

const MAX_PLAYED_MS = 30_000;

function retryDelay(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 403 || (error.status >= 500 && error.status <= 599)) return 750;
    // Leave room for the gateway's Retry-After within the total retry budget.
    if (error.status === 429) return (Number(error.retryAfter) || 12) * 1000;
    return null;
  }
  if (error instanceof TypeError || (error instanceof DOMException && error.name === "TimeoutError")) return 750;
  return null;
}

function wait(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted();
    function abort() {
      window.clearTimeout(timer);
      reject(signal.reason);
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, ms);
    signal.addEventListener("abort", abort, { once: true });
  });
}

async function submitView(videoId: string, playedMs: number, signal: AbortSignal) {
  function attempt(retrySignal?: AbortSignal) {
    const timeout = AbortSignal.timeout(6000);
    return registerVideoView(videoId, playedMs, retrySignal ? AbortSignal.any([retrySignal, timeout]) : timeout);
  }
  try {
    return await attempt();
  } catch (error) {
    const delay = retryDelay(error);
    if (signal.aborted || delay === null || delay > 12_000) throw error;
    await wait(delay, signal);
    return attempt(signal);
  }
}

export function useQualifiedView(videoId: string, durationMs: number | undefined) {
  const [viewsCount, setViewsCount] = useState<string>();
  const playback = useRef<{ elapsed: number; submitted: boolean; controller: AbortController }>(undefined);

  useEffect(() => {
    const controller = new AbortController();
    playback.current = { controller, elapsed: 0, submitted: false };
    return () => controller.abort();
  }, [videoId]);

  const recordPlayback = useCallback((elapsed: number) => {
    const state = playback.current;
    if (!state || state.submitted || state.controller.signal.aborted || !durationMs || elapsed <= 0) return;
    state.elapsed += elapsed;
    const playedMs = Math.min(MAX_PLAYED_MS, Math.floor(state.elapsed));
    if (playedMs < Math.min(MAX_PLAYED_MS, Math.ceil(durationMs / 2))) return;

    state.submitted = true;
    const signal = state.controller.signal;
    void submitView(videoId, playedMs, signal).then((result) => {
      if (!signal.aborted) setViewsCount(result.views_count);
    }).catch(() => {
      // Counting is best effort. Playback and navigation remain available.
    });
  }, [videoId, durationMs]);

  return { viewsCount, recordPlayback };
}
