import { parseAccountPreferences } from "./preferenceModel";
import type { AccountPreferences } from "./preferenceModel";
import { guestViewBootstrap } from "./player/guestViewBootstrap";
const API = "/api/v1";

export const MAX_SOURCE_BYTES = 200_000_000;

export type Role = "USER" | "MODERATOR" | "ADMIN";
export type Visibility = "PUBLIC" | "PRIVATE";
export type VideoStatus = "UPLOADING" | "QUEUED" | "PROCESSING" | "READY" | "FAILED";
type Failure = "INVALID_MEDIA" | "LIMIT_EXCEEDED" | "PROCESSING_ERROR" | "UPLOAD_EXPIRED";

export type User = {
  id: string;
  username: string;
  role: Role;
  channel_id: string;
};

export type VideoInput = {
  title: string;
  description: string;
  visibility: Visibility;
};

export type VideoPatch = Partial<VideoInput>;
export type PlaylistInput = VideoInput;
export type Playlist = PlaylistInput & { id: string; channel_id: string; created_at: string };
export type PlaylistPage = { items: Playlist[]; next_cursor: string | null };

export type StudioVideo = VideoInput & {
  id: string;
  channel_id: string;
  moderation: "VISIBLE" | "HIDDEN";
  status: VideoStatus;
  failure_code: Failure | null;
  created_at: string;
  likes_count: number;
  dislikes_count: number;
};

export type Grant = { username: string; created_at: string };

export type VideoCard = Omit<VideoInput, "description"> & {
  id: string;
  channel_id: string;
  channel_username: string;
  channel_name: string;
  duration_ms: number;
  views_count: string;
  thumbnail_url: string;
  created_at: string;
};

export type WatchVideo = VideoCard & {
  description: string;
  master_url: string;
  variants: { label: string; width: number; height: number; playlist_url: string }[];
  like_count: number;
  my_reaction: Reaction | null;
  comment_count: number;
  my_open_report: boolean;
};

export type Reaction = "LIKE" | "DISLIKE";
export type Reactions = Pick<WatchVideo, "like_count" | "my_reaction">;

export type Channel = {
  id: string;
  username: string;
  display_name: string;
  description: string;
  avatar_url: string | null;
  banner_url: string | null;
  subscriber_count: number;
  subscribed: boolean;
};

export type Subscription = Pick<Channel, "subscribed" | "subscriber_count">;
export type ChannelPatch = Partial<Pick<Channel, "display_name" | "description">>;
export type ChannelImage = "avatar" | "banner";
export const IMAGE_LIMITS: Record<ChannelImage, number> = { avatar: 2_000_000, banner: 8_000_000 };

export type Comment = {
  id: string;
  video_id: string;
  root_id: string | null;
  parent_id: string | null;
  reply_to_id: string | null;
  author: string | null;
  reply_to_author: string | null;
  depth: number;
  content: string | null;
  created_at: string;
  updated_at: string;
  deleted: boolean;
  reply_count: number;
};

export type CommentPage = { items: Comment[]; next_cursor: string | null };
export type CommentChange = Pick<Comment, "id" | "deleted" | "reply_count">;

export type ReportReason = "SPAM" | "ABUSE" | "OTHER";
export type ReportStatus = "OPEN" | "RESOLVED" | "DISMISSED";
export type ReviewDecision = "DISMISS" | "RESOLVE" | "HIDE" | "RESTORE";
export type Report = {
  id: string;
  video_id: string;
  reason: ReportReason;
  description: string | null;
  status: ReportStatus;
  created_at: string;
};
type ReportPage = { items: Report[]; next_cursor: string | null };

export type VideoPage = { items: VideoCard[]; next_cursor: string | null };
export type SubscriptionChannel = { channel: Channel & { subscribed: true }; videos: VideoPage };
export type SubscriptionChannelPage = { items: SubscriptionChannel[]; next_cursor: string | null };
type StudioPage = { items: StudioVideo[]; next_cursor: string | null };
type GrantPage = { items: Grant[]; next_cursor: string | null };
type Credentials = { username: string; email: string; password: string; preferences?: AccountPreferences };
type Login = { identifier: string; password: string };

const httpMessages: Record<number, string> = {
  401: "Сессия завершена. Войдите снова.",
  403: "Запрос отклонён. Повторите действие.",
  404: "Видео недоступно.",
  409: "Действие уже выполнено или недоступно в текущем состоянии.",
  413: "Файл превышает лимит 200 МБ.",
  415: "Сервер не поддерживает этот тип данных.",
  422: "Проверьте введённые данные.",
  429: "Слишком много запросов. Повторите действие позже.",
  503: "Сервис временно недоступен. Повторите попытку позже.",
};

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly retryAfter: string | null = null,
  ) {
    const wait = retryAfter && /^\d+$/.test(retryAfter) ? Number(retryAfter) : 0;
    super(status === 429 && wait
      ? `Слишком много запросов. Повторите через ${wait} с.`
      : httpMessages[status] ?? "Не удалось выполнить запрос. Проверьте подключение.");
  }
}

