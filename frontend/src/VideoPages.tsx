import { useQualifiedView } from "./player/useQualifiedView";
import { lazy, Suspense, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  errorMessage, getChannel, getWatch, hasStatus, listShared, listVideos,
} from "./api";
import type { Channel, User, VideoCard, WatchVideo } from "./api";
import { Comments } from "./Comments";
import { Icon } from "./Icon";
import { Avatar, Thumbnail, VideoDate, VideoViews, countLabel } from "./MediaDetails";
import { Link, Navigation, channelUrl, pendingScroll, playlistRoute, restoreScroll, watchId, watchUrl } from "./navigation";
import type { PlaylistRoute } from "./navigation";
import { PlaylistPlayback, usePlaylistPlayback } from "./PlaylistPlayback";
import { SaveVideo } from "./PlaylistSave";
import { ReportVideo } from "./ReportDialog";
import { ReactionButtons, SubscribeButton } from "./SocialActions";
import { usePreferences } from "./preferences";
const HlsPlayer = lazy(async () => ({ default: (await import("./player/HlsPlayer")).HlsPlayer }));

export { Thumbnail, VideoDate, durationLabel } from "./MediaDetails";

function SearchDescription({ id }: { id: string }) {
  const element = useRef<HTMLParagraphElement>(null);
  const [description, setDescription] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      observer.disconnect();
      getWatch(id, controller.signal).then((video) => {
        if (!controller.signal.aborted && video.visibility === "PUBLIC") setDescription(video.description);
      }).catch(() => {});
    }, { rootMargin: "240px" });
    if (element.current) observer.observe(element.current);
    return () => {
      observer.disconnect();
      controller.abort();
    };
  }, [id]);
  return <p className="result-description" ref={element}>{description}</p>;
}

export function CatalogCard({ video, channel, search }: {
  video: VideoCard; channel?: Channel; search?: boolean;
}) {
  const author = channelUrl(video.channel_username);
  return <li className="catalog-item">
    <Link className="catalog-link" href={watchUrl(video.id)} tabIndex={-1} aria-hidden="true">
      <Thumbnail source={video.thumbnail_url} duration={video.duration_ms} />
    </Link>
    <div className="catalog-meta">
      <Link className="catalog-avatar" href={author} aria-label={`Канал ${video.channel_name}`}>
        <Avatar source={channel?.avatar_url} name={video.channel_name} />
      </Link>
      <div className="catalog-text">
        <h2 title={video.title}><Link href={watchUrl(video.id)}>{video.title}</Link></h2>
        <Link className="catalog-channel" href={author}>{video.channel_name}</Link>
        <span className="video-metadata">
          <VideoViews count={video.views_count} />
          <span aria-hidden="true">·</span>
          <VideoDate date={video.created_at} />
        </span>
        {search && <SearchDescription id={video.id} />}
      </div>
    </div>
  </li>;
}

function CatalogSkeleton({ search }: { search: boolean }) {
  return <div className={search ? "search-results" : "catalog-grid"} aria-hidden="true">
    {Array.from({ length: search ? 3 : 8 }, (_, index) => (
      <div key={index} className="skeleton-card">
        <div className="thumbnail" /><span /><span />
      </div>
    ))}
  </div>;
}

export function EmptyState({ title, children }: { title: string; children?: React.ReactNode }) {
  return <section className="empty-panel">
    <span className="empty-icon"><Icon name="videos" /></span>
    <h2>{title}</h2>
    {children}
  </section>;
}

