import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { deleteStudioVideo, errorMessage, hasStatus, listGrants, patchStudioVideo, setGrant } from "./api";
import type { Grant, StudioVideo, VideoPatch, Visibility } from "./api";
import { Icon } from "./Icon";
import { VideoDate } from "./MediaDetails";

export type StudioAction =
  | { kind: "edit" }
  | { kind: "grants" }
  | { kind: "save" }
  | { kind: "delete" }
  | { kind: "visibility"; visibility: Visibility };

export const visibilityLabels: Record<Visibility, string> = {
  PUBLIC: "Публичное",
  PRIVATE: "Приватное",
};

function StudioDialog({ title, busy, onClose, children }: {
  title: string;
  busy: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useLayoutEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    dialog.showModal();
    dialog.querySelector<HTMLElement>("[data-dialog-focus]")?.focus();
    return () => dialog.close();
  }, []);

  return <dialog ref={ref} className="studio-dialog" aria-labelledby={titleId}
    onCancel={(event) => {
      event.preventDefault();
      if (!busy) onClose();
    }}>
    <div className="dialog-heading">
      <h2 id={titleId}>{title}</h2>
      <button className="icon-button" type="button" aria-label="Закрыть" disabled={busy} onClick={onClose}>
        <Icon name="close" />
      </button>
    </div>
    <div className="dialog-body">{children}</div>
  </dialog>;
}