export function errorMessage(error: unknown) {
  return error instanceof ApiError
    ? error.message
    : "Не удалось связаться с сервером. Проверьте подключение и попробуйте снова.";
}

export function hasStatus(error: unknown, status: number) {
  return error instanceof ApiError && error.status === status;
}

async function request(path: string, options?: RequestInit) {
  const response = await fetch(`${API}${path}`, { ...options, credentials: "same-origin" });
  if (!response.ok) throw new ApiError(response.status, response.headers.get("Retry-After"));
  return response;
}

async function json<T>(path: string, options?: RequestInit): Promise<T> {
  return (await request(path, options)).json() as Promise<T>;
}

export async function csrfToken(signal?: AbortSignal) {
  const result = await json<{ csrf_token: string }>("/auth/csrf", { signal });
  return result.csrf_token;
}

function mutationJson(body: object, token: string, method = "POST"): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
    body: JSON.stringify(body),
  };
}

export function getMe(signal?: AbortSignal) {
  return json<User>("/me", { signal });
}

export async function getAccountPreferences(accountId: string, signal: AbortSignal) {
  return parseAccountPreferences(await json<unknown>("/me/preferences", {
    headers: { "X-Preferences-Account": accountId }, signal,
  }));
}

export async function saveAccountPreferences(accountId: string, values: AccountPreferences, signal: AbortSignal) {
  const options = mutationJson(values, await csrfToken(signal), "PUT");
  signal.throwIfAborted();
  const headers = new Headers(options.headers);
  headers.set("X-Preferences-Account", accountId);
  await request("/me/preferences", { ...options, headers, signal });
}

export function listVideos(query: string, cursor: string | null, signal: AbortSignal, limit = 20, channelId?: string) {
  const parameters = new URLSearchParams({ limit: String(limit) });
  if (query) parameters.set("q", query);
  if (cursor) parameters.set("cursor", cursor);
  if (channelId) parameters.set("channel_id", channelId);
  return json<VideoPage>(`/videos?${parameters}`, { signal });
}

export function videoPath(id: string) {
  return `/videos/${encodeURIComponent(id)}`;
}

export function thumbnailUrl(id: string) {
  return `${API}${videoPath(id)}/thumbnail.jpg`;
}

export function getWatch(id: string, signal: AbortSignal) {
  return json<WatchVideo>(videoPath(id), { signal });
}

export async function registerVideoView(id: string, playedMs: number, signal: AbortSignal) {
  async function submit(useWebLocks: boolean) {
    const path = `${videoPath(id)}/views`;
    const token = await csrfToken(signal);
    const request = mutationJson({ played_ms: playedMs }, token);
    const headers = new Headers(request.headers);
    if (!useWebLocks) headers.set("X-View-Bootstrap", "cookie-only");
    const send = () => json<{ counted: boolean; views_count: string }>(path, { ...request, headers, signal });
    async function sendWithCookie() {
      try {
        return await send();
      } catch (error) {
        // A new guest receives its cookie before the first write.
        if (hasStatus(error, 409)) return send();
        throw error;
      }
    }

    if (useWebLocks) return sendWithCookie();
    try {
      return await send();
    } catch (error) {
      if (!hasStatus(error, 409)) throw error;
      headers.set("X-View-Bootstrap", await guestViewBootstrap(signal));
      return sendWithCookie();
    }
  }

  // Serializes the first cookie issuance and the CSRF exchange across tabs.
  return navigator.locks
    ? navigator.locks.request("clonetube-video-view", { signal }, () => submit(true))
    : submit(false);
}

export async function createReport(id: string, reason: ReportReason, description: string, signal: AbortSignal) {
  return json<Report>(`${videoPath(id)}/reports`, {
    ...mutationJson({ reason, description: description.trim() ? description : null }, await csrfToken(signal)), signal,
  });
}

export function listReports(status: ReportStatus, cursor: string | null, signal: AbortSignal) {
  const query = pageQuery(cursor);
  query.set("status", status);
  return json<ReportPage>(`/moderation/reports?${query}`, { signal });
}

export async function reviewReport(id: string, decision: ReviewDecision, signal: AbortSignal) {
  return json<Report>(`/moderation/reports/${encodeURIComponent(id)}`, {
    ...mutationJson({ decision }, await csrfToken(signal), "PATCH"), signal,
  });
}

export async function moderateVideo(report: Report, moderation: StudioVideo["moderation"], signal: AbortSignal) {
  await request(`/moderation${videoPath(report.video_id)}`, {
    ...mutationJson({ moderation, report_id: report.id }, await csrfToken(signal), "PUT"), signal,
  });
}

