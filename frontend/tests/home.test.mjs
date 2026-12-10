import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

test("home renders guest search and the public feed entry point", async () => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const { App } = await vite.ssrLoadModule("/src/App.tsx");
    const html = renderToStaticMarkup(createElement(App));

    assert.match(html, /<a [^>]*href="\/"[^>]*>.*CloneTube<\/a>/);
    assert.doesNotMatch(html, /href="\/docs"|Swagger/);
    assert.match(html, /<h1[^>]*>Главная<\/h1>/);
    assert.match(html, /<a [^>]*class="icon-button header-settings"[^>]*href="\/settings"[^>]*>|<a [^>]*href="\/settings"[^>]*class="icon-button header-settings"[^>]*>/);
    assert.equal((html.match(/href="\/settings"/g) ?? []).length, 1);
    assert.doesNotMatch(html, /theme-menu|Настройки оформления/);
    assert.match(html, /href="\/subscriptions"[^>]*>.*Подписки<\/span>/);
    assert.match(html, /<form [^>]*role="search"/);
    assert.match(html, /<input [^>]*aria-label="Поиск видео"[^>]*type="search"/);
    assert.match(html, /role="status">Загружаем видео/);
    assert.doesNotMatch(html, /Новое в подписках/);
  } finally {
    await vite.close();
  }
});

test("the subscriptions page preserves the guest return link and describes loading for signed-in viewers", async () => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const { Subscriptions, SubscriptionFeed } = await vite.ssrLoadModule("/src/Subscriptions.tsx");
    const render = (component, props) => renderToStaticMarkup(createElement(component, props));
    const user = { id: "viewer", username: "test_viewer", role: "USER", channel_id: "viewer_channel" };
    const onSessionExpired = () => {};
    const page = { items: [], loading: true, problem: "", next_cursor: null, loadMore() {} };
    assert.match(render(Subscriptions, { user: null, page }), /href="\/login\?next=%2Fsubscriptions"/);
    assert.match(render(Subscriptions, { user, page }), /role="status">Загружаем подписки/);
    assert.equal(render(SubscriptionFeed, { onSessionExpired }), "");
  } finally {
    await vite.close();
  }
});

test("the sidebar limits subscribed channels and the channel carousel links on its heading", async () => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const { Subscriptions, SubscriptionSidebar } = await vite.ssrLoadModule("/src/Subscriptions.tsx");
    const channel = (index) => ({
      id: `channel-${index}`, username: `channel_${index}`, display_name: `Канал ${index}`, avatar_url: null,
    });
    const first = channel(0);
    const video = {
      id: "3ea24d88-cd1b-4929-8cdf-b54863cea1a3", channel_username: first.username, channel_name: first.display_name,
      channel_id: first.id, duration_ms: 1000, views_count: "0", created_at: "2026-12-01T10:00:00Z", title: "Карусель",
    };
    const page = {
      items: Array.from({ length: 10 }, (_, index) => ({
        channel: channel(index), videos: { items: index === 0 ? [video] : [], next_cursor: null },
      })),
      loading: false, problem: "", next_cursor: "fixture-cursor", loadMore() {},
    };
    const render = (component, props) => renderToStaticMarkup(createElement(component, props));
    const sidebar = render(SubscriptionSidebar, { page, pathname: "/subscriptions", expanded: true, onNavigate() {} });
    assert.equal((sidebar.match(/href="\/subscriptions"/g) ?? []).length, 1);
    assert.match(sidebar, /href="\/subscriptions"[^>]*>.*Подписки<\/span><\/a><div class="sidebar-subscriptions"/);
    assert.match(sidebar, /aria-current="page"/);
    assert.doesNotMatch(sidebar, /Подписанные каналы/);
    assert.equal((sidebar.match(/href="\/channel\//g) ?? []).length, 7);
    assert.match(sidebar, /aria-expanded="false"[^>]*>.*Показать ещё<\/button>/);
    const compact = render(SubscriptionSidebar, { page, pathname: "/", expanded: false, onNavigate() {} });
    assert.match(compact, /<span class="visually-hidden">Подписки<\/span>/);
    assert.doesNotMatch(compact, /href="\/channel\/|aria-current/);
    const guest = render(SubscriptionSidebar, { pathname: "/", expanded: true, onNavigate() {} });
    assert.match(guest, /href="\/subscriptions"/);
    assert.doesNotMatch(guest, /href="\/channel\/|Показать ещё/);
    const gallery = render(Subscriptions, { user: { id: "viewer" }, page });
    assert.match(gallery, /<h2[^>]*><a [^>]*href="\/channel\/channel_0"/);
    assert.match(gallery, /class="video-carousel-track"[^>]*tabindex="0"/);
    assert.doesNotMatch(gallery, /Все видео/);
  } finally {
    await vite.close();
  }
});

test("the session return path is limited to available local routes", async () => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const { safeReturnPath } = await vite.ssrLoadModule("/src/navigation.tsx");
    assert.equal(safeReturnPath("/studio?upload=1"), "/studio?upload=1");
    assert.equal(safeReturnPath("/search?q=rain+song"), "/search?q=rain+song");
    assert.equal(safeReturnPath("/watch/3ea24d88-cd1b-4929-8cdf-b54863cea1a3"), "/watch/3ea24d88-cd1b-4929-8cdf-b54863cea1a3");
    assert.equal(safeReturnPath("/channel/channel_name"), "/channel/channel_name");
    assert.equal(safeReturnPath("/channel/channel_name/"), "/channel/channel_name");
    assert.equal(safeReturnPath("/channel/channel_name?edit=1&tab=playlists"), "/channel/channel_name?tab=playlists&edit=1");
    assert.equal(safeReturnPath("/subscriptions"), "/subscriptions");
    assert.equal(safeReturnPath("/settings"), "/settings");
    assert.equal(safeReturnPath("/settings/"), "/settings");
    assert.equal(safeReturnPath("https://example.invalid/studio"), "/");
    assert.equal(safeReturnPath("//example.invalid/studio"), "/");
    assert.equal(safeReturnPath("/docs"), "/");
    assert.equal(safeReturnPath("/channel/..%2fprofile"), "/");
  } finally {
    await vite.close();
  }
});
