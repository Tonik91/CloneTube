import { useCallback, useEffect, useId, useRef, useState } from "react";
import { errorMessage, hasStatus, listSubscriptions, listSubscriptionVideos } from "./api";
import type { SubscriptionChannel, User, VideoCard } from "./api";
import { Icon } from "./Icon";
import { Avatar } from "./MediaDetails";
import { Link, authUrl, channelUrl } from "./navigation";
import { VideoCarousel } from "./VideoCarousel";
import { EmptyState } from "./VideoPages";

type Page<T> = { items: T[]; next_cursor: string | null };
type SubscriptionPage<T> = Page<T> & { loading: boolean; problem: string };
type LoadPage<T> = (cursor: string | null, signal: AbortSignal) => Promise<Page<T>>;

const videoId = (video: VideoCard) => video.id;
const channelId = ({ channel }: SubscriptionChannel) => channel.id;

function emptyPage<T>(): SubscriptionPage<T> {
  return { items: [], next_cursor: null, loading: true, problem: "" };
}

function useSubscriptionPages<T>(load: LoadPage<T>, identify: (item: T) => string, onSessionExpired: () => void,
  scope = "", enabled = true) {
  const [state, setState] = useState<{ scope: string; page: SubscriptionPage<T> }>();
  const page = state?.scope === scope ? state.page : emptyPage<T>();
  const request = useRef<AbortController | null>(null);
  const initialized = useRef(false);

  const loadPage = useCallback(async (cursor: string | null) => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    const update = (change: (page: SubscriptionPage<T>) => SubscriptionPage<T>) => setState((current) => ({
      scope, page: change(current?.scope === scope ? current.page : emptyPage<T>()),
    }));
    update((current) => ({ ...current, loading: true, problem: "" }));
    try {
      const result = await load(cursor, controller.signal);
      if (controller.signal.aborted) return;
      update((current) => {
        if (!cursor) return { ...result, loading: false, problem: "" };
        const known = new Set(current.items.map(identify));
        return { items: [...current.items, ...result.items.filter((item) => !known.has(identify(item)))],
          next_cursor: result.next_cursor, loading: false, problem: "" };
      });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (hasStatus(error, 401)) onSessionExpired();
      update((current) => ({ ...current, loading: false, problem: errorMessage(error) }));
    } finally {
      if (request.current === controller) request.current = null;
    }
  }, [load, identify, onSessionExpired, scope]);

  useEffect(() => {
    return () => {
      request.current?.abort();
      request.current = null;
      initialized.current = false;
    };
  }, [loadPage]);

  useEffect(() => {
    if (!enabled || initialized.current) return;
    initialized.current = true;
    void loadPage(null);
  }, [enabled, loadPage]);

  return { ...page, loadMore: () => void loadPage(page.next_cursor) };
}

function PageControls({ loading, problem, next_cursor, loadMore, label }: {
  loading: boolean;
  problem: string;
  next_cursor: string | null;
  loadMore: () => void;
  label: string;
}) {
  return <>
    {loading && <p className="feedback muted" role="status">Загружаем подписки…</p>}
    {problem && <p className="feedback error" role="alert">{problem}</p>}
    {(problem || next_cursor) && <button className="button button-subtle" type="button" onClick={loadMore}
      disabled={loading}>{problem ? "Повторить" : label}</button>}
  </>;
}

export function SubscriptionFeed({ onSessionExpired, revision = 0 }: { onSessionExpired: () => void; revision?: number }) {
  const page = useSubscriptionPages(listSubscriptionVideos, videoId, onSessionExpired, String(revision));
  if (!page.items.length && !page.problem) return null;
  return <div className="subscription-feed">
    {page.items.length > 0 && <VideoCarousel heading="Новое в подписках" videos={page.items}
      action={<Link className="button button-plain" href="/subscriptions">Подписки</Link>} />}
    <PageControls {...page} label="Показать ещё видео из подписок" />
  </div>;
}

