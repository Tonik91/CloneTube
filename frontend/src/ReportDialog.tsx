import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { createReport, errorMessage, getWatch, hasStatus } from "./api";
import type { ReportReason, User } from "./api";
import { Icon } from "./Icon";
import { Link, authUrl } from "./navigation";
import { PlaylistDialog } from "./PlaylistForm";
import "./moderation.css";

export const reportReasons: Record<ReportReason, string> = {
  SPAM: "Спам",
  ABUSE: "Оскорбления или злоупотребления",
  OTHER: "Другое",
};

const MAX_DESCRIPTION_LENGTH = 1000;

export function ReportVideo({ id, user, returnTo, initialReported, onUnavailable, onSessionExpired }: {
  id: string;
  user: User | null;
  returnTo: string;
  initialReported: boolean;
  onUnavailable: () => void;
  onSessionExpired: () => void;
}) {
  const menu = useRef<HTMLDetailsElement>(null);
  const check = useRef<AbortController>(null);
  const [dialog, setDialog] = useState(false);
  const [reported, setReported] = useState(initialReported);
  const [checking, setChecking] = useState(false);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    function closeOutside(event: PointerEvent) {
      if (menu.current?.open && !menu.current.contains(event.target as Node)) menu.current.open = false;
    }
    document.addEventListener("pointerdown", closeOutside);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
      check.current?.abort();
    };
  }, []);

  async function checkReport() {
    if (!user || check.current) return;
    const controller = new AbortController();
    check.current = controller;
    setChecking(true);
    setProblem("");
    try {
      const video = await getWatch(id, controller.signal);
      if (!controller.signal.aborted) setReported(video.my_open_report);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else if (hasStatus(error, 404)) onUnavailable();
      else setProblem(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) {
        check.current = null;
        setChecking(false);
      }
    }
  }

  return <>
    <details ref={menu} className="video-actions-menu" onKeyDown={(event) => {
      if (event.key === "Escape" && menu.current?.open) {
        menu.current.open = false;
        menu.current.querySelector("summary")?.focus();
      }
    }}>
      <summary className="icon-button button-subtle" aria-label="Действия с видео" onClick={() => {
        if (!menu.current?.open) void checkReport();
      }}><Icon name="more" /></summary>
      <div className="studio-menu-panel">
        {user && reported && <span className="button report-known"><Icon name="flag" />Жалоба отправлена</span>}
        {checking && !reported && <p className="muted" role="status">Проверяем состояние жалобы…</p>}
        {problem && <>
          <p className="feedback error" role="alert">{problem}</p>
          <button type="button" className="button button-plain" onClick={() => void checkReport()}>Повторить</button>
        </>}
        {(!user || !reported && !checking && !problem) &&
          <button type="button" className="button button-plain" aria-haspopup="dialog" onClick={() => {
          if (menu.current) {
            menu.current.open = false;
            menu.current.querySelector("summary")?.focus();
          }
          setDialog(true);
        }}><Icon name="flag" />Пожаловаться</button>}
      </div>
    </details>
    {dialog && (user
      ? <ReportDialog id={id} onClose={() => setDialog(false)} onReportKnown={() => setReported(true)}
        onSessionExpired={onSessionExpired} />
      : <PlaylistDialog title="Пожаловаться на видео" busy={false} onClose={() => setDialog(false)}>
        <p>Войдите, чтобы отправить жалобу на это видео.</p>
        <div className="studio-dialog-actions">
          <button type="button" className="button button-plain" onClick={() => setDialog(false)}>Отмена</button>
          <Link className="button button-primary" data-dialog-focus href={authUrl("login", returnTo)}>Войти</Link>
        </div>
      </PlaylistDialog>)}
  </>;
}

function ReportDialog({ id, onClose, onReportKnown, onSessionExpired }: {
  id: string;
  onClose: () => void;
  onReportKnown: () => void;
  onSessionExpired: () => void;
}) {
  const [reason, setReason] = useState<ReportReason | "">("");
  const [description, setDescription] = useState("");
  const [problem, setProblem] = useState("");
  const [success, setSuccess] = useState(false);
  const [alreadyReported, setAlreadyReported] = useState(false);
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController>(null);
  const done = useRef<HTMLButtonElement>(null);
  const length = [...description].length;

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => { if (success) done.current?.focus(); }, [success]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!reason || length > MAX_DESCRIPTION_LENGTH || request.current || success || alreadyReported) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    try {
      await createReport(id, reason, description, controller.signal);
      if (!controller.signal.aborted) {
        setSuccess(true);
        onReportKnown();
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else if (hasStatus(error, 409)) {
        setAlreadyReported(true);
        onReportKnown();
        setProblem("У вас уже есть открытая жалоба на это видео.");
      }
      else setProblem(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) {
        request.current = null;
        setBusy(false);
      }
    }
  }

  return <PlaylistDialog title="Пожаловаться на видео" busy={busy} onClose={onClose}>
    {success ? <>
      <p className="feedback success" role="status">Жалоба отправлена.</p>
      <div className="studio-dialog-actions">
        <button ref={done} type="button" className="button button-primary" onClick={onClose}>Готово</button>
      </div>
    </> : <form className="studio-dialog-form" onSubmit={submit} aria-busy={busy}>
      <fieldset disabled={busy}>
        <label className="field">Категория
          <select data-dialog-focus required value={reason}
            onChange={(event) => setReason(event.currentTarget.value as ReportReason | "")}>
            <option value="" disabled>Выберите категорию</option>
            {Object.entries(reportReasons).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
        </label>
        <label className="field">Описание (необязательно)
          <textarea rows={3} maxLength={(MAX_DESCRIPTION_LENGTH + 1) * 2} value={description}
            onChange={(event) => setDescription(event.currentTarget.value)} />
        </label>
        <small className="muted">{length} / {MAX_DESCRIPTION_LENGTH}</small>
        {length > MAX_DESCRIPTION_LENGTH &&
          <p className="feedback error" role="alert">Допустимо до {MAX_DESCRIPTION_LENGTH} символов.</p>}
        {problem && <p className="feedback error" role="alert">{problem}</p>}
      </fieldset>
      <div className="studio-dialog-actions">
        <button type="button" className="button button-plain" disabled={busy} onClick={onClose}>Отмена</button>
        <button type="submit" className="button button-primary report-submit"
          disabled={!reason || length > MAX_DESCRIPTION_LENGTH}
          aria-disabled={busy || alreadyReported}>
          Отправить
        </button>
      </div>
    </form>}
  </PlaylistDialog>;
}