function userRolePath(username: string) {
  return `/admin/users/${encodeURIComponent(username)}/role`;
}

export function getUserRole(username: string, signal: AbortSignal) {
  return json<{ role: Role }>(userRolePath(username), { signal });
}

export async function assignRole(username: string, role: Role, signal: AbortSignal) {
  await request(userRolePath(username), {
    ...mutationJson({ role }, await csrfToken(signal), "PUT"), signal,
  });
}

export function getChannel(username: string, signal: AbortSignal) {
  return json<Channel>(channelPath(username), { signal });
}

function channelPath(username: string) {
  return `/channels/${encodeURIComponent(username)}`;
}

export async function setSubscription(username: string, subscribed: boolean) {
  return json<Subscription>(`${channelPath(username)}/subscription`, {
    method: subscribed ? "PUT" : "DELETE",
    headers: { "X-CSRF-Token": await csrfToken() },
  });
}

export function listSubscriptions(cursor: string | null, signal: AbortSignal) {
  return json<SubscriptionChannelPage>(`/me/subscriptions?${pageQuery(cursor, 10)}`, { signal });
}

export function listSubscriptionVideos(cursor: string | null, signal: AbortSignal) {
  return json<VideoPage>(`/me/subscriptions/videos?${pageQuery(cursor)}`, { signal });
}

export async function updateChannel(patch: ChannelPatch, signal?: AbortSignal) {
  return json<Channel>("/me/channel", { ...mutationJson(patch, await csrfToken(signal), "PATCH"), signal });
}

export async function uploadChannelImage(kind: ChannelImage, file: File, signal?: AbortSignal) {
  return json<Channel>(`/me/channel/${kind}`, {
    method: "PUT",
    headers: { "X-CSRF-Token": await csrfToken(signal), "Content-Type": file.type },
    body: file,
    signal,
  });
}

export async function updateReaction(id: string, kind: Reaction | null) {
  const token = await csrfToken();
  return json<Reactions>(`${videoPath(id)}/reaction`, kind
    ? mutationJson({ kind }, token, "PUT")
    : { method: "DELETE", headers: { "X-CSRF-Token": token } });
}

function commentsPath(id: string, commentId?: string) {
  const path = `${videoPath(id)}/comments`;
  return commentId ? `${path}/${encodeURIComponent(commentId)}` : path;
}

export function listComments(id: string, rootId: string | undefined, cursor: string | null, signal: AbortSignal) {
  const parameters = new URLSearchParams({ limit: "20" });
  if (cursor) parameters.set("cursor", cursor);
  const path = rootId ? `${commentsPath(id, rootId)}/replies` : commentsPath(id);
  return json<CommentPage>(`${path}?${parameters}`, { signal });
}

export async function addComment(id: string, content: string, reply?: { root: string; target: string }) {
  const path = reply ? `${commentsPath(id, reply.root)}/replies` : commentsPath(id);
  const body = reply ? { content, reply_to_id: reply.target } : { content };
  return json<Comment>(path, mutationJson(body, await csrfToken()));
}

export async function updateComment(id: string, commentId: string, content: string, signal: AbortSignal) {
  return json<Comment>(commentsPath(id, commentId), {
    ...mutationJson({ content }, await csrfToken(signal), "PATCH"), signal,
  });
}

export async function deleteComment(id: string, commentId: string) {
  return json<{ items: CommentChange[] }>(`${commentsPath(id, commentId)}?include_changes=true`, {
    method: "DELETE", headers: { "X-CSRF-Token": await csrfToken() },
  });
}

export async function register(credentials: Credentials, signal?: AbortSignal) {
  return json<User>("/auth/register", { ...mutationJson(credentials, await csrfToken(signal)), signal });
}

export async function login(credentials: Login, signal?: AbortSignal) {
  return json<User>("/auth/login", { ...mutationJson(credentials, await csrfToken(signal)), signal });
}

export async function logout() {
  await request("/auth/logout", {
    method: "POST",
    headers: { "X-CSRF-Token": await csrfToken() },
  });
}

export function listStudio(cursor: string | null, signal?: AbortSignal) {
  return json<StudioPage>(`/me/videos?${pageQuery(cursor)}`, { signal });
}

function pageQuery(cursor: string | null, limit = 20) {
  const query = new URLSearchParams({ limit: String(limit) });
  if (cursor) query.set("cursor", cursor);
  return query;
}

function playlistPath(id: string) {
  return `/playlists/${encodeURIComponent(id)}`;
}

export function listPlaylists(username: string, cursor: string | null, signal: AbortSignal) {
  return json<PlaylistPage>(`${channelPath(username)}/playlists?${pageQuery(cursor)}`, { signal });
}

export function getPlaylist(id: string, signal: AbortSignal) {
  return json<Playlist>(playlistPath(id), { signal });
}

