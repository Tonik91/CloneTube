import { useCallback, useEffect, useRef, useState } from "react";
import type { DragEvent, FormEvent } from "react";
import {
  errorMessage,
  getStudio,
  hasStatus,
  listStudio,
  MAX_SOURCE_BYTES,
  uploadVideo,
  thumbnailUrl,
} from "./api";
import type { StudioVideo, Visibility, VideoStatus } from "./api";
import { Icon } from "./Icon";
import { Link, watchUrl } from "./navigation";
import { SaveDialog } from "./PlaylistSave";
import { canAddOwnVideo } from "./playlistData";
import { GrantsDialog, VideoActionDialog, visibilityLabels } from "./StudioDialogs";
import type { StudioAction } from "./StudioDialogs";
import { EmptyState, Thumbnail, VideoDate } from "./VideoPages";

const statusLabels: Record<VideoStatus, string> = {
  UPLOADING: "Ожидает файл",
  QUEUED: "В очереди",
  PROCESSING: "Обрабатывается",
  READY: "Готово",
  FAILED: "Ошибка обработки",
};

const failureLabels = {
  INVALID_MEDIA: "Формат видео не поддерживается.",
  LIMIT_EXCEEDED: "Исходник превышает допустимые ограничения.",
  PROCESSING_ERROR: "Не удалось принять или обработать файл.",
  UPLOAD_EXPIRED: "Время для передачи файла истекло.",
};

const numberFormat = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });

function formatBytes(bytes: number) {
  if (bytes >= 1_000_000) return `${numberFormat.format(bytes / 1_000_000)} МБ`;
  if (bytes >= 1_000) return `${numberFormat.format(bytes / 1_000)} КБ`;
  return `${numberFormat.format(bytes)} Б`;
}

function ProcessingStatus({ video }: { video: StudioVideo }) {
  if (video.moderation === "HIDDEN") return <span className="status-chip status-hidden">Скрыто модератором</span>;
  return <span className={`status-chip status-${video.status.toLowerCase()}`}>{statusLabels[video.status]}</span>;
}

function isPending(video: StudioVideo) {
  return video.status === "UPLOADING" || video.status === "QUEUED" || video.status === "PROCESSING";
}

