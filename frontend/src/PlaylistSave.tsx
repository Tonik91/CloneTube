import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ApiError, createPlaylist, csrfToken, hasStatus, setPlaylistItem } from "./api";
import type { Playlist, PlaylistInput, User } from "./api";
import { Icon } from "./Icon";
import { Link, authUrl } from "./navigation";
import { PlaylistDialog, PlaylistForm, PlaylistVisibility } from "./PlaylistForm";
import { playlistError, readPlaylistItems, useChannelPlaylists } from "./playlistData";

export function SaveVideo({ id, user, returnTo, onSessionExpired, onChange }: {
  id: string;
  user: User | null;
  returnTo: string;
  onSessionExpired: () => void;
  onChange: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  useEffect(() => {
    if (!confirmed) return;
    const timeout = window.setTimeout(() => setConfirmed(false), 2500);
    return () => window.clearTimeout(timeout);
  }, [confirmed]);

  if (!user) return <Link className="button button-subtle" href={authUrl("login", returnTo)}
    aria-label="Войти, чтобы сохранить видео"><Icon name="bookmark" />Сохранить</Link>;

  return <>
    <button className="button button-subtle" type="button" onClick={() => {
      setConfirmed(false);
      setOpen(true);
    }}
      aria-haspopup="dialog"><Icon name="bookmark" />Сохранить</button>
    {open && <SaveDialog username={user.username} id={id} onClose={() => setOpen(false)}
      onSessionExpired={onSessionExpired} onChange={onChange} onConfirmed={() => {
        setConfirmed(true);
        setOpen(false);
      }} />}
    {typeof document !== "undefined" && createPortal(<div className="playlist-save-toast" role="status">
      {confirmed ? "Выбор плейлистов сохранён." : null}
    </div>, document.body)}
  </>;
}

type Selection = { saved: boolean; selected: boolean; uncertain?: boolean };

export function SaveDialog({ username, id, onClose, onSessionExpired, onChange, onConfirmed }: {
  username: string;
  id: string;
  onClose: () => void;
  onSessionExpired: () => void;
  onChange?: () => void;
  onConfirmed: () => void;
}) {
  const { items, cursor, loading, problem: listProblem, load, prepend } = useChannelPlaylists(username);
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const [savedAtCreation, setSavedAtCreation] = useState<readonly string[]>([]);
  const [selection, setSelection] = useState(new Map<string, Selection>());
  const mutation = useRef<AbortController | null>(null);
  const newButton = useRef<HTMLButtonElement>(null);

  useEffect(() => () => mutation.current?.abort(), []);

  function closeForm() {
    setCreating(false);
    requestAnimationFrame(() => newButton.current?.focus());
  }

  async function createAndSave(input: PlaylistInput) {
    if (mutation.current) return;
    const controller = new AbortController();
    mutation.current = controller;
    setBusy(true);
    setProblem("");
    setNotice("");
    let created: Playlist | undefined;
    try {
      created = await createPlaylist(input, controller.signal);
      controller.signal.throwIfAborted();
      await setPlaylistItem(created.id, id, true, controller.signal);
      controller.signal.throwIfAborted();
      const playlistId = created.id;
      setSavedAtCreation((current) => [...current, playlistId]);
      setNotice("Видео добавлено в новый плейлист.");
      onChange?.();
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else setProblem(created ? `Плейлист создан. Не удалось добавить видео. ${playlistError(error)}`
        : playlistError(error));
    } finally {
      if (!controller.signal.aborted) {
        if (created) {
          prepend(created);
          closeForm();
        }
        mutation.current = null;
        setBusy(false);
      }
    }
  }

  async function confirmSelection() {
    if (mutation.current) return;
    const controller = new AbortController();
    mutation.current = controller;
    setBusy(true);
    setProblem("");
    setNotice("");
    let changed = false;
    let pendingId: string | undefined;
    try {
      const changes = [...selection].filter(([, item]) => item.saved !== item.selected || item.uncertain);
      if (!changes.length) {
        onConfirmed();
        return;
      }
      const token = await csrfToken(controller.signal);
      for (const [playlistId, item] of changes) {
        pendingId = playlistId;
        await setPlaylistItem(playlistId, id, item.selected, controller.signal, token);
        controller.signal.throwIfAborted();
        changed = true;
        pendingId = undefined;
        setSelection((current) => new Map(current).set(playlistId, { saved: item.selected, selected: item.selected }));
      }
      onConfirmed();
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else {
        const failedId = pendingId;
        const failed = failedId && selection.get(failedId);
        const uncertain = !(error instanceof ApiError && error.status >= 400 && error.status < 500);
        if (failedId && failed && uncertain) {
          // A lost response can conceal a write. Reapply the desired membership on retry.
          setSelection((current) => new Map(current).set(failedId, { ...failed, uncertain: true }));
        }
        const message = playlistError(error);
        setProblem(changed ? `Часть изменений сохранена. ${message}` : message);
      }
    } finally {
      if (!controller.signal.aborted) {
        mutation.current = null;
        setBusy(false);
        if (changed) onChange?.();
      }
    }
  }

  return <PlaylistDialog title={creating ? "Новый плейлист" : "Сохранить в плейлист"} busy={busy} onClose={onClose}>
    {creating && <PlaylistForm busy={busy} onSubmit={createAndSave} onCancel={() => {
      setProblem("");
      closeForm();
    }} />}
    <div hidden={creating}>
      {items.length > 0 && <ul className="playlist-save-list">
        {items.map((playlist) => <li key={playlist.id}><Membership playlist={playlist} videoId={id}
          initiallyAdded={savedAtCreation.includes(playlist.id)} busy={busy} selection={selection.get(playlist.id)}
          onSelect={(saved, selected) => setSelection((current) => {
            const previous = current.get(playlist.id);
            return new Map(current).set(playlist.id, { saved: previous?.saved ?? saved, selected, uncertain: previous?.uncertain });
          })} /></li>)}
      </ul>}
      {loading && <p className="feedback" role="status">Загружаем плейлисты…</p>}
      {!loading && !items.length && !listProblem && <p className="muted">У вас пока нет плейлистов.</p>}
      {listProblem && <p className="feedback error" role="alert">{listProblem}</p>}
      {(cursor || listProblem) && <button className="button button-plain" type="button" disabled={loading || busy}
        onClick={load}>{listProblem ? "Повторить загрузку" : "Показать ещё"}</button>}
      <div className="studio-dialog-actions playlist-save-actions">
        <button ref={newButton} data-dialog-focus className="button button-subtle" type="button"
          disabled={loading || busy} onClick={() => {
            setProblem("");
            setNotice("");
            setCreating(true);
          }}><Icon name="plus" />Создать плейлист</button>
        <button className="button button-primary" type="button" disabled={loading || busy}
          onClick={() => void confirmSelection()}>{busy ? "Сохраняем…" : "Готово"}</button>
      </div>
    </div>
    {notice && <p className="feedback success" role="status">{notice}</p>}
    {problem && <p className="feedback error" role="alert">{problem}</p>}
  </PlaylistDialog>;
}

function Membership({ playlist, videoId, initiallyAdded, busy, selection, onSelect }: {
  playlist: Playlist;
  videoId: string;
  initiallyAdded: boolean;
  busy: boolean;
  selection?: Selection;
  onSelect: (saved: boolean, selected: boolean) => void;
}) {
  const [checked, setChecked] = useState<boolean | undefined>(initiallyAdded ? true : undefined);
  const [problem, setProblem] = useState("");
  const [revision, setRevision] = useState(0);
  const id = playlist.id;

  useEffect(() => {
    const controller = new AbortController();
    if (!initiallyAdded || revision) {
      readPlaylistItems(id, controller.signal).then((items) => {
        if (!controller.signal.aborted) setChecked(items.some((item) => item.id === videoId));
      }).catch((error: unknown) => {
        if (!controller.signal.aborted) setProblem(playlistError(error));
      });
    }
    return () => controller.abort();
  }, [id, videoId, initiallyAdded, revision]);

  return <>
    <div className="playlist-membership">
      <label>
        <input type="checkbox" checked={selection?.selected ?? checked ?? false} disabled={busy || checked === undefined}
          aria-busy={(checked === undefined && !problem) || busy} onChange={(event) => {
            if (checked !== undefined) onSelect(checked, event.currentTarget.checked);
          }} />
        <span>{playlist.title}</span>
      </label>
      <PlaylistVisibility value={playlist.visibility} />
    </div>
    {problem && <p className="feedback error" role="alert">{problem}</p>}
    {problem && <button className="button button-plain" type="button" disabled={busy} onClick={() => {
      setProblem("");
      setChecked(undefined);
      setRevision((value) => value + 1);
    }}>Проверить членство</button>}
  </>;
}