export function Catalog({ query = "", mode = "feed", exclude, channel, onSessionExpired, onFirstPage }: {
  query?: string; mode?: "feed" | "search" | "related" | "shared"; exclude?: string; channel?: Channel;
  onSessionExpired?: () => void;
  onFirstPage?: (items: readonly VideoCard[]) => void;
}) {
  const [items, setItems] = useState<VideoCard[]>([]);
  const [channels, setChannels] = useState<Record<string, Channel>>({});
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState("");
  const [attempt, setAttempt] = useState(0);
  const request = useRef<AbortController | null>(null);
  const channelRequests = useRef(new Map<string, AbortController>());
  const search = mode === "search";
  const related = mode === "related";
  const shared = mode === "shared";
  const channelId = channel?.id;
  const validQuery = !search || (query.length > 0 && [...query].length <= 120);
  const loadPage = useCallback((cursor: string | null, signal: AbortSignal) => shared
    ? listShared(cursor, signal)
    : listVideos(query, cursor, signal, related ? 13 : 20, channelId),
  [shared, query, related, channelId]);

  const showError = useCallback((error: unknown) => {
    if (shared && hasStatus(error, 401)) onSessionExpired?.();
    else setProblem(errorMessage(error));
  }, [shared, onSessionExpired]);

  useEffect(() => {
    if (!validQuery) return;
    const controller = new AbortController();
    request.current = controller;
    loadPage(null, controller.signal).then((page) => {
      if (controller.signal.aborted) return;
      const results = page.items.filter((item) => item.id !== exclude);
      setItems(results);
      onFirstPage?.(results);
      setCursor(page.next_cursor);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) showError(error);
    }).finally(() => {
      if (request.current === controller) {
        request.current = null;
        setLoading(false);
      }
    });
    return () => {
      request.current?.abort();
      request.current = null;
    };
  }, [loadPage, showError, exclude, validQuery, attempt, onFirstPage]);

  useEffect(() => () => {
    for (const controller of channelRequests.current.values()) controller.abort();
    channelRequests.current.clear();
  }, []);

  useEffect(() => {
    if (related || channelId) return;
    for (const name of new Set(items.map((item) => item.channel_username))) {
      if (channelRequests.current.has(name)) continue;
      const controller = new AbortController();
      channelRequests.current.set(name, controller);
      getChannel(name, controller.signal).then((channel) => {
        if (!controller.signal.aborted) setChannels((current) => ({ ...current, [name]: channel }));
      }).catch(() => {});
    }
  }, [items, related, channelId]);

  async function loadMore() {
    if (!cursor || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setProblem("");
    try {
      const page = await loadPage(cursor, controller.signal);
      if (controller.signal.aborted) return;
      setItems((current) => {
        const known = new Set(current.map((video) => video.id));
        return [...current, ...page.items.filter((video) => !known.has(video.id))];
      });
      setCursor(page.next_cursor);
    } catch (error) {
      if (!controller.signal.aborted) showError(error);
    } finally {
      if (request.current === controller) {
        request.current = null;
        setLoading(false);
      }
    }
  }

  function retry() {
    setLoading(true);
    setProblem("");
    setAttempt((value) => value + 1);
  }

  if (!validQuery) return <EmptyState title={query ? "Слишком длинный запрос" : "Введите название видео"}>
    {query && <p>В поисковом запросе может быть до 120 символов.</p>}
  </EmptyState>;
  if (loading && !items.length) {
    if (related) return <p className="muted" role="status">Загружаем видео…</p>;
    return <><p className="visually-hidden" role="status">Загружаем видео…</p><CatalogSkeleton search={search} /></>;
  }

  return <>
    {items.length > 0 && <ul className={related ? "related-list" : search ? "search-results" : "catalog-grid"}>
      {items.map((video) => <CatalogCard key={video.id} video={video}
        channel={channel ?? channels[video.channel_username]} search={search} />)}
    </ul>}
    {!items.length && !problem && (
      related ? <p className="muted">Других доступных видео пока нет.</p>
        : <EmptyState title={search ? "Ничего не найдено"
          : shared ? "С вами пока не поделились видео" : "Публичных видео пока нет"}>
          {search && <p>Попробуйте другое название.</p>}
        </EmptyState>
    )}
    {problem && <p className="feedback error" role="alert">{problem}</p>}
    {!related && cursor && <button className="button button-subtle load-more" type="button" onClick={loadMore}
      disabled={loading}>{loading ? "Загружаем…" : "Показать ещё"}</button>}
    {problem && !cursor && <button className="button button-subtle load-more" type="button" onClick={retry}>
      Повторить
    </button>}
  </>;
}