export function listPlaylistItems(id: string, cursor: string | null, signal: AbortSignal) {
  return json<VideoPage>(`${playlistPath(id)}/items?${pageQuery(cursor, 100)}`, { signal });
}

export async function createPlaylist(input: PlaylistInput, signal: AbortSignal) {
  return json<Playlist>("/playlists", { ...mutationJson(input, await csrfToken(signal)), signal });
}

export async function updatePlaylist(id: string, input: PlaylistInput, signal: AbortSignal) {
  return json<Playlist>(playlistPath(id), { ...mutationJson(input, await csrfToken(signal), "PATCH"), signal });
}

async function playlistMutation(path: string, method: "PUT" | "DELETE", signal: AbortSignal, token?: string) {
  await request(path, { method, headers: { "X-CSRF-Token": token ?? await csrfToken(signal) }, signal });
}

export function deletePlaylist(id: string, signal: AbortSignal) {
  return playlistMutation(playlistPath(id), "DELETE", signal);
}

export function setPlaylistItem(id: string, videoId: string, added: boolean, signal: AbortSignal, token?: string) {
  return playlistMutation(`${playlistPath(id)}/items/${encodeURIComponent(videoId)}`, added ? "PUT" : "DELETE", signal, token);
}

export async function movePlaylistItem(id: string, videoId: string, before: string | null, signal: AbortSignal) {
  const path = `${playlistPath(id)}/items/${encodeURIComponent(videoId)}/position`;
  await request(path, { ...mutationJson({ before_video_id: before }, await csrfToken(signal), "PUT"), signal });
}

export function clearUnavailablePlaylistItems(id: string, signal: AbortSignal) {
  return playlistMutation(`${playlistPath(id)}/unavailable-items`, "DELETE", signal);
}

export function listShared(cursor: string | null, signal: AbortSignal) {
  return json<VideoPage>(`/me/shared-videos?${pageQuery(cursor)}`, { signal });
}

function studioPath(id: string) {
  return `/me/videos/${encodeURIComponent(id)}`;
}

export function getStudio(id: string, signal?: AbortSignal) {
  return json<StudioVideo>(studioPath(id), { signal });
}

export async function patchStudioVideo(id: string, patch: VideoPatch, signal: AbortSignal) {
  return json<StudioVideo>(studioPath(id), { ...mutationJson(patch, await csrfToken(signal), "PATCH"), signal });
}

export async function deleteStudioVideo(id: string, signal: AbortSignal) {
  await request(studioPath(id), {
    method: "DELETE", headers: { "X-CSRF-Token": await csrfToken(signal) }, signal,
  });
}

export function listGrants(id: string, cursor: string | null, signal: AbortSignal) {
  return json<GrantPage>(`${studioPath(id)}/grants?${pageQuery(cursor)}`, { signal });
}

export async function setGrant(id: string, username: string, granted: boolean, signal: AbortSignal) {
  await request(`${studioPath(id)}/grants/${encodeURIComponent(username)}`, {
    method: granted ? "PUT" : "DELETE",
    headers: { "X-CSRF-Token": await csrfToken(signal) },
    signal,
  });
}

export function sendSource(
  id: string,
  file: File,
  token: string,
  onBytes: (bytes: number) => void,
  signal?: AbortSignal,
): Promise<StudioVideo> {
  return new Promise((resolve, reject) => {
    signal?.throwIfAborted();
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    const cleanup = () => signal?.removeEventListener("abort", abort);
    xhr.open("PUT", `${API}${studioPath(id)}/source`);
    xhr.responseType = "json";
    xhr.timeout = 15 * 60 * 1000 + 15_000;
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-CSRF-Token", token);
    xhr.upload.onprogress = (event) => onBytes(Math.min(file.size, event.loaded));
    xhr.onload = () => {
      cleanup();
      if (xhr.status === 202 && xhr.response?.id === id && xhr.response?.status === "QUEUED") {
        resolve(xhr.response as StudioVideo);
      } else {
        reject(new ApiError(xhr.status, xhr.getResponseHeader("Retry-After")));
      }
    };
    xhr.onerror = xhr.ontimeout = xhr.onabort = () => {
      cleanup();
      reject(new ApiError(0));
    };
    signal?.addEventListener("abort", abort, { once: true });
    xhr.send(file);
  });
}

export async function uploadVideo(
  metadata: VideoInput,
  file: File,
  onCard: (video: StudioVideo) => void,
  onBytes: (bytes: number) => void,
  signal?: AbortSignal,
) {
  const token = await csrfToken(signal);
  const card = await json<StudioVideo>("/me/videos", { ...mutationJson(metadata, token), signal });
  signal?.throwIfAborted();
  onCard(card);
  return sendSource(card.id, file, token, onBytes, signal);
}
