import { VideoViews } from "./MediaDetails";
import { useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import { getPlaylist, hasStatus } from "./api";
import type { Playlist, VideoCard } from "./api";
import { Thumbnail, durationLabel } from "./MediaDetails";
import { Link, Navigation, playlistUrl, watchUrl } from "./navigation";
import type { PlaylistRoute } from "./navigation";
import { playlistError, readPlaylistItems } from "./playlistData";

type Queue = { playlist: Playlist; items: VideoCard[] };
type AutomaticStep = { signal: AbortSignal; navigate: (id: string) => void };

async function readQueue(id: string, signal: AbortSignal): Promise<Queue> {
  const playlist = await getPlaylist(id, signal);
  const items = await readPlaylistItems(id, signal);
  return { playlist, items };
}

export function usePlaylistPlayback(route: PlaylistRoute | undefined, videoId: string) {
  const navigate = useContext(Navigation);
  const [queue, setQueue] = useState<Queue>();
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  const request = useRef<AbortController | null>(null);
  const loading = useRef<AbortController | null>(null);
  const id = route?.id;

  useEffect(() => {
    if (!id) return;
    function load() {
      if (!id || request.current) return;
      loading.current?.abort();
      const controller = new AbortController();
      loading.current = controller;
      readQueue(id, controller.signal).then((result) => {
        if (controller.signal.aborted) return;
        setQueue(result);
        setProblem("");
      }).catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setQueue(undefined);
        setProblem(hasStatus(error, 404) ? "Плейлист недоступен." : playlistError(error));
      });
    }

    load();
    window.addEventListener("focus", load);
    return () => {
      window.removeEventListener("focus", load);
      loading.current?.abort();
    };
  }, [id, videoId, revision]);

  useEffect(() => () => request.current?.abort(), []);

  function refresh() {
    setProblem("");
    setRevision((value) => value + 1);
  }

  async function move(
    findTarget: (current: readonly VideoCard[]) => VideoCard | undefined,
    targetRequired = false,
    automatic?: AutomaticStep,
  ) {
    if (!route || request.current || automatic?.signal.aborted) return;
    loading.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const signal = automatic ? AbortSignal.any([controller.signal, automatic.signal]) : controller.signal;
    setBusy(true);
    setProblem("");
    try {
      const current = await readQueue(route.id, signal);
      if (signal.aborted) return;
      setQueue(current);
      const target = findTarget(current.items);
      if (target) {
        if (automatic) automatic.navigate(target.id);
        else navigate(watchUrl(target.id, route), { preserveScroll: true });
      } else if (targetRequired) setProblem("Видео недоступно в очереди.");
    } catch (error) {
      if (signal.aborted) return;
      setQueue(undefined);
      setProblem(hasStatus(error, 404) ? "Плейлист недоступен." : playlistError(error));
    } finally {
      if (!controller.signal.aborted) {
        request.current = null;
        setBusy(false);
      }
    }
  }

  function step(direction: -1 | 1, automatic?: AutomaticStep) {
    return move((items) => {
      const index = items.findIndex((item) => item.id === videoId);
      if (index >= 0) return items[index + direction];
      const priorIndex = queue?.items.findIndex((item) => item.id === videoId) ?? -1;
      if (!queue || priorIndex < 0) return;
      const candidates = direction > 0 ? queue.items.slice(priorIndex + 1)
        : queue.items.slice(0, priorIndex).reverse();
      const visible = new Map(items.map((item) => [item.id, item]));
      const target = candidates.find((item) => visible.has(item.id));
      return target && visible.get(target.id);
    }, false, automatic);
  }

  function select(targetId: string) {
    if (targetId !== videoId) return move((items) => items.find((item) => item.id === targetId), true);
  }

  const position = queue?.items.findIndex((item) => item.id === videoId) ?? -1;
  return {
    queue, busy, problem, refresh, step, select, position, videoId,
    canGoBack: !busy && position > 0,
    canGoForward: !busy && !!queue && position >= 0 && position + 1 < queue.items.length,
  };
}

export function PlaylistPlayback({ route, playback, videoUnavailable, currentViews }: {
  route: PlaylistRoute;
  playback: ReturnType<typeof usePlaylistPlayback>;
  videoUnavailable?: boolean;
  currentViews?: string;
}) {
  const { queue, busy, problem, refresh, select, position, videoId } = playback;
  const list = useRef<HTMLOListElement>(null);
  const current = useRef<HTMLLIElement>(null);
  useLayoutEffect(() => {
    const scroller = list.current;
    const item = current.current;
    if (!scroller || !item) return;
    const visible = scroller.getBoundingClientRect();
    const active = item.getBoundingClientRect();
    if (active.top < visible.top) scroller.scrollTop += active.top - visible.top;
    else if (active.bottom > visible.bottom) scroller.scrollTop += active.bottom - visible.bottom;
  }, [queue, position]);

  if (!queue || position < 0 || videoUnavailable) {
    const first = queue?.items.find((item) => item.id !== videoId);
    return <section className="playlist-playback-state" aria-label="Очередь плейлиста">
      {problem ? <>
        <p className="feedback error" role="alert">{problem}</p>
        <button className="button button-plain" type="button" onClick={refresh}>Обновить очередь</button>
      </> : queue ? <p className="muted">Этого видео нет среди доступных элементов плейлиста.</p>
        : <p className="muted" role="status">Загружаем очередь…</p>}
      {first && <button className="button button-subtle" type="button" disabled={busy}
        onClick={() => void select(first.id)}>К первому доступному видео</button>}
    </section>;
  }

  return <section className="playlist-playback" aria-label="Очередь плейлиста" aria-busy={busy}>
    <header className="playlist-playback-header">
      <h2>{queue.playlist.title}</h2>
      <span className="playlist-playback-position">{position + 1} из {queue.items.length}</span>
      <Link className="playlist-playback-link" href={playlistUrl(route)}>Открыть плейлист</Link>
    </header>
    {problem && <p className="playlist-playback-problem" role="status">{problem}</p>}
    <ol className="playlist-playback-list" ref={list}>
      {queue.items.map((item, index) => {
        const active = index === position;
        return <li key={item.id} ref={active ? current : undefined}>
          <button type="button" className="playlist-playback-item" aria-current={active ? "true" : undefined}
            aria-disabled={busy} onClick={() => void select(item.id)}>
            <span className="playlist-playback-number">{index + 1}</span>
            <span className="playlist-playback-thumbnail">
              <Thumbnail source={item.thumbnail_url} duration={item.duration_ms} />
            </span>
            <span className="playlist-playback-caption">
              <span className="playlist-playback-title">{item.title}</span>
              <span className="playlist-playback-author">
                {item.channel_name}<span aria-hidden="true"> · </span>
                <VideoViews count={(active && currentViews) || item.views_count} />
              </span>
              <span className="visually-hidden">Длительность {durationLabel(item.duration_ms)}</span>
            </span>
          </button>
        </li>;
      })}
    </ol>
  </section>;
}