function UploadDialog({ videos, onClose, onVideo, onSessionExpired }: {
  videos: StudioVideo[];
  onClose: () => void;
  onVideo: (video: StudioVideo) => void;
  onSessionExpired: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [videoId, setVideoId] = useState<string>();
  const video = videos.find((item) => item.id === videoId);
  const [sent, setSent] = useState(0);
  const [busy, setBusy] = useState(false);
  const [transfer, setTransfer] = useState<"sending" | "received" | "failed">("sending");
  const [problem, setProblem] = useState("");
  const upload = useRef<AbortController>(null);

  useEffect(() => {
    dialog.current?.showModal();
    return () => upload.current?.abort();
  }, []);

  function selectFile(input: HTMLInputElement, files: FileList | null) {
    const selected = files?.length === 1 ? files[0] : null;
    if (!selected || selected.size < 1 || selected.size > MAX_SOURCE_BYTES) {
      input.value = "";
      setFile(null);
      setProblem("Выберите один непустой файл размером до 200 МБ.");
      return;
    }
    if (files !== input.files) input.files = files;
    setFile(selected);
    setProblem("");
  }

  function dragOver(event: DragEvent<HTMLLabelElement>) {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = busy ? "none" : "copy";
    setDragging(!busy);
  }

  function drop(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    setDragging(false);
    if (!busy && picker.current && event.dataTransfer.types.includes("Files")) {
      selectFile(picker.current, event.dataTransfer.files);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (!file || file.size < 1 || file.size > MAX_SOURCE_BYTES) {
      setProblem("Выберите непустой файл размером до 200 МБ.");
      return;
    }
    const data = new FormData(event.currentTarget);
    const title = String(data.get("title")).trim();
    const description = String(data.get("description"));
    const visibility = String(data.get("visibility")) as Visibility;
    if (!title || [...title].length > 120 || [...description].length > 5000) {
      setProblem("Название должно содержать от 1 до 120 символов, описание — до 5000.");
      return;
    }

    setBusy(true);
    setProblem("");
    setSent(0);
    setTransfer("sending");
    const controller = new AbortController();
    upload.current = controller;
    let card: StudioVideo | undefined;
    try {
      const queued = await uploadVideo({ title, description, visibility }, file, (created) => {
        card = created;
        setVideoId(created.id);
        onVideo(created);
      }, setSent, controller.signal);
      setSent(file.size);
      setTransfer("received");
      onVideo(queued);
    } catch (error) {
      if (controller.signal.aborted) return;
      setTransfer("failed");
      if (hasStatus(error, 401)) {
        onSessionExpired();
      } else {
        setProblem(card
          ? `${errorMessage(error)} Проверяем состояние карточки.`
          : errorMessage(error));
      }
    } finally {
      upload.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <dialog ref={dialog} className="upload-dialog" aria-labelledby="upload-title" onClose={onClose}
      onCancel={(event) => { if (busy) event.preventDefault(); }}>
      <div className="dialog-heading">
        <h2 id="upload-title">Загрузить видео</h2>
        <button className="icon-button" type="button" aria-label="Закрыть" disabled={busy}
          onClick={() => dialog.current?.close()}><Icon name="close" /></button>
      </div>
      <div className="dialog-body">
        <form className="upload-form" onSubmit={submit} hidden={video !== undefined}>
          <fieldset disabled={busy}>
            <label className={dragging ? "file-picker file-picker-dragging" : "file-picker"}
              onDragOver={dragOver} onDrop={drop}
              onDragLeave={(event) => {
                if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) {
                  setDragging(false);
                }
              }}>
              <span className="file-icon"><Icon name="upload" /></span>
              <span><strong>{file?.name ?? "Выберите видеофайл"}</strong>
                <small>{file ? formatBytes(file.size) : "До 200 МБ"}</small></span>
              <input ref={picker} aria-label="Видеофайл" type="file" accept=".mp4,.mov,.mkv,.webm,video/mp4,video/quicktime,video/webm,video/x-matroska" aria-describedby="source-limits" required
                onChange={(event) => selectFile(event.currentTarget, event.currentTarget.files)} />
            </label>
            <p id="source-limits" className="muted">MP4, MOV, MKV или WebM. До 200 МБ и 10 минут.</p>
            <label className="field">Название
              <input name="title" required placeholder="Название видео" />
            </label>
            <label className="field">Описание
              <textarea name="description" rows={3} />
            </label>
            <label className="field">Видимость
              <select name="visibility" defaultValue="PUBLIC">
                <option value="PUBLIC">Публичное</option>
                <option value="PRIVATE">Приватное</option>
              </select>
            </label>
          </fieldset>
          <button className="button button-primary" type="submit" disabled={busy}>
            {busy ? "Создаём карточку…" : "Начать загрузку"}
          </button>
        </form>

        {video && (
          <div className="upload-status">
            <h3>{video.title}</h3>
            {file && (
              <div className="transfer" data-transfer={transfer}>
                <label htmlFor="transfer-progress">Передача файла</label>
                <progress id="transfer-progress" value={sent} max={file.size} />
                <span>{formatBytes(sent)} / {formatBytes(file.size)}</span>
                {transfer === "sending" && sent === file.size && <p>Ожидаем подтверждение сервера…</p>}
                {transfer === "received" && <p role="status">Файл передан</p>}
                {transfer === "failed" && <p>Передача не подтверждена</p>}
              </div>
            )}
            <div className="processing-line" role="status">
              <span>Обработка</span><ProcessingStatus video={video} />
            </div>
            {!busy && isPending(video) && <p className="muted" role="status">
              Обработка продолжается в фоне. Статус обновится автоматически.
            </p>}
            {video.failure_code && <p className="feedback error" role="alert">{failureLabels[video.failure_code]}</p>}
            {!busy && <button className="button button-subtle" type="button"
              onClick={() => dialog.current?.close()}>К моим видео</button>}
          </div>
        )}
        {problem && <p className="feedback error" role="alert">{problem}</p>}
      </div>
    </dialog>
  );
}

function ReactionStats({ video }: { video: StudioVideo }) {
  const { likes_count: likes, dislikes_count: dislikes } = video;
  if (likes + dislikes === 0) return <span aria-label="Реакций пока нет">—</span>;
  const share = likes / (likes + dislikes) * 100;
  const percent = `${numberFormat.format(share)}%`;
  const exact = `Лайки: ${likes}, дизлайки: ${dislikes}`;
  return <details className="studio-reactions">
    <summary title={exact}>
      <strong>{percent}</strong>
      <meter min={0} max={100} value={share} aria-label="Доля лайков" />
      <span>Лайки: {likes}</span>
    </summary>
    <small>{exact}</small>
  </details>;
}

function VideoActions({ video, onAction }: { video: StudioVideo; onAction: (action: StudioAction) => void }) {
  const menu = useRef<HTMLDetailsElement>(null);
  const trigger = useRef<HTMLElement>(null);

  useEffect(() => {
    function closeOutside(event: PointerEvent) {
      if (menu.current?.open && !menu.current.contains(event.target as Node)) menu.current.open = false;
    }
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key !== "Escape" || !menu.current?.open) return;
      menu.current.open = false;
      trigger.current?.focus();
    }
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, []);

  function select(action: StudioAction) {
    if (menu.current) menu.current.open = false;
    trigger.current?.focus();
    onAction(action);
  }

  return <details ref={menu} className="studio-menu" onBlur={(event) => {
    if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;
  }}>
    <summary ref={trigger} className="icon-button" aria-label={`Действия для ${video.title}`}>
      <Icon name="more" />
    </summary>
    <div className="studio-menu-panel">
      <button className="button button-subtle" type="button" onClick={() => select({ kind: "edit" })}>
        Редактировать
      </button>
      {video.visibility === "PRIVATE" && <button className="button button-subtle" type="button"
        onClick={() => select({ kind: "grants" })}>Приватный доступ</button>}
      {canAddOwnVideo(video) && <button className="button button-subtle" type="button"
        onClick={() => select({ kind: "save" })}>Добавить в плейлист</button>}
      <button className="button button-subtle danger-text" type="button" onClick={() => select({ kind: "delete" })}>
        Удалить видео
      </button>
    </div>
  </details>;
}

function StudioRow({ video, onAction }: { video: StudioVideo; onAction: (action: StudioAction) => void }) {
  const watchable = canAddOwnVideo(video);
  return (
    <tr>
      <th scope="row">
        <div className="studio-video">
          {watchable
            ? <Link href={watchUrl(video.id)} tabIndex={-1} aria-hidden="true">
              <Thumbnail source={thumbnailUrl(video.id)} />
            </Link>
            : <Thumbnail />}
          <div className="studio-video-meta">
            {watchable
              ? <Link href={watchUrl(video.id)} className="studio-title" title={video.title}>{video.title}</Link>
              : <span className="studio-title" title={video.title}>{video.title}</span>}
            <p className="studio-description">{video.description}</p>
          </div>
        </div>
      </th>
      <td><span className="mobile-label">Видимость</span><div className="visibility studio-visibility">
        <Icon name={video.visibility === "PRIVATE" ? "lock" : "globe"} />
        <select value={video.visibility} aria-label={`Видимость видео ${video.title}`} onChange={(event) => {
          const visibility = event.currentTarget.value as Visibility;
          event.currentTarget.value = video.visibility;
          if (visibility !== video.visibility) onAction({ kind: "visibility", visibility });
        }}>
          {Object.entries(visibilityLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </div></td>
      <td className="studio-processing">
        <span className="mobile-label">Статус</span>
        <div aria-live="polite"><ProcessingStatus video={video} /></div>
        {video.failure_code && <small className="inline-error">{failureLabels[video.failure_code]}</small>}
      </td>
      <td><span className="mobile-label">Дата</span><VideoDate date={video.created_at} /></td>
      <td><span className="mobile-label">Лайки (%)</span><ReactionStats video={video} /></td>
      <td className="studio-actions"><VideoActions video={video} onAction={onAction} /></td>
    </tr>
  );
}

type ReadMode = "initial" | "refresh" | "more" | "poll";
type Read = { controller: AbortController; mode: ReadMode; done: Promise<void> };

export function Studio({ username, uploadOpen, onUpload, onCloseUpload, onSessionExpired }: {
  username: string;
  uploadOpen: boolean;
  onUpload: () => void;
  onCloseUpload: () => void;
  onSessionExpired: () => void;
}) {
  const [videos, setVideos] = useState<StudioVideo[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [readMode, setReadMode] = useState<ReadMode | null>("initial");
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const [selected, setSelected] = useState<{ id: string; action: StudioAction }>();
  const heading = useRef<HTMLHeadingElement>(null);
  const tracked = useRef(new Map<string, StudioVideo>());
  const removed = useRef(new Set<string>());
  const nextCursor = useRef<string | null>(null);
  const expanded = useRef(false);
  const read = useRef<Read | null>(null);
  const hasPending = videos.some(isPending);
  const selectedVideo = videos.find((video) => video.id === selected?.id);

  const showTracked = useCallback(() => {
    setVideos([...tracked.current.values()].sort((a, b) =>
      Date.parse(b.created_at) - Date.parse(a.created_at) || b.id.localeCompare(a.id)));
  }, []);

  const commit = useCallback((incoming: StudioVideo[], observed?: Map<string, StudioVideo>) => {
    for (const video of incoming) {
      if (removed.current.has(video.id)) continue;
      const current = tracked.current.get(video.id);
      if (!observed || !current || observed.get(video.id) === current) tracked.current.set(video.id, video);
    }
    showTracked();
  }, [showTracked]);

  const removeVideo = useCallback((id: string) => {
    removed.current.add(id);
    tracked.current.delete(id);
    showTracked();
  }, [showTracked]);

  const fetchVideos = useCallback((mode: ReadMode) => {
    if (read.current) return read.current.done;
    if (mode === "more" && !nextCursor.current) return Promise.resolve();
    const controller = new AbortController();
    const { signal } = controller;
    const observed = new Map(tracked.current);
    const previousPage = mode === "more" ? nextCursor.current : null;
    setReadMode(mode);
    if (mode !== "poll") setProblem("");

    async function run() {
      try {
        const page = await listStudio(previousPage, signal);
        if (signal.aborted) return;
        commit(page.items, observed);
        if (mode === "more" || !expanded.current) {
          nextCursor.current = page.next_cursor;
          setCursor(page.next_cursor);
          expanded.current = mode === "more";
        }
        if (mode === "poll" || mode === "refresh") {
          const firstPage = new Set(page.items.map((item) => item.id));
          for (const video of observed.values()) {
            if (signal.aborted) return;
            if (removed.current.has(video.id) || !isPending(video) || firstPage.has(video.id)) continue;
            try {
              const result = await getStudio(video.id, signal);
              if (!signal.aborted) commit([result], observed);
            } catch (error) {
              if (!hasStatus(error, 404)) throw error;
              if (!signal.aborted) removeVideo(video.id);
            }
          }
        }
        setProblem("");
      } catch (error) {
        if (signal.aborted) return;
        if (hasStatus(error, 401)) onSessionExpired();
        else setProblem(errorMessage(error));
      } finally {
        if (read.current?.controller === controller) {
          read.current = null;
          setReadMode(null);
        }
      }
    }
    const done = run();
    read.current = { controller, mode, done };
    return done;
  }, [commit, onSessionExpired, removeVideo]);

  useEffect(() => {
    void fetchVideos("initial");
    return () => {
      read.current?.controller.abort();
      read.current = null;
    };
  }, [fetchVideos]);

  useEffect(() => {
    if (!hasPending) return;
    let stopped = false;
    let timer: number | undefined;
    function schedule() {
      window.clearTimeout(timer);
      if (!stopped && !document.hidden) timer = window.setTimeout(poll, 3_000);
    }
    async function poll() {
      if (stopped || document.hidden || !Array.from(tracked.current.values()).some(isPending)) return;
      await fetchVideos("poll");
      schedule();
    }
    async function visibilityChanged() {
      window.clearTimeout(timer);
      if (document.hidden) {
        if (read.current?.mode === "poll") read.current.controller.abort();
        return;
      }
      await read.current?.done;
      if (!stopped && !document.hidden) {
        await poll();
      }
    }
    schedule();
    document.addEventListener("visibilitychange", visibilityChanged);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", visibilityChanged);
    };
  }, [hasPending, fetchVideos]);

  const updateVideo = useCallback((video: StudioVideo) => commit([video]), [commit]);
  const manualRead = readMode !== null && readMode !== "poll";

  return (
    <>
      <div className="page-heading studio-heading">
        <h1 ref={heading} tabIndex={-1}>Мои видео</h1>
        <button className="button button-subtle" type="button" disabled={manualRead}
          onClick={() => void fetchVideos("refresh")}><Icon name="refresh" /> Обновить</button>
      </div>
      {problem && <p className="feedback error" role="alert">{problem}</p>}
      {notice && <p className="feedback" role="status">{notice}</p>}
      {readMode === "initial" && !videos.length && <p className="feedback" role="status">Загружаем список…</p>}
      {readMode !== "initial" && !problem && !videos.length && <EmptyState title="У вас пока нет видео">
        <button className="button button-primary" type="button" onClick={onUpload}>
          <Icon name="upload" /> Загрузить видео
        </button>
      </EmptyState>}
      {videos.length > 0 && <table className="studio-table" aria-label="Мои видео">
        <thead><tr>
          <th scope="col">Видео</th><th scope="col">Видимость</th><th scope="col">Статус обработки</th>
          <th scope="col">Дата</th><th scope="col">Лайки (%)</th>
          <th scope="col"><span className="visually-hidden">Действия</span></th>
        </tr></thead>
        <tbody>{videos.map((video) => <StudioRow key={video.id} video={video} onAction={(action) => {
          setNotice("");
          setSelected({ id: video.id, action });
        }} />)}</tbody>
      </table>}
      {cursor && <button className="button button-subtle load-more" type="button"
        disabled={manualRead} onClick={() => void fetchVideos("more")}>
        {readMode === "more" ? "Загружаем…" : "Показать ещё"}
      </button>}
      {uploadOpen && <UploadDialog videos={videos} onClose={onCloseUpload} onVideo={updateVideo}
        onSessionExpired={onSessionExpired} />}
      {selected && selectedVideo && (selected.action.kind === "grants"
        ? <GrantsDialog video={selectedVideo} onClose={() => setSelected(undefined)} onSessionExpired={onSessionExpired} />
        : selected.action.kind === "save"
          ? <SaveDialog username={username} id={selectedVideo.id}
            onClose={() => setSelected(undefined)} onSessionExpired={onSessionExpired} onConfirmed={() => {
              setNotice("Выбор плейлистов сохранён.");
              setSelected(undefined);
            }} />
        : <VideoActionDialog action={selected.action} video={selectedVideo} onClose={() => setSelected(undefined)}
          onSessionExpired={onSessionExpired}
          onPatched={(video, message) => {
            updateVideo(video);
            setNotice(message);
            setSelected(undefined);
          }}
          onDeleted={(id) => {
            removeVideo(id);
            setNotice("Видео удалено.");
            setSelected(undefined);
            requestAnimationFrame(() => heading.current?.focus());
          }} />)}
    </>
  );
}
