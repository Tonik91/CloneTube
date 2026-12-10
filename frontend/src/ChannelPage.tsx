import { useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  IMAGE_LIMITS, errorMessage, getChannel, hasStatus, updateChannel, uploadChannelImage,
} from "./api";
import type { Channel, ChannelImage, ChannelPatch, User } from "./api";
import { Avatar, countLabel } from "./MediaDetails";
import { Link, Navigation, channelUrl } from "./navigation";
import { PlaylistGrid } from "./PlaylistLibrary";
import { SubscribeButton } from "./SocialActions";
import { Catalog, EmptyState } from "./VideoPages";

const imageKinds = ["avatar", "banner"] as const;
const imageLabels = { avatar: "Аватар", banner: "Баннер" } as const;

function dataUrl(blob: Blob) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

function useRefreshedImage(url: string | null | undefined, revision: number) {
  const [fresh, setFresh] = useState<{ url: string; revision: number; bytes: string }>();
  useEffect(() => {
    if (!url || !revision) return;
    const request = new AbortController();
    const source = url;
    async function reload() {
      try {
        const response = await fetch(source, { signal: request.signal, cache: "reload", credentials: "same-origin" });
        if (!response.ok) return;
        const bytes = await dataUrl(await response.blob());
        if (!request.signal.aborted) setFresh({ url: source, revision, bytes });
      } catch {
        // The canonical URL remains available for the normal image request.
      }
    }
    void reload();
    return () => request.abort();
  }, [url, revision]);
  return fresh && fresh.url === url && fresh.revision === revision ? fresh.bytes : url;
}

function ImageField({ kind, file, existing, onChange }: {
  kind: ChannelImage;
  file?: File;
  existing?: string | null;
  onChange: (file: File | undefined) => void;
}) {
  const [preview, setPreview] = useState<{ file: File; url: string }>();
  const [problem, setProblem] = useState("");
  const [badPreview, setBadPreview] = useState<File>();
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (!file) {
      if (input.current) input.current.value = "";
      return;
    }
    let active = true;
    void dataUrl(file).then((url) => {
      if (active) setPreview({ file, url });
    }).catch(() => {
      if (active) setBadPreview(file);
    });
    return () => { active = false; };
  }, [file]);

  const label = imageLabels[kind];
  const max = IMAGE_LIMITS[kind];
  const url = preview && preview.file === file && badPreview !== file ? preview.url : existing;
  return <div className="channel-image-field">
    {url && <img className={`channel-image-preview ${kind}`} src={url}
      alt={`Предпросмотр · ${label.toLowerCase()}`} onError={() => {
        if (file && url === preview?.url) setBadPreview(file);
      }} />}
    <label className="field">
      <span>{label}</span>
      <input ref={input} type="file" aria-label={label} accept="image/jpeg,image/png" onChange={(event) => {
        setProblem("");
        const selected = event.currentTarget.files?.[0];
        if (!selected) return;
        if (!["image/jpeg", "image/png"].includes(selected.type) || selected.size > max || !selected.size) {
          event.currentTarget.value = "";
          setProblem(`Выберите JPEG или PNG размером до ${max / 1_000_000} МБ.`);
          onChange(undefined);
          return;
        }
        onChange(selected);
      }} />
      <small>JPEG или PNG, до {max / 1_000_000} МБ и 4096 × 4096 пикселей</small>
    </label>
    {(problem || (file && badPreview === file)) && <p className="inline-error" role="alert">
      {problem || "Не удалось открыть предпросмотр изображения."}
    </p>}
    {file && <button className="button button-plain" type="button" onClick={() => onChange(undefined)}>
      Отменить выбор: {file.name}
    </button>}
  </div>;
}

