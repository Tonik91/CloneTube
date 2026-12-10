import { useId, useLayoutEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import type { PlaylistInput, Visibility } from "./api";
import { Icon } from "./Icon";
import "./playlists.css";

export const playlistVisibility: Record<Visibility, string> = { PUBLIC: "Публичный", PRIVATE: "Приватный" };

export function PlaylistVisibility({ value }: { value: Visibility }) {
  return <span className="playlist-visibility">
    <Icon name={value === "PUBLIC" ? "globe" : "lock"} />{playlistVisibility[value]}
  </span>;
}

export function PlaylistDialog({ title, children, onClose, busy, descriptionId }: {
  title: string;
  descriptionId?: string;
  children: ReactNode;
  onClose: () => void;
  busy: boolean;
}) {
  const element = useRef<HTMLDialogElement>(null);
  const heading = useId();
  useLayoutEffect(() => {
    const dialog = element.current;
    if (!dialog) return;
    const opener = document.activeElement;
    dialog.showModal();
    dialog.querySelector<HTMLElement>("[data-dialog-focus]")?.focus();
    return () => {
      dialog.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);

  return <dialog ref={element} className="studio-dialog playlist-dialog" aria-labelledby={heading} aria-describedby={descriptionId}
    onCancel={(event) => {
      event.preventDefault();
      if (!busy) onClose();
    }}>
    <div className="dialog-heading">
      <h2 id={heading}>{title}</h2>
      <button type="button" className="icon-button" aria-label="Закрыть" disabled={busy} onClick={onClose}>
        <Icon name="close" />
      </button>
    </div>
    <div className="dialog-body">{children}</div>
  </dialog>;
}

export function PlaylistForm({ initial, busy, onSubmit, onCancel }: {
  initial?: PlaylistInput;
  busy: boolean;
  onSubmit: (input: PlaylistInput) => void;
  onCancel: () => void;
}) {
  const [title, setTitle] = useState(initial?.title ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [visibility, setVisibility] = useState<Visibility>(initial?.visibility ?? "PRIVATE");
  const titleField = useRef<HTMLInputElement>(null);
  const tooLong = [...title.trim()].length > 120 || [...description].length > 2000;

  useLayoutEffect(() => titleField.current?.focus(), []);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!busy && !tooLong && title.trim()) onSubmit({ title: title.trim(), description, visibility });
  }

  return <form className="studio-dialog-form playlist-form" onSubmit={submit}>
    <fieldset disabled={busy}>
      <label>Название
        <input ref={titleField} data-dialog-focus required maxLength={240} value={title}
          onChange={(event) => setTitle(event.currentTarget.value)} />
      </label>
      <label>Описание
        <textarea maxLength={4000} rows={3} value={description}
          onChange={(event) => setDescription(event.currentTarget.value)} />
      </label>
      <label>Видимость
        <select value={visibility} onChange={(event) => setVisibility(event.currentTarget.value as Visibility)}>
          <option value="PRIVATE">Приватный</option>
          <option value="PUBLIC">Публичный</option>
        </select>
      </label>
      {tooLong && <p className="feedback error" role="alert">
        Допустимо до 120 символов в названии и до 2000 символов в описании.
      </p>}
      <div className="studio-dialog-actions">
        <button className="button button-plain" type="button" onClick={onCancel}>Отмена</button>
        <button className="button button-primary" type="submit" disabled={!title.trim() || tooLong}>
          {busy ? "Сохраняем…" : initial ? "Сохранить" : "Создать"}
        </button>
      </div>
    </fieldset>
  </form>;
}