export function useSubscribedChannels(userId: string | undefined, revision: number, enabled: boolean,
  onSessionExpired: () => void) {
  return useSubscriptionPages(listSubscriptions, channelId, onSessionExpired, `${userId ?? ""}:${revision}`, Boolean(userId && enabled));
}

type ChannelPages = ReturnType<typeof useSubscribedChannels>;
const sidebarLimit = 7;

export function SubscriptionSidebar({ page, pathname, expanded, onNavigate }: {
  page?: ChannelPages;
  pathname: string;
  expanded: boolean;
  onNavigate: () => void;
}) {
  return <div>
    <Link className="nav-item" href="/subscriptions" title="Подписки" onClick={onNavigate}
      aria-current={pathname === "/subscriptions" ? "page" : undefined}>
      <Icon name="subscriptions" /><span className={expanded ? undefined : "visually-hidden"}>Подписки</span>
    </Link>
    {expanded && page && <SidebarChannels page={page} pathname={pathname} onNavigate={onNavigate} />}
  </div>;
}

function SidebarChannels({ page, pathname, onNavigate }: {
  page: ChannelPages;
  pathname: string;
  onNavigate: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const listId = useId();
  const hasExtras = page.items.length > sidebarLimit || Boolean(page.next_cursor);
  if (!page.items.length) return null;
  return <div className="sidebar-subscriptions">
    <ul id={listId}>
      {(expanded ? page.items : page.items.slice(0, sidebarLimit)).map(({ channel }) => {
        const href = channelUrl(channel.username);
        return <li key={channel.id}>
          <Link className="nav-item" href={href} title={channel.display_name} onClick={onNavigate}
            aria-current={pathname === href ? "page" : undefined}>
            <Avatar source={channel.avatar_url} name={channel.display_name} />
            <span className="sidebar-channel-name">{channel.display_name}</span>
          </Link>
        </li>;
      })}
    </ul>
    {expanded && <PageControls {...page} label="Загрузить ещё каналы" />}
    {hasExtras && <button className="nav-item button button-plain" type="button" aria-expanded={expanded}
      aria-controls={listId} onClick={() => {
        setExpanded(!expanded);
        if (!expanded && page.items.length <= sidebarLimit && page.next_cursor && !page.loading) page.loadMore();
      }}><Icon name="chevronRight" />{expanded ? "Свернуть" : "Показать ещё"}</button>}
  </div>;
}

function SubscribedChannels({ page }: { page: ChannelPages }) {
  if (!page.items.length && !page.loading && !page.problem) return <EmptyState title="У вас пока нет подписок">
    <p>Подпишитесь на канал, чтобы видеть его новые видео здесь.</p>
    <Link className="button button-subtle" href="/">Найти видео и каналы</Link>
  </EmptyState>;

  return <div className="subscription-channels">
    {page.items.length > 0 && <ul className="subscription-channel-list" aria-label="Подписанные каналы">
      {page.items.map(({ channel }) => <li key={channel.id}>
        <Link className="subscription-channel-link" href={channelUrl(channel.username)}>
          <Avatar source={channel.avatar_url} name={channel.display_name} />
          <span>{channel.display_name}</span>
        </Link>
      </li>)}
    </ul>}
    {page.items.map(({ channel, videos }) => videos.items.length > 0 && <VideoCarousel key={channel.id}
      heading={<Link className="subscription-channel-link" href={channelUrl(channel.username)}>
        <Avatar source={channel.avatar_url} name={channel.display_name} />
        <span>{channel.display_name}</span>
      </Link>}
      channel={channel} videos={videos.items} />)}
    <PageControls {...page} label="Показать ещё каналы" />
  </div>;
}

export function Subscriptions({ user, page }: { user: User | null; page: ChannelPages }) {
  return <>
    <div className="page-heading"><h1>Подписки</h1></div>
    {user ? <SubscribedChannels page={page} />
      : <EmptyState title="Подписывайтесь на любимые каналы">
        <p>Войдите, чтобы подписываться на каналы.</p>
        <Link className="button button-primary" href={authUrl("login", "/subscriptions")}>Войти</Link>
      </EmptyState>}
  </>;
}