function ChannelEditor({ channel, avatar, banner, onDone, onCancel, onChange, onSessionExpired }: {
  channel: Channel;
  avatar?: string | null;
  banner?: string | null;
  onDone: () => void;
  onCancel: () => void;
  onChange: (result: Channel, kind?: ChannelImage) => void;
  onSessionExpired: () => void;
}) {
  const [name, setName] = useState(channel.display_name);
  const [description, setDescription] = useState(channel.description);
  const [files, setFiles] = useState<Partial<Record<ChannelImage, File>>>({});
  const [problem, setProblem] = useState("");
  const [pending, setPending] = useState("");
  const firstField = useRef<HTMLInputElement>(null);
  const request = useRef<AbortController>(null);

  useLayoutEffect(() => () => request.current?.abort(), []);
  useEffect(() => { firstField.current?.focus(); }, []);

  const patch: ChannelPatch = {};
  if (name.trim() !== channel.display_name) patch.display_name = name.trim();
  if (description !== channel.description) patch.description = description;
  const hasPatch = Object.keys(patch).length > 0;
  const changed = hasPatch || imageKinds.some((kind) => files[kind]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (request.current || !changed) return;
    if (!name.trim() || [...name.trim()].length > 80 || [...description].length > 2000) {
      setProblem("Введите имя до 80 символов и описание до 2000 символов.");
      return;
    }
    const controller = new AbortController();
    const { signal } = controller;
    request.current = controller;
    setProblem("");
    let stage = "Профиль";
    let saved = false;
    try {
      if (hasPatch) {
        setPending("Сохраняем данные канала…");
        const updated = await updateChannel(patch, signal);
        if (signal.aborted) return;
        onChange(updated);
        saved = true;
      }
      for (const kind of imageKinds) {
        const file = files[kind];
        if (!file) continue;
        stage = imageLabels[kind];
        setPending(`Загружаем изображение: ${stage.toLowerCase()}…`);
        const updated = await uploadChannelImage(kind, file, signal);
        if (signal.aborted) return;
        onChange(updated, kind);
        saved = true;
        setFiles((current) => ({ ...current, [kind]: undefined }));
      }
      onDone();
    } catch (error) {
      if (signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      else {
        const message = stage !== "Профиль" && hasStatus(error, 413) ? "Изображение превышает допустимый размер."
          : stage !== "Профиль" && hasStatus(error, 422) ? "Изображение повреждено или превышает допустимые размеры."
            : errorMessage(error);
        setProblem(`${stage}. ${message}${saved ? " Остальные изменения уже сохранены." : ""}`);
      }
    } finally {
      request.current = null;
      if (!signal.aborted) setPending("");
    }
  }

  return <section className="channel-editor" aria-labelledby="channel-edit-heading">
    <h2 id="channel-edit-heading">Оформление канала</h2>
    <form onSubmit={save}>
      <fieldset disabled={Boolean(pending)}>
        <label className="field">
          <span>Отображаемое имя</span>
          <input ref={firstField} value={name} required onChange={(event) => setName(event.currentTarget.value)} />
        </label>
        <label className="field">
          <span>Описание</span>
          <textarea value={description} rows={4} onChange={(event) => setDescription(event.currentTarget.value)} />
        </label>
        <div className="channel-image-fields">
          {imageKinds.map((kind) => <ImageField key={kind} kind={kind} file={files[kind]}
            existing={kind === "avatar" ? avatar : banner}
            onChange={(file) => setFiles((current) => ({ ...current, [kind]: file }))} />)}
        </div>
        <div className="form-actions">
          <button className="button button-plain" type="button" onClick={onCancel}>Отмена</button>
          <button className="button button-primary" type="submit" disabled={!changed}>Сохранить</button>
        </div>
      </fieldset>
      {pending && <p className="feedback" role="status">{pending}</p>}
      {problem && <p className="feedback error" role="alert">{problem}</p>}
    </form>
  </section>;
}

export function ChannelPage({ username, user, playlists, openEditor, onAvatarChanged, onSessionExpired }: {
  username: string;
  user: User | null;
  playlists?: boolean;
  openEditor?: boolean;
  onAvatarChanged: (username: string, url: string | null) => void;
  onSessionExpired: () => void;
}) {
  const [channel, setChannel] = useState<Channel>();
  const navigate = useContext(Navigation);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState<{ missing: boolean; message: string }>();
  const [attempt, setAttempt] = useState(0);
  const [revisions, setRevisions] = useState({ avatar: 0, banner: 0 });
  const avatar = useRefreshedImage(channel?.avatar_url, revisions.avatar);
  const banner = useRefreshedImage(channel?.banner_url, revisions.banner);
  const editButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const request = new AbortController();
    getChannel(username, request.signal).then((result) => {
      if (!request.signal.aborted) setChannel(result);
    }).catch((reason: unknown) => {
      if (!request.signal.aborted) setError({
        missing: hasStatus(reason, 404),
        message: hasStatus(reason, 404) ? "Канал недоступен." : errorMessage(reason),
      });
    });
    return () => request.abort();
  }, [username, attempt]);

  if (error) return <EmptyState title={error.missing ? "Канал не найден" : "Не удалось открыть канал"}>
    <p role="alert">{error.message}</p>
    {error.missing ? <Link className="button button-subtle" href="/">На главную</Link>
      : <button className="button button-subtle" type="button" onClick={() => {
        setError(undefined);
        setAttempt((value) => value + 1);
      }}>Повторить</button>}
  </EmptyState>;
  if (!channel) return <p className="feedback" role="status">Открываем канал…</p>;

  const own = user?.channel_id === channel.id;
  const destination = channelUrl(channel.username, playlists);
  function finish(message: string) {
    navigate(destination, { replace: true, preserveScroll: true });
    setNotice(message);
    requestAnimationFrame(() => editButton.current?.focus());
  }
  return <div className="channel-page">
    {banner && <img className="channel-banner" src={banner} alt="" />}
    <header className="channel-heading">
      <Avatar key={revisions.avatar} source={avatar} name={channel.display_name} />
      <div className="channel-identity">
        <h1>{channel.display_name}</h1>
        <p className="channel-metadata"><span>@{channel.username}</span><span>
          {countLabel(channel.subscriber_count, ["подписчик", "подписчика", "подписчиков"])}
        </span></p>
        {channel.description && <p className="channel-description">{channel.description}</p>}
        {own
          ? <button ref={editButton} className="button button-subtle" type="button" onClick={() => {
            setNotice("");
            navigate(channelUrl(channel.username, playlists, true), { replace: true, preserveScroll: true });
          }} hidden={openEditor}>Редактировать канал</button>
          : <SubscribeButton channel={channel} user={user} returnTo={destination} onSessionExpired={onSessionExpired}
            onChange={(subscription) => setChannel((current) => current && { ...current, ...subscription })} />}
      </div>
    </header>
    {own && openEditor && <ChannelEditor channel={channel} avatar={avatar} banner={banner} onSessionExpired={onSessionExpired}
      onChange={(updated, kind) => {
        setChannel(updated);
        if (kind === "avatar") onAvatarChanged(updated.username, updated.avatar_url);
        if (kind) setRevisions((current) => ({ ...current, [kind]: current[kind] + 1 }));
      }}
      onDone={() => finish("Изменения сохранены.")}
      onCancel={() => finish("")} />}
    {notice && <p className="feedback success" role="status">{notice}</p>}
    <nav className="studio-tabs channel-tabs" aria-label="Разделы канала">
      <Link href={channelUrl(channel.username)} aria-current={!playlists ? "page" : undefined}>Видео</Link>
      <Link href={channelUrl(channel.username, true)} aria-current={playlists ? "page" : undefined}>Плейлисты</Link>
    </nav>
    {playlists
      ? <section className="channel-videos" aria-label="Публичные плейлисты">
        <PlaylistGrid username={channel.username} publicOnly />
      </section>
      : <section className="channel-videos" aria-labelledby="channel-videos-heading">
        <h2 id="channel-videos-heading">Видео</h2>
        <Catalog channel={channel} />
      </section>}
  </div>;
}
