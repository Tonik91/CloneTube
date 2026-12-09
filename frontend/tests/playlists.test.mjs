import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const playlistId = "c657bc22-30ab-457c-9271-5c3d92ddb102";
const videoId = "3ea24d88-cd1b-4929-8cdf-b54863cea1a3";
const base = `/api/v1/playlists/${playlistId}`;
const details = { title: "Демо", description: "", visibility: "PRIVATE" };

test("playlist client uses the published operations and joins only a consistent visible sequence", async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const api = await vite.ssrLoadModule("/src/api.ts");
    const { readPlaylistItems, reorderPlaylistItems } = await vite.ssrLoadModule("/src/playlistData.ts");
    const signal = new AbortController().signal;
    const requests = [];
    let read = 0;

    t.mock.method(globalThis, "fetch", async (url, options) => {
      assert.equal(options.credentials, "same-origin");
      assert.equal(options.signal, signal);
      const { method = "GET", headers, body } = options;
      if (url === "/api/v1/auth/csrf") return Response.json({ csrf_token: "test-only" });
      requests.push([method, url, body && JSON.parse(body)]);
      if (method !== "GET") assert.equal(headers["X-CSRF-Token"], "test-only");
      if (body) assert.equal(headers["Content-Type"], "application/json");
      if (url.startsWith(base + "/items?")) {
        read += 1;
        if (read === 1) return Response.json({ items: [{ id: "stale" }], next_cursor: "a+/" });
        if (read === 2) {
          assert.match(url, /cursor=a%2B%2F$/);
          return new Response(null, { status: 409 });
        }
        if (read === 3) return Response.json({ items: [{ id: videoId }], next_cursor: "fresh" });
        assert.match(url, /cursor=fresh$/);
        return Response.json({ items: [{ id: "other-visible" }], next_cursor: null });
      }
      if (url.includes("/channels/")) return Response.json({ items: [], next_cursor: null });
      if (method === "PUT" || method === "DELETE") return new Response(null, { status: 204 });
      return Response.json({ id: playlistId, ...details }, { status: method === "POST" ? 201 : 200 });
    });

    await api.listPlaylists("channel_name", "a+/", signal);
    await api.getPlaylist(playlistId, signal);
    await api.createPlaylist(details, signal);
    await api.updatePlaylist(playlistId, details, signal);
    await api.setPlaylistItem(playlistId, videoId, true, signal);
    await api.setPlaylistItem(playlistId, videoId, false, signal);
    await api.movePlaylistItem(playlistId, videoId, null, signal);
    await api.clearUnavailablePlaylistItems(playlistId, signal);
    await api.deletePlaylist(playlistId, signal);
    assert.deepEqual(requests, [
      ["GET", "/api/v1/channels/channel_name/playlists?limit=20&cursor=a%2B%2F", undefined],
      ["GET", base, undefined],
      ["POST", "/api/v1/playlists", details],
      ["PATCH", base, details],
      ["PUT", `${base}/items/${videoId}`, undefined],
      ["DELETE", `${base}/items/${videoId}`, undefined],
      ["PUT", `${base}/items/${videoId}/position`, { before_video_id: null }],
      ["DELETE", base + "/unavailable-items", undefined],
      ["DELETE", base, undefined],
    ]);

    const items = await readPlaylistItems(playlistId, signal);
    assert.deepEqual(items.map(({ id }) => id), [videoId, "other-visible"]);
    const order = [...items, { id: "third" }, { id: "fourth" }];
    const down = reorderPlaylistItems(order, 0, 2);
    assert.deepEqual(down.items.map(({ id }) => id), ["other-visible", "third", videoId, "fourth"]);
    assert.equal(down.before, "fourth");
    const up = reorderPlaylistItems(order, 3, 0);
    assert.deepEqual(up.items.map(({ id }) => id), ["fourth", videoId, "other-visible", "third"]);
    assert.equal(up.before, videoId);
    assert.equal(reorderPlaylistItems(order, 0, 3).before, null);
    assert.equal(reorderPlaylistItems(order, 1, 1), undefined);
    assert.equal(reorderPlaylistItems(order, 1, -1), undefined);
    assert.equal(order[0].id, videoId);
  } finally {
    await vite.close();
  }
});

test("own playlist candidates use only watchable cards and retain the studio cursor", async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const { listOwnPlaylistCandidates } = await vite.ssrLoadModule("/src/playlistData.ts");
    const base = { status: "READY", visibility: "PRIVATE", moderation: "VISIBLE" };
    const privateVideo = { ...base, id: "private" };
    const requests = [];
    t.mock.method(globalThis, "fetch", async (url) => {
      requests.push(url);
      if (url.startsWith("/api/v1/me/videos?")) return Response.json({
        items: [
          privateVideo,
          { ...base, id: "unavailable" },
          { ...base, id: "hidden", moderation: "HIDDEN" },
          { ...base, id: "queued", status: "QUEUED" },
        ],
        next_cursor: "another-page",
      });
      if (url.endsWith("/private")) return Response.json({ id: "private", duration_ms: 2450, views_count: "0", channel_name: "Демо" });
      assert.equal(url, "/api/v1/videos/unavailable");
      return new Response(null, { status: 404 });
    });
    const current = await listOwnPlaylistCandidates("studio+cursor", new AbortController().signal);
    assert.deepEqual(current, {
      items: [{ id: "private", duration_ms: 2450, views_count: "0", channel_name: "Демо" }],
      next_cursor: "another-page",
    });
    assert.deepEqual(requests, [
      "/api/v1/me/videos?limit=20&cursor=studio%2Bcursor", "/api/v1/videos/private", "/api/v1/videos/unavailable",
    ]);
  } finally {
    await vite.close();
  }
});

test("playlist URLs preserve authorized return destinations and normalize direct links", async () => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const { safeReturnPath, playlistRoute, playlistUrl, watchId, watchUrl } = await vite.ssrLoadModule("/src/navigation.tsx");
    const { SaveVideo } = await vite.ssrLoadModule("/src/PlaylistSave.tsx");
    const { PlaylistForm } = await vite.ssrLoadModule("/src/PlaylistForm.tsx");
    const playlist = { id: playlistId, username: "channel_name" };
    const destination = watchUrl(videoId, playlist);

    assert.equal(watchId(`/watch/${videoId.toUpperCase()}/`), videoId);
    assert.deepEqual(playlistRoute(new URL(playlistUrl(playlist), "https://example.test")), playlist);
    assert.equal(safeReturnPath(destination), destination);
    assert.equal(safeReturnPath("/channel/channel_name?tab=playlists"), "/channel/channel_name?tab=playlists");
    assert.equal(safeReturnPath("/playlists"), "/playlists");
    assert.equal(safeReturnPath(`/watch/${videoId}?playlist=%2F%2Fexample.test`), watchUrl(videoId));

    const guest = renderToStaticMarkup(createElement(SaveVideo, { id: videoId, returnTo: destination, user: null }));
    assert.match(guest, /Войти, чтобы сохранить видео/);
    assert.ok(guest.includes(encodeURIComponent(destination)));
    const regular = renderToStaticMarkup(createElement(PlaylistForm, { initial: { ...details, title: "🙂".repeat(120) } }));
    assert.doesNotMatch(regular, /role="alert"/);
    const excessive = renderToStaticMarkup(createElement(PlaylistForm, { initial: { ...details, title: "🙂".repeat(121) } }));
    assert.match(excessive, /role="alert"/);
  } finally {
    await vite.close();
  }
});
