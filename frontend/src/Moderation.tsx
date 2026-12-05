import { useCallback, useEffect, useRef, useState } from "react";
import { errorMessage, getWatch, hasStatus, listReports, moderateVideo, reviewReport } from "./api";
import type { Report, ReportStatus, ReviewDecision, WatchVideo } from "./api";
import { Icon } from "./Icon";
import { Thumbnail, VideoDate } from "./MediaDetails";
import { Link, watchUrl } from "./navigation";
import { PlaylistDialog } from "./PlaylistForm";
import { reportReasons } from "./ReportDialog";

const statuses: Record<ReportStatus, string> = { OPEN: "Открытые", RESOLVED: "Решённые", DISMISSED: "Отклонённые" };
const statusNames: Record<ReportStatus, string> = { OPEN: "Открыта", RESOLVED: "Решена", DISMISSED: "Отклонена" };
const actions: Record<ReviewDecision, string> = {
  DISMISS: "Отклонить жалобу", RESOLVE: "Завершить рассмотрение", HIDE: "Скрыть видео", RESTORE: "Восстановить видео",
};
const results: Record<ReviewDecision, string> = {
  DISMISS: "Жалоба отклонена.", RESOLVE: "Жалоба решена.", HIDE: "Видео скрыто.", RESTORE: "Видео восстановлено.",
};

export function reportStatus(value: string | null): ReportStatus {
  return value === "RESOLVED" || value === "DISMISSED" ? value : "OPEN";
}

type VideoDecision = "HIDE" | "RESTORE";
type PendingAction = { report: Report; kind: "review" } |
  { report: Report; kind: "video"; decision?: VideoDecision };
type Target = Pick<WatchVideo, "title" | "duration_ms" | "thumbnail_url" | "visibility">;
type QueueProps = {
  status: ReportStatus;
  onFilter: (status: ReportStatus) => void;
  onSessionExpired: () => void;
  onAccessDenied: () => void;
};

export function Moderation(props: QueueProps) {
  // Only successful actions in this view can attest to HIDDEN. Watch's 404 is ambiguous.
  const hidden = useRef(new Set<string>());
  return <ReportQueue {...props} key={props.status} hidden={hidden.current} />;
}

