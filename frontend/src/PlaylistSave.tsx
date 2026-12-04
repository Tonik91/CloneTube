import { useEffect, useRef, useState } from "react";
import { createPlaylist, hasStatus, setPlaylistItem } from "./api";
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
  if (!user) return <Link className="button button-subtle" href={authUrl("login", returnTo)}
    aria-label="Войти, чтобы сохранить видео"><Icon name="bookmark" />Сохранить</Link>;

  return <>
    <button className="button button-subtle" type="button" onClick={() => setOpen(true)}
      aria-haspopup="dialog"><Icon name="bookmark" />Сохранить</button>
    {open && <SaveDialog username={user.username} id={id} onClose={() => setOpen(false)}
      onSessionExpired={onSessionExpired} onChange={onChange} />}
  </>;
}

export function SaveDialog({ username, id, onClose, onSessionExpired, onChange }: {
  username: string;
  id: string;
  onClose: () => void;
  onSessionExpired: () => void;
  onChange?: () => void;
}) {
  const { items, cursor, loading, problem: listProblem, load, prepend } = useChannelPlaylists(username);
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const [savedAtCreation, setSavedAtCreation] = useState<readonly string[]>([]);
  const create = useRef<AbortController | null>(null);
  const newButton = useRef<HTMLButtonElement>(null);

  useEffect(() => () => create.current?.abort(), []);

  function closeForm() {
    setCreating(false);
    requestAnimationFrame(() => newButton.current?.focus());
  }

  async function createAndSave(input: PlaylistInput) {
    if (create.current) return;
    const controller = new AbortController();
    create.current = controller;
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
        create.current = null;
        setBusy(false);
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
          initiallyAdded={savedAtCreation.includes(playlist.id)} onSessionExpired={onSessionExpired} onChange={onChange} /></li>)}
      </ul>}
      {loading && <p className="feedback" role="status">Загружаем плейлисты…</p>}
      {!loading && !items.length && !listProblem && <p className="muted">У вас пока нет плейлистов.</p>}
      {listProblem && <p className="feedback error" role="alert">{listProblem}</p>}
      {(cursor || listProblem) && <button className="button button-plain" type="button" disabled={loading}
        onClick={load}>{listProblem ? "Повторить загрузку" : "Показать ещё"}</button>}
      <button ref={newButton} data-dialog-focus className="button button-subtle playlist-new-button" type="button"
        disabled={loading} onClick={() => {
          setProblem("");
          setNotice("");
          setCreating(true);
        }}><Icon name="plus" />Создать плейлист</button>
    </div>
    {notice && <p className="feedback success" role="status">{notice}</p>}
    {problem && <p className="feedback error" role="alert">{problem}</p>}
  </PlaylistDialog>;
}

function Membership({ playlist, videoId, initiallyAdded, onSessionExpired, onChange }: {
  playlist: Playlist;
  videoId: string;
  initiallyAdded: boolean;
  onSessionExpired: () => void;
  onChange?: () => void;
}) {
  const [checked, setChecked] = useState<boolean | undefined>(initiallyAdded ? true : undefined);
  const [problem, setProblem] = useState("");
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const mutation = useRef<AbortController | null>(null);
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
    return () => {
      controller.abort();
      mutation.current?.abort();
    };
  }, [id, videoId, initiallyAdded, revision]);

  async function toggle() {
    if (checked === undefined || mutation.current) return;
    const controller = new AbortController();
    mutation.current = controller;
    setBusy(true);
    setProblem("");
    try {
      await setPlaylistItem(id, videoId, !checked, controller.signal);
      if (controller.signal.aborted) return;
      setChecked(!checked);
      onChange?.();
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else setProblem(playlistError(error));
    } finally {
      if (!controller.signal.aborted) {
        mutation.current = null;
        setBusy(false);
      }
    }
  }

  return <>
    <div className="playlist-membership">
      <label>
        <input type="checkbox" checked={checked === true} disabled={busy || checked === undefined}
          aria-busy={(checked === undefined && !problem) || busy} onChange={toggle} />
        <span>{playlist.title}</span>
      </label>
      <PlaylistVisibility value={playlist.visibility} />
    </div>
    {problem && <p className="feedback error" role="alert">{problem}</p>}
    {problem && <button className="button button-plain" type="button" onClick={() => {
      setProblem("");
      setChecked(undefined);
      setRevision((value) => value + 1);
    }}>Проверить членство</button>}
  </>;
}
