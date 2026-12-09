import { VideoViews } from "./MediaDetails";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { hasStatus, listVideos } from "./api";
import type { VideoCard } from "./api";
import { PlaylistDialog } from "./PlaylistForm";
import { listOwnPlaylistCandidates, playlistError } from "./playlistData";
import { Thumbnail } from "./VideoPages";

type CandidatesProps = {
  added: ReadonlySet<string>;
  unavailable: ReadonlySet<string>;
  busy: boolean;
  addBlocked: boolean;
  onAdd: (video: VideoCard) => void;
  onSessionExpired: () => void;
};

function Candidates({ query, channelId, added, unavailable, busy, addBlocked, onAdd, onSessionExpired }: CandidatesProps & {
  query?: string;
  channelId: string;
}) {
  const [items, setItems] = useState<VideoCard[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState("");
  const request = useRef<AbortController | null>(null);

  const load = useCallback((next: string | null) => {
    if (request.current) return;
    const controller = new AbortController();
    const { signal } = controller;
    request.current = controller;
    setLoading(true);
    setProblem("");
    const page = query === undefined ? listOwnPlaylistCandidates(next, signal) : listVideos(query, next, signal);
    page.then(({ items: incoming, next_cursor }) => {
      if (signal.aborted) return;
      setItems((current) => [...new Map(
        [...current, ...incoming]
          .filter((video) => query === undefined || video.channel_id !== channelId)
          .map((video) => [video.id, video]),
      ).values()]);
      setCursor(next_cursor);
    }).catch((error: unknown) => {
      if (signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else setProblem(playlistError(error));
    }).finally(() => {
      if (signal.aborted) return;
      request.current = null;
      setLoading(false);
    });
  }, [channelId, query, onSessionExpired]);

  useEffect(() => {
    load(null);
    return () => {
      request.current?.abort();
      request.current = null;
    };
  }, [load]);

  const visible = items.filter(({ id }) => !unavailable.has(id));
  return <>
    {visible.length > 0 && <ul className="playlist-add-list">
      {visible.map((video) => <li key={video.id}>
        <Thumbnail source={video.thumbnail_url} duration={video.duration_ms} />
        <div className="playlist-item-caption">
          <strong>{video.title}</strong><span className="muted">
            {video.channel_name}<span aria-hidden="true"> · </span><VideoViews count={video.views_count} />
          </span>
        </div>
        <button type="button" className="button button-subtle" aria-disabled={addBlocked || added.has(video.id)}
          aria-label={`${added.has(video.id) ? "Добавлено" : "Добавить"}: ${video.title}`}
          onClick={() => { if (!addBlocked && !added.has(video.id)) onAdd(video); }}>
          {added.has(video.id) ? "Добавлено" : "Добавить"}
        </button>
      </li>)}
    </ul>}
    {loading && <p className="feedback" role="status">Загружаем видео…</p>}
    {!visible.length && !loading && !problem &&
      <p className="muted">{cursor ? "На этой странице подходящих видео нет." : "Подходящих видео нет."}</p>}
    {problem && <p className="feedback error" role="alert">{problem}</p>}
    {(cursor || problem) && <button className="button button-plain" type="button" disabled={loading || busy}
      onClick={() => load(cursor)}>
      {problem ? "Повторить загрузку" : "Показать ещё"}
    </button>}
  </>;
}

export function PlaylistAddVideos({ channelId, onClose, feedback, ...candidates }: CandidatesProps & {
  channelId: string;
  onClose: () => void;
  feedback: ReactNode;
}) {
  const [mode, setMode] = useState<"own" | "search">("own");
  const [input, setInput] = useState("");
  const [query, setQuery] = useState("");
  const tooLong = [...input.trim()].length > 120;
  const hasResults = mode === "own" || query.length > 0;

  return <PlaylistDialog title="Добавить видео" busy={candidates.busy} onClose={onClose}>
    <div className="playlist-add-modes" role="group" aria-label="Источник видео">
      <button type="button" className="button button-subtle" aria-pressed={mode === "own"} data-dialog-focus
        onClick={() => setMode("own")}>Мои видео</button>
      <button type="button" className="button button-subtle" aria-pressed={mode === "search"}
        onClick={() => setMode("search")}>Поиск видео</button>
    </div>
    {mode === "search" && <form className="playlist-add-search" onSubmit={(event) => {
      event.preventDefault();
      if (!tooLong && input.trim()) setQuery(input.trim());
    }}>
      <input type="search" aria-label="Название видео" placeholder="Название видео" maxLength={240} value={input}
        onChange={(event) => setInput(event.currentTarget.value)} />
      <button className="button button-primary" type="submit" disabled={!input.trim() || tooLong}>Найти</button>
      {tooLong && <p className="feedback error" role="alert">Введите до 120 символов.</p>}
    </form>}
    {feedback}
    {hasResults && <Candidates key={mode === "own" ? "own" : `q:${query}`}
      query={mode === "search" ? query : undefined} channelId={channelId} {...candidates} />}
  </PlaylistDialog>;
}
