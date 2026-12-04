import { useEffect, useRef, useState } from "react";
import { createPlaylist, hasStatus } from "./api";
import type { Playlist, PlaylistInput, User, VideoCard } from "./api";
import { Icon } from "./Icon";
import { countLabel } from "./MediaDetails";
import { PlaylistDialog, PlaylistForm, PlaylistVisibility } from "./PlaylistForm";
import { playlistError, readPlaylistItems, useChannelPlaylists } from "./playlistData";
import { Link, playlistUrl } from "./navigation";
import { EmptyState, Thumbnail } from "./VideoPages";

export function PlaylistLibrary({ user, onSessionExpired }: { user: User; onSessionExpired: () => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [revision, setRevision] = useState(0);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  function close() {
    setOpen(false);
    setProblem("");
  }

  async function submit(input: PlaylistInput) {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setProblem("");
    try {
      await createPlaylist(input, controller.signal);
      if (controller.signal.aborted) return;
      close();
      setRevision((value) => value + 1);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else setProblem(playlistError(error));
    } finally {
      if (!controller.signal.aborted) {
        request.current = null;
        setBusy(false);
      }
    }
  }

  return <>
    <div className="page-heading playlist-heading">
      <h1>Плейлисты</h1>
      <button className="button button-primary" type="button" onClick={() => setOpen(true)}>
        <Icon name="plus" />Создать плейлист
      </button>
    </div>
    <PlaylistGrid key={revision} username={user.username} />
    {open && <PlaylistDialog title="Новый плейлист" onClose={close} busy={busy}>
      <PlaylistForm busy={busy} onSubmit={submit} onCancel={close} />
      {problem && <p className="feedback error" role="alert">{problem}</p>}
    </PlaylistDialog>}
  </>;
}

export function PlaylistGrid({ username, publicOnly = false }: { username: string; publicOnly?: boolean }) {
  const { items, cursor, loading, problem, load } = useChannelPlaylists(username);

  const visible = publicOnly ? items.filter((playlist) => playlist.visibility === "PUBLIC") : items;
  return <>
    {visible.length > 0 && <ul className="playlist-grid">
      {visible.map((playlist) => <li key={playlist.id}><PlaylistCard playlist={playlist} username={username} /></li>)}
    </ul>}
    {loading && <p className="feedback" role="status">Загружаем плейлисты…</p>}
    {problem && <p className="feedback error" role="alert">{problem}</p>}
    {(cursor || problem) && <button className="button button-subtle load-more" type="button"
      disabled={loading} onClick={load}>{problem ? "Повторить" : "Показать ещё"}</button>}
    {!visible.length && !cursor && !loading && !problem &&
      <EmptyState title={publicOnly ? "Публичных плейлистов пока нет" : "У вас пока нет плейлистов"} />}
  </>;
}

function PlaylistCard({ playlist, username }: { playlist: Playlist; username: string }) {
  const [summary, setSummary] = useState<{ first?: VideoCard; count: number }>();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    readPlaylistItems(playlist.id, controller.signal).then((items) => {
      if (!controller.signal.aborted) setSummary({ first: items[0], count: items.length });
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [playlist.id]);

  return <Link className="playlist-card" href={playlistUrl({ id: playlist.id, username })}>
    <div className="playlist-card-cover">
      <Thumbnail source={summary?.first?.thumbnail_url} />
      <span className="playlist-card-count"><Icon name="playlist" />
        {summary ? countLabel(summary.count, ["видео", "видео", "видео"])
          : failed ? "Список недоступен" : "Загружаем…"}</span>
    </div>
    <div className="playlist-card-label">
      <h3>{playlist.title}</h3>
      <PlaylistVisibility value={playlist.visibility} />
    </div>
  </Link>;
}