export function VideoActionDialog({ action, video, onClose, onPatched, onDeleted, onSessionExpired }: {
  action: Exclude<StudioAction, { kind: "grants" | "save" }>;
  video: StudioVideo;
  onClose: () => void;
  onPatched: (video: StudioVideo, message: string) => void;
  onDeleted: (id: string) => void;
  onSessionExpired: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const request = useRef<AbortController>(null);
  const initial = useRef({ title: video.title, description: video.description });
  const edit = action.kind === "edit";
  const remove = action.kind === "delete";
  const newVisibility = action.kind === "visibility" ? action.visibility : undefined;

  useEffect(() => () => request.current?.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (request.current) return;

    let patch: VideoPatch = newVisibility ? { visibility: newVisibility } : {};
    if (edit) {
      const data = new FormData(event.currentTarget);
      const enteredTitle = String(data.get("title"));
      const title = enteredTitle === initial.current.title ? enteredTitle : enteredTitle.trim();
      const description = String(data.get("description"));
      if (!/\S/.test(title) || [...title].length > 120 || [...description].length > 5000) {
        setProblem("Название должно содержать от 1 до 120 символов, описание — до 5000.");
        return;
      }
      patch = {
        ...(title !== initial.current.title ? { title } : {}),
        ...(description !== initial.current.description ? { description } : {}),
      };
      if (Object.keys(patch).length === 0) {
        onClose();
        return;
      }
    }

    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setProblem("");
    try {
      if (remove) {
        await deleteStudioVideo(video.id, controller.signal);
        if (!controller.signal.aborted) onDeleted(video.id);
      } else {
        const updated = await patchStudioVideo(video.id, patch, controller.signal);
        if (!controller.signal.aborted) onPatched(updated, edit ? "Изменения сохранены." : "Видимость изменена.");
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else setProblem(errorMessage(error));
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <StudioDialog title={edit ? "Редактировать видео" : remove ? "Удалить видео" : "Изменить видимость"}
    busy={busy} onClose={onClose}>
    <form className="studio-dialog-form" onSubmit={submit}>
      {edit && <fieldset disabled={busy}>
        <label className="field">Название<input name="title" defaultValue={initial.current.title}
          data-dialog-focus required /></label>
        <label className="field">Описание<textarea name="description" defaultValue={initial.current.description}
          rows={4} /></label>
      </fieldset>}
      {remove && <p>Удалить видео «{video.title}»? Это действие необратимо.</p>}
      {newVisibility && <p>Изменить видимость видео «{video.title}» на «{visibilityLabels[newVisibility]}»?
        {newVisibility === "PUBLIC" && " Ранее выданные разрешения будут удалены."}
      </p>}
      {problem && <p className="feedback error" role="alert">{problem}</p>}
      <div className="studio-dialog-actions">
        <button className="button button-subtle" type="button" disabled={busy} onClick={onClose}
          data-dialog-focus={!edit ? "" : undefined}>Отмена</button>
        <button className={remove ? "button button-danger" : "button button-primary"} type="submit" disabled={busy}>
          {busy ? "Сохраняем…" : remove ? "Удалить навсегда" : "Сохранить"}
        </button>
      </div>
    </form>
  </StudioDialog>;
}

export function normalizeGrantUsername(input: string) {
  return input.trim().toLowerCase().replace(/^@/, "");
}

function grantError(error: unknown, granted: boolean) {
  if (hasStatus(error, 404)) return "Пользователь не найден или видео стало недоступно.";
  if (hasStatus(error, 409)) return granted
    ? "Доступ можно выдать только другому пользователю и только к приватному видео."
    : "Доступ можно отозвать только у другого пользователя и только для приватного видео.";
  return errorMessage(error);
}

export function GrantsDialog({ video, onClose, onSessionExpired }: {
  video: StudioVideo;
  onClose: () => void;
  onSessionExpired: () => void;
}) {
  const [items, setItems] = useState<Grant[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [username, setUsername] = useState("");
  const [problem, setProblem] = useState("");
  const [listProblem, setListProblem] = useState("");
  const [notice, setNotice] = useState("");
  const read = useRef<AbortController>(null);
  const write = useRef<AbortController>(null);
  const id = video.id;
  const isPrivate = video.visibility === "PRIVATE";

  useEffect(() => () => write.current?.abort(), []);

  useEffect(() => {
    if (!isPrivate) return;
    const controller = new AbortController();
    read.current = controller;
    listGrants(id, null, controller.signal).then((page) => {
      if (controller.signal.aborted) return;
      setItems(page.items);
      setCursor(page.next_cursor);
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else setListProblem(errorMessage(error));
    }).finally(() => {
      if (read.current === controller) {
        read.current = null;
        setLoading(false);
      }
    });
    return () => {
      read.current?.abort();
      read.current = null;
    };
  }, [id, isPrivate, attempt, onSessionExpired]);

  function refresh() {
    setLoading(true);
    setListProblem("");
    setAttempt((value) => value + 1);
  }

  async function loadMore() {
    if (!cursor || read.current || write.current) return;
    const controller = new AbortController();
    read.current = controller;
    setLoading(true);
    setListProblem("");
    try {
      const page = await listGrants(id, cursor, controller.signal);
      if (controller.signal.aborted) return;
      setItems((current) => {
        const known = new Set(current.map((item) => item.username));
        return [...current, ...page.items.filter((item) => !known.has(item.username))];
      });
      setCursor(page.next_cursor);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else setListProblem(errorMessage(error));
    } finally {
      if (read.current === controller) {
        read.current = null;
        setLoading(false);
      }
    }
  }

  async function changeGrant(recipient: string, granted: boolean) {
    if (read.current || write.current || !isPrivate) return;
    setNotice("");
    setProblem("");
    if (!/^[a-z0-9_]{3,32}$/.test(recipient)) {
      setProblem("Введите username из 3–32 строчных латинских букв, цифр или знаков подчёркивания.");
      return;
    }
    const controller = new AbortController();
    write.current = controller;
    setBusy(true);
    try {
      await setGrant(id, recipient, granted, controller.signal);
      if (controller.signal.aborted) return;
      setNotice(granted ? `Доступ предоставлен @${recipient}.` : `Доступ @${recipient} отозван.`);
      if (granted) setUsername("");
      else setItems((current) => current.filter((item) => item.username !== recipient));
      refresh();
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else setProblem(grantError(error, granted));
    } finally {
      write.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <StudioDialog title="Приватный доступ" busy={busy} onClose={onClose}>
    <div className="studio-grants">
      <p><strong>{video.title}</strong></p>
      <p className="visibility"><Icon name={isPrivate ? "lock" : "globe"} />{visibilityLabels[video.visibility]}</p>
      {isPrivate ? <>
        {(video.status !== "READY" || video.moderation !== "VISIBLE") &&
          <p className="muted">Приглашённые смогут смотреть видео, когда оно будет готово и доступно для просмотра.</p>}
        <form className="grant-form" onSubmit={(event) => {
          event.preventDefault();
          void changeGrant(normalizeGrantUsername(username), true);
        }}>
          <label className="field">Имя пользователя (@username)
            <input name="username" placeholder="@username" value={username} onChange={(event) =>
              setUsername(event.currentTarget.value)} disabled={busy} autoCapitalize="none" spellCheck={false}
              data-dialog-focus required />
          </label>
          <button className="button button-primary" type="submit" disabled={busy || loading}>Предоставить доступ</button>
        </form>
        {problem && <p className="feedback error" role="alert">{problem}</p>}
        {notice && <p className="feedback" role="status">{notice}</p>}
        <h3>Кому предоставлен доступ</h3>
        {items.length > 0 && <ul className="grant-list">
          {items.map((grant) => <li key={grant.username}>
            <div><strong>@{grant.username}</strong><VideoDate date={grant.created_at} /></div>
            <button className="button button-subtle" type="button" disabled={busy || loading}
              aria-label={`Отозвать доступ @${grant.username}`}
              onClick={() => void changeGrant(grant.username, false)}>Отозвать</button>
          </li>)}
        </ul>}
        {loading && <p className="muted" role="status">Загружаем список доступа…</p>}
        {!items.length && !loading && !listProblem && <p className="muted">Вы ещё никому не предоставили доступ.</p>}
        {listProblem && <p className="feedback error" role="alert">{listProblem}</p>}
        {cursor && <button className="button button-subtle" type="button" onClick={() => void loadMore()}
          disabled={busy || loading}>Показать ещё</button>}
        {listProblem && !cursor && <button className="button button-subtle" type="button" onClick={refresh}
          disabled={busy || loading}>Повторить</button>}
      </> : <p className="muted">Именные разрешения доступны только для приватных видео.</p>}
    </div>
  </StudioDialog>;
}