function ReportQueue({ status, onFilter, onSessionExpired, onAccessDenied, hidden }: QueueProps & { hidden: Set<string> }) {
  const [items, setItems] = useState<Report[]>([]);
  const [targets, setTargets] = useState<Map<string, Target | null>>(new Map());
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState<PendingAction>();
  const [outcome, setOutcome] = useState<ReviewDecision>();
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController>(null);
  const mutation = useRef<AbortController>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  const handleAccess = useCallback((error: unknown) => {
    if (hasStatus(error, 401)) {
      onSessionExpired();
      return true;
    }
    if (!hasStatus(error, 403)) return false;
    request.current?.abort();
    request.current = null;
    setItems([]);
    setTargets(new Map());
    hidden.clear();
    setCursor(null);
    setPending(undefined);
    setNotice("");
    setLoading(false);
    setProblem("Доступ к очереди жалоб отклонён. Обновите очередь, чтобы повторить проверку.");
    onAccessDenied();
    return true;
  }, [onSessionExpired, onAccessDenied, hidden]);

  const loadPage = useCallback(async (next: string | null) => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setProblem("");
    try {
      const page = await listReports(status, next, controller.signal);
      if (controller.signal.aborted) return;
      const videoIds = [...new Set(page.items.map(({ video_id }) => video_id))];
      setTargets((current) => {
        const remaining = next ? new Map(current) : new Map<string, Target | null>();
        for (const id of videoIds) remaining.delete(id);
        return remaining;
      });
      setItems((current) => {
        if (!next) return page.items;
        const seen = new Set(current.map(({ id }) => id));
        return [...current, ...page.items.filter(({ id }) => !seen.has(id))];
      });
      setCursor(page.next_cursor);
      const results = await Promise.allSettled(videoIds.map(async (id): Promise<[string, Target | null]> => {
        try {
          const { title, duration_ms, thumbnail_url, visibility } = await getWatch(id, controller.signal);
          return [id, { title, duration_ms, thumbnail_url, visibility }];
        } catch (error) {
          if (!hasStatus(error, 404)) throw error;
          return [id, null];
        }
      }));
      if (controller.signal.aborted) return;
      const details = results.flatMap((result) => result.status === "fulfilled" ? [result.value] : []);
      const failure = results.find((result) => result.status === "rejected");
      if (failure?.status === "rejected" && handleAccess(failure.reason)) return;
      for (const [id, target] of details) if (target) hidden.delete(id);
      setTargets((current) => new Map([...current, ...details]));
      if (failure?.status === "rejected") setProblem("Не удалось проверить доступность некоторых видео. Обновите очередь.");
    } catch (error) {
      if (!controller.signal.aborted && !handleAccess(error)) setProblem(errorMessage(error));
    } finally {
      if (request.current === controller) {
        request.current = null;
        setLoading(false);
      }
    }
  }, [status, handleAccess, hidden]);

  useEffect(() => {
    void loadPage(null);
    return () => {
      request.current?.abort();
      request.current = null;
      mutation.current?.abort();
    };
  }, [loadPage]);

  async function apply(report: Report, decision: ReviewDecision) {
    if (mutation.current || request.current) return;
    const controller = new AbortController();
    mutation.current = controller;
    setBusy(true);
    setProblem("");
    setNotice("");
    try {
      if (report.status === "OPEN") await reviewReport(report.id, decision, controller.signal);
      else if (decision === "HIDE" || decision === "RESTORE") {
        await moderateVideo(report, decision === "HIDE" ? "HIDDEN" : "VISIBLE", controller.signal);
      }
      if (controller.signal.aborted) return;
      if (decision === "HIDE") hidden.add(report.video_id);
      if (decision === "RESTORE") hidden.delete(report.video_id);
      setPending(undefined);
      setItems([]);
      setTargets(new Map());
      setCursor(null);
      setNotice(results[decision]);
      requestAnimationFrame(() => heading.current?.focus());
      void loadPage(null);
    } catch (error) {
      if (controller.signal.aborted || handleAccess(error)) return;
      if (hasStatus(error, 404)) {
        if (decision === "HIDE" || decision === "RESTORE") {
          hidden.delete(report.video_id);
          setTargets((current) => new Map(current).set(report.video_id, null));
          setPending(undefined);
          requestAnimationFrame(() => heading.current?.focus());
        }
        setProblem("Жалоба или видео недоступны для этого действия.");
      } else if (hasStatus(error, 409)) setProblem("Жалоба уже рассмотрена. Обновите очередь.");
      else setProblem(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) {
        mutation.current = null;
        setBusy(false);
      }
    }
  }

  const directDecision = pending?.kind === "video" ? pending.decision : undefined;
  const selected = directDecision ?? outcome;
  const videoAction = pending?.kind === "video";
  const choices: readonly ReviewDecision[] = videoAction ? ["HIDE", "RESTORE"] : ["DISMISS", "RESOLVE"];
  const dialogTitle = directDecision ? `${actions[directDecision]}?` : videoAction ? "Действия с видео" : actions.RESOLVE;

  function openAction(action: PendingAction) {
    setProblem("");
    setOutcome(undefined);
    setPending(action);
  }
  return <section className="staff-page">
    <div className="page-heading"><h1 ref={heading} tabIndex={-1}>Модерация</h1></div>
    <div className="staff-controls">
      <label className="field">Статус жалобы
        <select value={status} disabled={busy} onChange={(event) => onFilter(reportStatus(event.currentTarget.value))}>
          {Object.entries(statuses).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
        </select>
      </label>
      <button type="button" className="button button-subtle" disabled={loading || busy} onClick={() => {
        setNotice("");
        setItems([]);
        setTargets(new Map());
        setCursor(null);
        hidden.clear();
        void loadPage(null);
      }}><Icon name="refresh" />Обновить</button>
    </div>
    {notice && <p className="feedback success" role="status">{notice}</p>}
    {problem && !pending && <p className="feedback error" role="alert">{problem}</p>}
    {items.length > 0 && <ul className="moderation-list" aria-label="Жалобы">
      {items.map((report) => {
        const target = targets.get(report.video_id);
        const publicTarget = target?.visibility === "PUBLIC" ? target : null;
        const videoDecision = target ? "HIDE" : target === null && hidden.has(report.video_id) ? "RESTORE" : undefined;
        return <li key={report.id} className="moderation-report">
          <div className="moderation-report-heading">
            <h2>{reportReasons[report.reason]}</h2>
            <p><span className="moderation-status">{statusNames[report.status]}</span> <VideoDate date={report.created_at} /></p>
          </div>
          <div className="moderation-target">
            {publicTarget ? <Link className="moderation-thumbnail" href={watchUrl(report.video_id)}
              aria-label={`Смотреть видео «${publicTarget.title}»`}>
              <Thumbnail source={publicTarget.thumbnail_url} duration={publicTarget.duration_ms} />
            </Link> : <div className="moderation-thumbnail" role="img" aria-label="Превью недоступно"><Thumbnail /></div>}
            <div className="moderation-target-details">
              {publicTarget && <p className="moderation-video-title">{publicTarget.title}</p>}
              <p className="moderation-id">Видео <code>{report.video_id}</code></p>
              <p className="moderation-id">Жалоба <code>{report.id}</code></p>
              {!target || report.description === null ? <p className="muted">Описание отсутствует или недоступно.</p>
                : <p className="moderation-description">{report.description}</p>}
            </div>
          </div>
          <div className="moderation-actions">
            {report.status === "OPEN" && <button type="button" className="button button-subtle" aria-haspopup="dialog"
              disabled={busy || loading} onClick={() => openAction({ report, kind: "review" })}>{actions.RESOLVE}</button>}
            <button type="button" className="button button-subtle" aria-haspopup="dialog"
              disabled={busy || loading} onClick={() => openAction({ report, kind: "video", decision: videoDecision })}>
              {videoDecision ? actions[videoDecision] : "Действия с видео"}
            </button>
          </div>
        </li>;
      })}
    </ul>}
    {loading && <p className="feedback" role="status">Загружаем жалобы…</p>}
    {!loading && !items.length && !problem && <p className="staff-empty">Жалоб с таким статусом пока нет.</p>}
    {cursor && <button className="button button-subtle load-more" type="button" disabled={loading || busy}
      onClick={() => void loadPage(cursor)}>Показать ещё</button>}
    {pending && <PlaylistDialog title={dialogTitle} busy={busy} onClose={() => setPending(undefined)}>
      <div className="moderation-dialog-body">
        {videoAction && !directDecision && <p>Состояние видео неизвестно. Сервер проверит, доступно ли выбранное действие.</p>}
        {!directDecision && <label className="field">{videoAction ? "Действие с видео" : "Результат рассмотрения"}
          <select data-dialog-focus value={outcome ?? ""} disabled={busy} onChange={(event) => {
            const value = event.currentTarget.value;
            setOutcome(choices.find((decision) => decision === value));
          }}>
            <option value="" disabled>{videoAction ? "Выберите действие" : "Выберите результат"}</option>
            {choices.map((decision) => <option key={decision} value={decision}>{actions[decision]}</option>)}
          </select>
        </label>}
        {videoAction && selected && <>
          <p>{selected === "HIDE" ? "Видео станет недоступно для просмотра." :
            "Видео снова смогут смотреть зрители, у которых есть доступ."}</p>
          {pending.report.status === "OPEN" && <p>Жалоба будет отмечена как решённая.</p>}
        </>}
        {problem && <p className="feedback error" role="alert">{problem}</p>}
        <div className="studio-dialog-actions">
          <button type="button" className="button button-plain" data-dialog-focus={directDecision ? "" : undefined} disabled={busy}
            onClick={() => setPending(undefined)}>Отмена</button>
          <button type="button" className="button button-primary" disabled={busy || !selected}
            onClick={() => { if (selected) void apply(pending.report, selected); }}>{busy ? "Сохраняем…" : "Подтвердить"}</button>
        </div>
      </div>
    </PlaylistDialog>}
  </section>;
}
