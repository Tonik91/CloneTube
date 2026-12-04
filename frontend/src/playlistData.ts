import { useEffect, useRef, useState } from "react";
import { errorMessage, getWatch, hasStatus, listPlaylistItems, listPlaylists, listStudio } from "./api";
import type { Playlist, StudioVideo, VideoCard } from "./api";

export async function readPlaylistItems(id: string, signal: AbortSignal): Promise<VideoCard[]> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      const items: VideoCard[] = [];
      let cursor: string | null = null;
      do {
        signal.throwIfAborted();
        const page = await listPlaylistItems(id, cursor, signal);
        items.push(...page.items);
        cursor = page.next_cursor;
      } while (cursor);
      return items;
    } catch (error) {
      if (!hasStatus(error, 409) || attempt >= 1) throw error;
    }
  }
}

export function playlistError(error: unknown) {
  if (hasStatus(error, 404)) return "Плейлист или видео недоступны.";
  if (hasStatus(error, 409)) return "Список изменился. Обновите его и повторите действие.";
  return errorMessage(error);
}

export function reorderPlaylistItems<T extends { id: string }>(items: readonly T[], from: number, to: number) {
  if (!items[from] || !items[to] || from === to) return;
  const reordered = [...items];
  const [moved] = reordered.splice(from, 1);
  reordered.splice(to, 0, moved);
  return { items: reordered, before: reordered[to + 1]?.id ?? null };
}

// Студия и выбор своих видео используют условие can_watch для владельца.
export function canAddOwnVideo(video: StudioVideo) {
  return video.status === "READY" && video.moderation === "VISIBLE";
}

export async function listOwnPlaylistCandidates(cursor: string | null, signal: AbortSignal) {
  const page = await listStudio(cursor, signal);
  const cards = await Promise.all(page.items.filter(canAddOwnVideo).map(async (video) => {
    try {
      return await getWatch(video.id, signal);
    } catch (error) {
      if (!hasStatus(error, 404)) throw error;
    }
  }));
  return { items: cards.filter((card) => card !== undefined), next_cursor: page.next_cursor };
}

export function useChannelPlaylists(username: string) {
  const [items, setItems] = useState<Playlist[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState("");
  const [revision, setRevision] = useState(0);
  const more = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    listPlaylists(username, null, controller.signal).then((page) => {
      if (controller.signal.aborted) return;
      setItems(page.items);
      setCursor(page.next_cursor);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setProblem(playlistError(error));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => {
      controller.abort();
      more.current?.abort();
      more.current = null;
    };
  }, [username, revision]);

  async function load() {
    if (loading || more.current) return;
    setLoading(true);
    setProblem("");
    if (!cursor) {
      setRevision((value) => value + 1);
      return;
    }

    const controller = new AbortController();
    more.current = controller;
    try {
      const page = await listPlaylists(username, cursor, controller.signal);
      if (controller.signal.aborted) return;
      setItems((current) => {
        const known = new Set(current.map((playlist) => playlist.id));
        return [...current, ...page.items.filter((playlist) => !known.has(playlist.id))];
      });
      setCursor(page.next_cursor);
    } catch (error) {
      if (!controller.signal.aborted) setProblem(playlistError(error));
    } finally {
      if (!controller.signal.aborted) {
        more.current = null;
        setLoading(false);
      }
    }
  }

  function prepend(playlist: Playlist) {
    setItems((current) => [playlist, ...current.filter((item) => item.id !== playlist.id)]);
  }

  return { items, cursor, loading, problem, load, prepend };
}
