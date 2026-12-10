import { createContext, useCallback, useContext, useEffect, useState } from "react";
import type { ComponentProps } from "react";

export type Navigate = (to: string, options?: { replace?: boolean; preserveScroll?: boolean }) => void;
export const Navigation = createContext<Navigate>(() => {});

type NavigationScroll = { path: string; top: number; left: number };
let navigationScroll: NavigationScroll | undefined;

export function pendingScroll(path: string) {
  return navigationScroll?.path === path ? navigationScroll : undefined;
}

export function restoreScroll(scroll: NavigationScroll) {
  if (navigationScroll !== scroll) return;
  navigationScroll = undefined;
  if (scroll.left !== window.scrollX || scroll.top !== window.scrollY) window.scrollTo(scroll.left, scroll.top);
}

function currentLocation() {
  return typeof window === "undefined" ? "/" : window.location.pathname + window.location.search;
}

export function useNavigation() {
  const [location, setLocation] = useState(currentLocation);
  useEffect(() => {
    const update = () => {
      navigationScroll = undefined;
      setLocation(currentLocation());
    };
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);

  const navigate: Navigate = useCallback((to, options) => {
    if (to === currentLocation()) return;
    navigationScroll = options?.preserveScroll ? { path: to, top: window.scrollY, left: window.scrollX } : undefined;
    if (options?.replace) window.history.replaceState(null, "", to);
    else window.history.pushState(null, "", to);
    setLocation(currentLocation());
    if (!options?.preserveScroll) window.scrollTo(0, 0);
  }, []);
  return { location, navigate };
}

export function Link({ href, onClick, ...props }: ComponentProps<"a"> & { href: string }) {
  const navigate = useContext(Navigation);
  return <a {...props} href={href} onClick={(event) => {
    onClick?.(event);
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
      event.shiftKey || event.altKey || props.target || props.download) return;
    event.preventDefault();
    navigate(href);
  }} />;
}

const uuid = "[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}";
const watchPath = new RegExp(`^/watch/(${uuid})/?$`, "i");
const playlistPath = new RegExp(`^/playlists/(${uuid})/?$`, "i");
const uuidPattern = new RegExp(`^${uuid}$`, "i");
const usernamePattern = /^[a-z0-9_]{3,32}$/;

export type PlaylistRoute = { id: string; username?: string };

export function watchId(pathname: string) {
  return watchPath.exec(pathname)?.[1].toLowerCase();
}

export function playlistRoute(url: URL, watch = false): PlaylistRoute | undefined {
  const id = watch ? url.searchParams.get("playlist") : playlistPath.exec(url.pathname)?.[1];
  if (!id || !uuidPattern.test(id)) return;
  const username = url.searchParams.get("channel") ?? "";
  return { id: id.toLowerCase(), username: usernamePattern.test(username) ? username : undefined };
}

export function playlistUrl({ id, username }: PlaylistRoute) {
  const pathname = `/playlists/${encodeURIComponent(id)}`;
  return username ? `${pathname}?${new URLSearchParams({ channel: username })}` : pathname;
}

export function watchUrl(id: string, playlist?: PlaylistRoute) {
  const pathname = `/watch/${encodeURIComponent(id)}`;
  if (!playlist) return pathname;
  const query = new URLSearchParams({ playlist: playlist.id });
  if (playlist.username) query.set("channel", playlist.username);
  return `${pathname}?${query}`;
}

export function channelUsername(pathname: string) {
  return /^\/channel\/([a-z0-9_]{3,32})\/?$/.exec(pathname)?.[1];
}

export function channelUrl(username: string, playlists = false, edit = false) {
  const path = `/channel/${encodeURIComponent(username)}`;
  const parameters = new URLSearchParams();
  if (playlists) parameters.set("tab", "playlists");
  if (edit) parameters.set("edit", "1");
  return parameters.size ? `${path}?${parameters}` : path;
}

export function searchUrl(query: string) {
  return `/search?${new URLSearchParams({ q: query })}`;
}

export function safeReturnPath(candidate: string | null) {
  if (!candidate || !candidate.startsWith("/") || candidate.startsWith("//") || candidate.includes("\\")) {
    return "/";
  }
  const url = new URL(candidate, "https://clonetube.invalid");
  if (url.pathname === "/studio") return url.searchParams.get("upload") === "1" ? "/studio?upload=1" : "/studio";
  if (url.pathname === "/search") return searchUrl(url.searchParams.get("q") ?? "");
  const videoId = watchId(url.pathname);
  if (videoId) return watchUrl(videoId, playlistRoute(url, true));
  const username = channelUsername(url.pathname);
  if (username) return channelUrl(username, url.searchParams.get("tab") === "playlists", url.searchParams.get("edit") === "1");
  const playlist = playlistRoute(url);
  if (playlist) return playlistUrl(playlist);
  if (url.pathname === "/moderation" || url.pathname === "/moderation/") {
    const status = url.searchParams.get("status");
    return status === "RESOLVED" || status === "DISMISSED" ? `/moderation?status=${status}` : "/moderation";
  }
  if (url.pathname === "/settings/") return "/settings";
  if (url.pathname === "/admin/roles/") return "/admin/roles";
  if (["/subscriptions", "/shared-videos", "/playlists", "/admin/roles", "/settings"].includes(url.pathname)) return url.pathname;
  return "/";
}

export function authUrl(mode: "login" | "register", next: string) {
  return next === "/" ? `/${mode}` : `/${mode}?${new URLSearchParams({ next })}`;
}
