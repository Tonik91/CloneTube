import { useContext, useEffect, useId, useRef, useState } from "react";
import {
  clearUnavailablePlaylistItems, deletePlaylist, getChannel, getPlaylist, hasStatus,
  listVideos, movePlaylistItem, setPlaylistItem, updatePlaylist,
} from "./api";
import type { Playlist, PlaylistInput, User, VideoCard } from "./api";
import { Icon } from "./Icon";
import { countLabel, VideoViews } from "./MediaDetails";
import { Link, Navigation, channelUrl, watchUrl } from "./navigation";
import type { PlaylistRoute } from "./navigation";
import { PlaylistAddVideos } from "./PlaylistAddVideos";
import { PlaylistDialog, PlaylistForm, PlaylistVisibility } from "./PlaylistForm";
import { usePlaylistReorder } from "./PlaylistReorder";
import { playlistError, readPlaylistItems, reorderPlaylistItems } from "./playlistData";
import { EmptyState, Thumbnail, durationLabel } from "./VideoPages";

type Detail = { playlist: Playlist; items: VideoCard[] };
type Dialog = "edit" | "delete" | "clear" | "add";
type Author = { username: string; name: string };

function PlaylistAuthor({ id, hint, ownUsername, items, onResolve }: {
  id: string;
  hint?: string;
  ownUsername?: string;
  items: readonly VideoCard[];
  onResolve: (username: string) => void;
}) {
  const [author, setAuthor] = useState<Author>();
  const [loading, setLoading] = useState(true);
  const candidate = items.find((item) => item.channel_id === id);

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;

    async function resolve() {
      for (const username of new Set([ownUsername, hint, candidate?.channel_username])) {
        if (!username) continue;
        const channel = await getChannel(username, signal).catch(() => undefined);
        signal.throwIfAborted();
        if (channel?.id === id) return { username, name: channel.display_name };
      }
      if (candidate) return { username: candidate.channel_username, name: candidate.channel_name };
      const page = await listVideos("", null, signal, 1, id);
      const video = page.items[0];
      if (video?.channel_id === id) return { username: video.channel_username, name: video.channel_name };
    }

    resolve().then((result) => {
      if (!signal.aborted) {
        setAuthor(result);
        if (result) onResolve(result.username);
      }
    }).catch(() => {}).finally(() => {
      if (!signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [id, hint, ownUsername, candidate, onResolve]);

  return author
    ? <Link className="playlist-author" href={channelUrl(author.username)}>{author.name}</Link>
    : <p className="muted">{loading ? "Загружаем автора…" : "Автор недоступен"}</p>;
}

export function PlaylistPage({ route, user, onSessionExpired }: {
  route: PlaylistRoute;
  user: User | null;
  onSessionExpired: () => void;
}) {
  const navigate = useContext(Navigation);
  const [detail, setDetail] = useState<Detail>();
  const [authorUsername, setAuthorUsername] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [loadProblem, setLoadProblem] = useState("");
  const [missing, setMissing] = useState(false);
  const [revision, setRevision] = useState(0);
  const [dialog, setDialog] = useState<Dialog>();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const [dialogProblem, setDialogProblem] = useState("");
  const [outOfSync, setOutOfSync] = useState(false);
  const [unavailable, setUnavailable] = useState<ReadonlySet<string>>(new Set());
  const mutation = useRef<AbortController | null>(null);
  const needsSync = useRef(false);
  const id = route.id;
  const items = detail?.items ?? [];
  const own = !!user && user.channel_id === detail?.playlist.channel_id;
  const reorderInstructions = useId();
  const changesBlocked = busy || loading || outOfSync;
  const reorder = usePlaylistReorder(items, !own || changesBlocked || items.length < 2, commitOrder);

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      const playlist = await getPlaylist(id, controller.signal);
      const items = await readPlaylistItems(id, controller.signal);
      if (!controller.signal.aborted) {
        setDetail({ playlist, items });
        markOutOfSync(false);
      }
    }
    load().catch((error: unknown) => {
      if (controller.signal.aborted) return;
      setDetail(undefined);
      setMissing(hasStatus(error, 404) || hasStatus(error, 422));
      setLoadProblem(playlistError(error));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [id, revision]);

  useEffect(() => () => mutation.current?.abort(), []);

  function reload() {
    setLoading(true);
    setLoadProblem("");
    setRevision((value) => value + 1);
  }

  function closeDialog() {
    setDialog(undefined);
    setDialogProblem("");
  }

  function openDialog(action: Dialog) {
    setNotice("");
    setProblem("");
    setUnavailable(new Set());
    setDialog(action);
  }

  function markOutOfSync(value: boolean) {
    needsSync.current = value;
    setOutOfSync(value);
  }

  async function change(operation: (signal: AbortSignal) => Promise<void>, { inDialog = false, reconcile = false } = {}) {
    if (mutation.current || loading || needsSync.current && !reconcile) return;
    const controller = new AbortController();
    mutation.current = controller;
    setBusy(true);
    setProblem("");
    setDialogProblem("");
    setNotice("");
    try {
      await operation(controller.signal);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else {
        if (inDialog) setDialogProblem(playlistError(error));
        else setProblem(playlistError(error));
        if (hasStatus(error, 404)) reload();
      }
    } finally {
      if (!controller.signal.aborted) {
        mutation.current = null;
        setBusy(false);
      }
    }
  }

  function edit(input: PlaylistInput) {
    void change(async (signal) => {
      const playlist = await updatePlaylist(id, input, signal);
      if (signal.aborted) return;
      setDetail((current) => current && { ...current, playlist });
      setNotice("Изменения сохранены.");
      closeDialog();
    }, { inDialog: true });
  }

  function removePlaylist() {
    void change(async (signal) => {
      await deletePlaylist(id, signal);
      if (!signal.aborted) navigate("/playlists", { replace: true });
    }, { inDialog: true });
  }

  function clearUnavailable() {
    void change(async (signal) => {
      await clearUnavailablePlaylistItems(id, signal);
      if (signal.aborted) return;
      closeDialog();
      setNotice("Список обновлён.");
      reload();
    }, { inDialog: true });
  }

  async function syncItems(signal: AbortSignal) {
    try {
      const updated = await readPlaylistItems(id, signal);
      if (signal.aborted) return;
      setDetail((current) => current && { ...current, items: updated });
      markOutOfSync(false);
    } catch (error) {
      if (!signal.aborted) markOutOfSync(true);
      throw error;
    }
  }

  function changeItems(
    write: (signal: AbortSignal) => Promise<void>,
    applied: (items: VideoCard[]) => VideoCard[],
    inDialog = false,
  ) {
    void change(async (signal) => {
      try {
        await write(signal);
      } catch (error) {
        // Запрос мог завершиться на сервере до потери соединения.
        if (!signal.aborted && !hasStatus(error, 401)) await syncItems(signal).catch(() => {});
        throw error;
      }
      if (signal.aborted) return;
      setDetail((current) => current && { ...current, items: applied(current.items) });
      await syncItems(signal);
    }, { inDialog });
  }

  function commitOrder(from: number, to: number) {
    const next = reorderPlaylistItems(items, from, to);
    if (!next) return;
    changeItems((signal) => movePlaylistItem(id, items[from].id, next.before, signal), () => next.items);
  }

  function addVideo(video: VideoCard) {
    if (items.some(({ id: videoId }) => videoId === video.id) || unavailable.has(video.id)) return;
    changeItems(async (signal) => {
      try {
        await setPlaylistItem(id, video.id, true, signal);
      } catch (error) {
        if (hasStatus(error, 404) && !signal.aborted) {
          setUnavailable((previous) => new Set([...previous, video.id]));
        }
        throw error;
      }
    }, (current) => [...current, video], true);
  }

  function mutationFeedback(message: string, inDialog = false) {
    if (!message && !outOfSync) return null;
    return <>
      <p className="feedback error" role="alert">
        {message}{message && outOfSync && " "}
        {outOfSync && "Не удалось сверить плейлист. Обновите список перед следующим изменением."}
      </p>
      {outOfSync && <button className="button button-subtle" type="button" disabled={busy || loading}
        onClick={() => void change(syncItems, { inDialog, reconcile: true })}>Обновить список</button>}
    </>;
  }

  if (!detail) {
    if (loading) return <p className="feedback" role="status">Открываем плейлист…</p>;
    return <EmptyState title={missing ? "Плейлист недоступен" : "Не удалось открыть плейлист"}>
      {missing ? <Link className="button button-subtle" href="/">На главную</Link>
        : <>
          <p role="alert">{loadProblem}</p>
          <button className="button button-subtle" type="button" onClick={reload}>Повторить</button>
        </>}
    </EmptyState>;
  }
  const { playlist } = detail;
  const playback = { id, username: authorUsername ?? route.username };
  const first = items[0];

  function removeItem(videoId: string) {
    void change(async (signal) => {
      await setPlaylistItem(id, videoId, false, signal);
      if (signal.aborted) return;
      setNotice("Видео удалено из плейлиста.");
      reload();
    });
  }

  return <div className="playlist-layout">
    <section className="playlist-info" aria-label="Сведения о плейлисте">
      <Thumbnail source={first?.thumbnail_url} />
      <h1>{playlist.title}</h1>
      <PlaylistAuthor id={playlist.channel_id} hint={route.username} ownUsername={own ? user.username : undefined}
        items={items} onResolve={setAuthorUsername} />
      <div className="playlist-details">
        <PlaylistVisibility value={playlist.visibility} />
        <span>{countLabel(items.length, ["видео", "видео", "видео"])}</span>
      </div>
      {playlist.description && <p className="playlist-description">{playlist.description}</p>}
      {first && <Link className="button button-primary playlist-play" href={watchUrl(first.id, playback)}>
        <Icon name="play" />Воспроизвести
      </Link>}
      {own && <div className="playlist-owner-actions">
        <button type="button" className="button button-subtle" disabled={changesBlocked} aria-haspopup="dialog"
          onClick={() => openDialog("add")}><Icon name="plus" />Добавить видео</button>
        <button type="button" className="button button-plain" disabled={changesBlocked}
          onClick={() => openDialog("edit")}>Редактировать</button>
        <button type="button" className="button button-plain" disabled={changesBlocked}
          onClick={() => openDialog("clear")}>Убрать недоступные видео</button>
        <button type="button" className="button button-plain playlist-danger" disabled={changesBlocked}
          onClick={() => openDialog("delete")}>Удалить плейлист</button>
      </div>}
    </section>
    <section className="playlist-videos" aria-label="Видео плейлиста" aria-busy={loading || busy}>
      {dialog !== "add" && mutationFeedback(problem)}
      {notice && !loading && <p className="feedback success" role="status">{notice}</p>}
      {loading && <p className="feedback" role="status">Обновляем список…</p>}
      {!items.length && <EmptyState title="Доступных видео пока нет" />}
      {own && items.length > 1 && <>
        <p id={reorderInstructions} className="visually-hidden">
          Нажмите пробел или Enter, чтобы взять видео. Выберите место стрелками вверх и вниз.
          Пробел или Enter подтверждает, Escape отменяет перемещение.
        </p>
        <p className="visually-hidden" aria-live="polite">
          {reorder.move && `Позиция ${reorder.move.to + 1} из ${items.length}`}
        </p>
      </>}
      {items.length > 0 && <ol ref={reorder.list} className="playlist-items">
        {items.map((item, index) => <li key={item.id} className="playlist-item"
          data-moving={reorder.move?.from === index || undefined} data-drop={reorder.dropMarker(item.id)}>
          {own && items.length > 1
            ? <button type="button" className="icon-button playlist-item-grip" title="Перетащить видео"
              aria-label={`Изменить порядок: ${item.title}`} aria-describedby={reorderInstructions}
              {...reorder.handle(index)}><span aria-hidden="true" /></button>
            : <span className="playlist-item-number">{index + 1}</span>}
          <Link className="playlist-item-thumbnail" href={watchUrl(item.id, playback)} tabIndex={-1} aria-hidden="true">
            <Thumbnail source={item.thumbnail_url} duration={item.duration_ms} />
          </Link>
          <div className="playlist-item-caption">
            <Link className="playlist-item-title" href={watchUrl(item.id, playback)}>{item.title}</Link>
            <span>
              <Link className="playlist-item-author" href={channelUrl(item.channel_username)}>{item.channel_name}</Link>
              <span aria-hidden="true"> · </span>
              <VideoViews count={item.views_count} />
            </span>
            <span className="visually-hidden">Длительность {durationLabel(item.duration_ms)}</span>
          </div>
          {own && <div className="playlist-item-actions">
            <button type="button" className="icon-button" disabled={changesBlocked}
              aria-label={`Убрать из плейлиста: ${item.title}`} title="Убрать из плейлиста"
              onClick={() => removeItem(item.id)}><Icon name="close" /></button>
          </div>}
        </li>)}
      </ol>}
    </section>
    {dialog === "add" && own && <PlaylistAddVideos channelId={playlist.channel_id}
      added={new Set(items.map(({ id }) => id))} unavailable={unavailable}
      busy={busy || loading} addBlocked={changesBlocked} feedback={mutationFeedback(dialogProblem, true)}
      onClose={closeDialog} onAdd={addVideo} onSessionExpired={onSessionExpired} />}
    {dialog && dialog !== "add" && <PlaylistDialog title={dialog === "edit" ? "Редактировать плейлист"
      : dialog === "delete" ? "Удалить плейлист?" : "Убрать недоступные видео?"}
      busy={busy || loading} onClose={closeDialog}>
      {dialog === "edit"
        ? <PlaylistForm initial={playlist} busy={busy || loading} onSubmit={edit} onCancel={closeDialog} />
        : <div className="studio-dialog-form">
          <p>{dialog === "delete" ? `Плейлист «${playlist.title}» будет удалён. Сами видео сохранятся.`
            : "Из плейлиста будут убраны видео, которые вам сейчас недоступны."}</p>
          <div className="studio-dialog-actions">
            <button type="button" className="button button-plain" disabled={busy || loading}
              data-dialog-focus onClick={closeDialog}>Отмена</button>
            <button type="button" className="button button-primary" disabled={busy || loading}
              onClick={dialog === "delete" ? removePlaylist : clearUnavailable}>
              {busy ? "Обрабатываем…" : dialog === "delete" ? "Удалить плейлист" : "Убрать видео"}
            </button>
          </div>
        </div>}
      {dialogProblem && <p className="feedback error" role="alert">{dialogProblem}</p>}
    </PlaylistDialog>}
  </div>;
}