type WatchProps = {
  id: string;
  playlist?: PlaylistRoute;
  user: User | null;
  onSessionExpired: () => void;
};

export function Watch(props: WatchProps) {
  const { id, playlist, user } = props;
  const navigate = useContext(Navigation);
  const scope = `${playlist?.id ?? ""}:${user?.id ?? "guest"}`;
  const key = `${id}:${scope}`;
  const automatic = useRef<{ key: string; visited: Set<string> }>(null);
  const carried = automatic.current?.key === key ? automatic.current.visited : undefined;
  useLayoutEffect(() => { automatic.current = null; }, [key]);

  function advance(target: string, visited: Set<string>) {
    if (visited.has(target)) return;
    visited.add(target);
    automatic.current = { key: `${target}:${scope}`, visited };
    navigate(watchUrl(target, playlist), { preserveScroll: !!playlist });
  }

  return <WatchVideoPage key={key} {...props} carried={carried} onAdvance={advance} />;
}

function WatchVideoPage({ id, playlist, user, onSessionExpired, carried, onAdvance }: WatchProps & {
  carried?: Set<string>;
  onAdvance: (id: string, visited: Set<string>) => void;
}) {
  const { preferences } = usePreferences();
  const [visited] = useState(() => carried ?? new Set([id]));
  const [recommendations, setRecommendations] = useState<readonly VideoCard[]>([]);
  const [video, setVideo] = useState<WatchVideo>();
  const [channel, setChannel] = useState<Channel>();
  const [unavailable, setUnavailable] = useState(false);
  const [problem, setProblem] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [commentCount, setCommentCount] = useState(0);
  const refreshRequest = useRef<AbortController | null>(null);
  const username = video?.channel_username;
  const destination = watchUrl(id, playlist);
  const [queueScroll] = useState(() => pendingScroll(destination));
  const playback = usePlaylistPlayback(playlist, id);
  const { viewsCount, recordPlayback } = useQualifiedView(id, video?.duration_ms);
  const playlistPanel = playlist && <PlaylistPlayback route={playlist} playback={playback} currentViews={viewsCount} />;
  const candidate = playlist
    ? (playback.position >= 0 ? playback.queue?.items[playback.position + 1] : undefined)
    : recommendations.find((item) => !visited.has(item.id));
  const nextVideo = preferences.autoplay_next && candidate && !visited.has(candidate.id) ? {
    id: candidate.id,
    title: candidate.title,
    async navigate(signal: AbortSignal) {
      const expectedId = candidate.id;
      function advanceIfStillWatching(target: string) {
        const current = new URL(window.location.href);
        if (!signal.aborted && target === expectedId && watchId(current.pathname) === id &&
            playlistRoute(current, true)?.id === playlist?.id) {
          onAdvance(target, visited);
        }
      }
      if (playlist) {
        await playback.step(1, { signal, navigate: advanceIfStillWatching });
      } else {
        const target = await getWatch(expectedId, signal);
        if (target.visibility === "PUBLIC") advanceIfStillWatching(target.id);
      }
    },
  } : undefined;

  useLayoutEffect(() => {
    if (queueScroll && (video || unavailable || problem)) restoreScroll(queueScroll);
  }, [queueScroll, video, unavailable, problem]);

  useEffect(() => {
    const controller = new AbortController();
    getWatch(id, controller.signal).then((result) => {
      if (!controller.signal.aborted) {
        setVideo(result);
        setCommentCount(result.comment_count);
      }
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 404) || hasStatus(error, 422)) setUnavailable(true);
      else setProblem(errorMessage(error));
    });
    return () => {
      controller.abort();
      refreshRequest.current?.abort();
    };
  }, [id, attempt]);

  const refreshWatch = useCallback(() => {
    refreshRequest.current?.abort();
    const controller = new AbortController();
    refreshRequest.current = controller;
    getWatch(id, controller.signal).then((result) => {
      if (!controller.signal.aborted) setCommentCount(result.comment_count);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted && hasStatus(error, 404)) setUnavailable(true);
    });
  }, [id]);

  useEffect(() => {
    if (!username) return;
    const controller = new AbortController();
    getChannel(username, controller.signal).then((result) => {
      if (!controller.signal.aborted) setChannel(result);
    }).catch(() => {});
    return () => controller.abort();
  }, [username]);

  if (unavailable) return <>
    <EmptyState title="Видео недоступно"><Link className="button button-subtle" href="/">На главную</Link></EmptyState>
    {playlist && <PlaylistPlayback route={playlist} playback={playback} videoUnavailable />}
  </>;
  if (problem) return <EmptyState title="Не удалось открыть видео">
    <p role="alert">{problem}</p>
    <button className="button button-subtle" type="button" onClick={() => {
      setProblem("");
      setAttempt((value) => value + 1);
    }}>Повторить</button>
  </EmptyState>;
  if (!video) return <p className="feedback" role="status"
    style={queueScroll?.top ? { minBlockSize: `calc(100dvh + ${queueScroll.top}px)` } : undefined}>
    Открываем видео…
  </p>;
  const author = channel?.display_name ?? video.channel_name;
  return <div className={playlist ? "watch-layout watch-layout--playlist" : "watch-layout"}>
    <article className="watch-main">
      <div className="watch-player">
        <Suspense fallback={<div className="thumbnail watch-player-loading" role="status">Загружаем плеер…</div>}>
          <HlsPlayer masterUrl={video.master_url} variants={video.variants}
            posterUrl={video.thumbnail_url} title={video.title} onPlayback={recordPlayback}
            queueControls={playlist && playback.position >= 0 ? {
              canGoBack: playback.canGoBack, canGoForward: playback.canGoForward,
              onPrevious: () => void playback.step(-1),
              onNext: () => void playback.step(1),
            } : undefined}
            nextVideo={nextVideo} />
        </Suspense>
      </div>
      <div className="watch-details">
        <h1>{video.title}</h1>
        <div className="watch-actions">
          <div className="watch-channel">
            <Link className="watch-author" href={channelUrl(video.channel_username)}>
              <Avatar source={channel?.avatar_url} name={author} />
              <div><strong>{author}</strong><p>{channel
                ? countLabel(channel.subscriber_count, ["подписчик", "подписчика", "подписчиков"])
                : `@${video.channel_username}`}</p></div>
            </Link>
            {channel && <SubscribeButton channel={channel} user={user} returnTo={destination} onSessionExpired={onSessionExpired}
              onChange={(subscription) => setChannel((current) => current && { ...current, ...subscription })} />}
          </div>
          <ReactionButtons id={id} initial={video} user={user} returnTo={destination} onSessionExpired={onSessionExpired}
            onAccessChange={refreshWatch} />
          <SaveVideo id={id} returnTo={destination} user={user} onSessionExpired={onSessionExpired}
            onChange={playback.refresh} />
          <ReportVideo id={id} user={user} returnTo={destination} initialReported={video.my_open_report}
            onUnavailable={() => setUnavailable(true)} onSessionExpired={onSessionExpired} />
        </div>
        <section className="watch-description" aria-label="Сведения о видео">
          <span className="video-metadata">
            <VideoViews count={viewsCount ?? video.views_count} />
            <span aria-hidden="true">·</span>
            <VideoDate date={video.created_at} />
          </span>
          {video.description && <p>{video.description}</p>}
        </section>
        <Comments videoId={id} count={commentCount} user={user} onSessionExpired={onSessionExpired}
          onAccessChange={refreshWatch} onMutated={refreshWatch} />
      </div>
    </article>
    <div className="watch-sidebar">
      {playlistPanel}
      <aside className="watch-related" aria-labelledby="related-heading">
        <h2 id="related-heading">Другие видео</h2>
        <Catalog mode="related" exclude={id} onFirstPage={playlist ? undefined : setRecommendations} />
      </aside>
    </div>
  </div>;
}
