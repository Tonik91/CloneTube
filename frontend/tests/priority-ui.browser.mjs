// Production frontend in Chromium with fixed API responses. Real media is covered by playlists.browser.mjs.
import assert from "node:assert/strict";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const { chromium } = await import(process.env.CLONETUBE_PLAYWRIGHT_MODULE ?? "playwright");
const dist = process.argv[2] ?? fileURLToPath(new URL("../dist/", import.meta.url));
const browser = process.env.CLONETUBE_BROWSER_CDP
  ? await chromium.connectOverCDP(process.env.CLONETUBE_BROWSER_CDP)
  : await chromium.launch({ executablePath: process.env.CLONETUBE_CHROMIUM, channel: process.env.CLONETUBE_CHROMIUM_CHANNEL });
const page = await browser.newPage({ viewport: { width: 1200, height: 560 } });
const origin = "http://priority-ui.clonetube.test";
const date = "2026-12-01T10:00:00Z";
const user = { id: "fixture-user", username: "viewer", role: "USER", channel_id: "viewer-channel" };
const list = (items) => ({ items, next_cursor: null });
const channels = Array.from({ length: 10 }, (_, index) => ({
  id: `channel-${index}`, username: `author_${index}`, display_name: index === 6 ? "W".repeat(80) : `Канал ${index}`,
  avatar_url: null, banner_url: null, subscriber_count: 1, description: "",
}));
const videos = Array.from({ length: 11 }, (_, index) => {
  const id = `3ea24d88-cd1b-4929-8cdf-${String(index).padStart(12, "0")}`;
  const author = index < 8 ? channels[0] : channels[index - 7];
  return {
    id, title: `Видео ${index}`, created_at: date, visibility: "PUBLIC", duration_ms: 10_000, views_count: "0",
    channel_id: author.id, channel_username: author.username, channel_name: author.display_name,
    thumbnail_url: `/api/v1/videos/${id}/thumbnail.jpg`,
  };
});
const playlist = {
  id: "c657bc22-30ab-457c-9271-5c3d92ddb102", title: "Тестовый плейлист", visibility: "PUBLIC",
  description: "", channel_id: channels[0].id, created_at: date,
};
let signedIn = true;
let subscriptions = channels.slice(0, 9);
const jpeg = Buffer.from(await page.evaluate(() => {
  const canvas = document.createElement("canvas");
  canvas.width = 160;
  canvas.height = 90;
  return canvas.toDataURL("image/jpeg").split(",")[1];
}), "base64");

await page.route(`${origin}/**`, async (route) => {
  const { pathname, searchParams } = new URL(route.request().url());
  const method = route.request().method();
  if (pathname === "/api/v1/me") return route.fulfill(signedIn ? { json: user } : { status: 401 });
  if (pathname === "/api/v1/auth/csrf") return route.fulfill({ json: { csrf_token: "fixture-only" } });
  if (pathname === "/api/v1/me/subscriptions") return route.fulfill({ json: list(subscriptions.map((channel) => ({
    channel: { ...channel, subscribed: true }, videos: list(videos.filter((video) => video.channel_id === channel.id)),
  }))) });
  if (pathname === "/api/v1/me/subscriptions/videos") return route.fulfill({ json: list(videos) });
  const channelMatch = /^\/api\/v1\/channels\/(\w+)(\/subscription)?$/.exec(pathname);
  if (channelMatch) {
    const channel = channels.find(({ username }) => username === channelMatch[1]) ??
      { ...channels[0], id: user.channel_id, username: user.username };
    if (channelMatch[2]) {
      subscriptions = subscriptions.filter(({ id }) => id !== channel.id);
      if (method === "PUT") subscriptions.unshift(channel);
      return route.fulfill({ json: { subscribed: method === "PUT", subscriber_count: Number(method === "PUT") } });
    }
    return route.fulfill({ json: { ...channel, subscribed: subscriptions.includes(channel) } });
  }
  if (pathname === "/api/v1/videos") {
    const channelId = searchParams.get("channel_id");
    return route.fulfill({ json: list(channelId ? videos.filter((video) => video.channel_id === channelId) : videos) });
  }
  if (pathname.endsWith("/thumbnail.jpg")) return route.fulfill({ contentType: "image/jpeg", body: jpeg });
  const watch = videos.find(({ id }) => pathname === `/api/v1/videos/${id}`);
  if (watch) return route.fulfill({ json: {
    ...watch, description: "", master_url: `/api/v1/videos/${watch.id}/hls/master.m3u8`, variants: [],
    like_count: 0, my_reaction: null, comment_count: 0, my_open_report: false,
  } });
  const playlistPath = `/api/v1/playlists/${playlist.id}`;
  if (pathname === playlistPath) return route.fulfill({ json: playlist });
  if (pathname === `${playlistPath}/items`) return route.fulfill({ json: list(videos.slice(0, 3)) });
  if (pathname.startsWith("/api/")) return route.fulfill({ status: 404 });
  const asset = pathname.startsWith("/assets/") || pathname === "/theme.js" ? pathname.slice(1) : "index.html";
  return route.fulfill({ path: join(dist, asset) });
});

const nav = page.getByRole("navigation", { name: "Основная навигация" });
const subscriptionLink = nav.getByRole("link", { name: "Подписки", exact: true });
const sidebarChannels = nav.locator('a[href="/subscriptions"] + .sidebar-subscriptions a');
const toggle = page.getByRole("button", { name: "Навигация", exact: true });
const button = (name) => page.getByRole("button", { name, exact: true });
const scroll = (track) => track.evaluate((element) => ({ left: element.scrollLeft, end: element.scrollWidth - element.clientWidth }));
const sidebarFits = () => page.locator(".sidebar").evaluate((element) => element.scrollWidth === element.clientWidth);

async function assertDrag(track, target, mouseButton) {
  await track.evaluate((element) => element.scrollTo({ left: 0, behavior: "instant" }));
  await target.scrollIntoViewIfNeeded();
  const box = await target.boundingBox();
  const x = box.x + Math.min(box.width / 2, 55);
  const y = box.y + box.height / 2;
  const url = page.url();
  await page.mouse.move(x, y);
  await page.mouse.down({ button: mouseButton });
  try {
    await page.mouse.move(x + 75, y, { steps: 10 });
    await page.mouse.move(x + 25, y, { steps: 8 });
    assert.ok((await scroll(track)).left > 20,
      `${mouseButton} drag must scroll as soon as the mouse reverses at the left edge`);
    await page.mouse.move(x - 100, y, { steps: 8 });
    assert.ok((await scroll(track)).left > 65,
      `${mouseButton} drag must keep scrolling after leaving the starting card`);
  } finally {
    await page.mouse.up({ button: mouseButton });
  }
  assert.equal(page.url(), url);
  assert.equal(page.context().pages().length, 1);
}

async function assertMouseGestures(track) {
  for (const selector of [".catalog-link img", ".catalog-text h2 a", "li .catalog-text time"]) {
    for (const mouseButton of ["left", "middle"]) {
      await assertDrag(track, track.locator(selector).first(), mouseButton);
    }
  }
}

async function assertWheel(track) {
  await page.evaluate(() => window.scrollTo({ top: 80, behavior: "instant" }));
  await track.hover();
  const { end } = await scroll(track);
  assert.ok(end > 50);
  for (const [left, delta, expected] of [[end - 15, 320, end], [15, -320, 0]]) {
    await track.evaluate((element, value) => element.scrollTo({ left: value, behavior: "instant" }), left);
    const top = await page.evaluate(() => scrollY);
    assert.ok(top > 0, "the vertical page must have room to move at the start edge");
    // Two packets from the same gesture include one after reaching the boundary.
    await page.mouse.wheel(0, delta);
    await page.mouse.wheel(0, delta);
    await page.waitForFunction(([expected, top]) => {
      const current = document.querySelector(".video-carousel-track:hover");
      return current && Math.abs(current.scrollLeft - expected) < 1 && scrollY === top;
    }, [expected, top], { timeout: 3000 });
    await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.equal(await page.evaluate(() => scrollY), top);
  }
}

async function assertPageWheel(target) {
  await target.hover();
  const top = await page.evaluate(() => scrollY);
  await page.mouse.wheel(0, 170);
  await page.waitForFunction((initial) => scrollY > initial, top, { timeout: 3000 });
}

try {
  await page.goto(origin);
  await sidebarChannels.first().waitFor();
  assert.equal(await subscriptionLink.count(), 1);
  assert.equal(await sidebarChannels.count(), 7);
  assert.equal(await sidebarFits(), true, "long channel names must fit in the sidebar");
  assert.equal(await nav.getByText("Подписанные каналы", { exact: true }).count(), 0);
  await button("Показать ещё").click();
  assert.equal(await sidebarChannels.count(), 9);
  await button("Свернуть").click();
  assert.equal(await sidebarChannels.count(), 7);
  await toggle.click();
  assert.equal(await sidebarChannels.count(), 0);
  assert.equal(await subscriptionLink.count(), 1);
  await toggle.click();

  const homeTrack = page.getByRole("list", { name: "Новое в подписках", exact: true });
  await assertMouseGestures(homeTrack);
  await homeTrack.evaluate((element) => element.scrollTo({ left: 0, behavior: "instant" }));
  await homeTrack.press("ArrowRight");
  await page.waitForFunction(() => document.activeElement?.scrollLeft > 5);
  await assertWheel(homeTrack);
  await homeTrack.evaluate((element) => element.scrollTo({ left: 0, behavior: "instant" }));
  await homeTrack.locator(".catalog-link img").first().click();
  await page.waitForURL(`**/watch/${videos[0].id}`);

  await subscriptionLink.click();
  assert.equal(await subscriptionLink.getAttribute("aria-current"), "page");
  const channelTrack = page.getByRole("list", { name: channels[0].display_name, exact: true });
  await assertMouseGestures(channelTrack);
  await page.setViewportSize({ width: 3440, height: 1100 });
  assert.ok((await scroll(channelTrack)).end > 50, "a long channel carousel still scrolls on an ultrawide display");
  await assertDrag(channelTrack, channelTrack.locator(".catalog-link img").first(), "left");
  await page.setViewportSize({ width: 1200, height: 560 });
  await assertWheel(channelTrack);
  await channelTrack.evaluate((element) => element.scrollTo({ left: 0, behavior: "instant" }));
  await channelTrack.press("ArrowRight");
  await page.waitForFunction(() => document.activeElement?.scrollLeft > 5);
  await channelTrack.evaluate((element) => element.scrollTo({ left: 0, behavior: "instant" }));
  await channelTrack.locator(".catalog-link img").first().click();
  await page.waitForURL(`**/watch/${videos[0].id}`);
  await subscriptionLink.click();
  const singleTrack = page.getByRole("list", { name: channels[1].display_name, exact: true });
  assert.equal((await scroll(singleTrack)).end, 0);
  await assertPageWheel(singleTrack);
  await assertPageWheel(page.getByRole("main").getByRole("heading", { name: "Подписки", exact: true }));
  console.log("PASS drag, click, keyboard and wheel in the subscription carousels");

  await page.goto(`${origin}/channel/${channels[9].username}`);
  await button("Подписаться").click();
  await sidebarChannels.filter({ hasText: channels[9].display_name }).waitFor();
  await button("Отписаться").click();
  await sidebarChannels.filter({ hasText: channels[9].display_name }).waitFor({ state: "detached" });

  await page.setViewportSize({ width: 390, height: 844 });
  await toggle.click();
  await sidebarChannels.first().waitFor();
  assert.equal(await sidebarChannels.count(), 7);
  assert.equal(await sidebarFits(), true, "long channel names must fit in the mobile drawer");
  await subscriptionLink.click();
  await nav.waitFor({ state: "hidden" });
  await page.setViewportSize({ width: 1200, height: 760 });
  signedIn = false;
  await page.reload();
  await page.getByRole("heading", { name: "Подписывайтесь на любимые каналы" }).waitFor();
  assert.equal(await sidebarChannels.count(), 0);
  assert.equal(await subscriptionLink.count(), 1);
  console.log("PASS unified subscription navigation on desktop, compact, mobile and guest layouts");

  await page.goto(`${origin}/playlists/${playlist.id}?channel=${channels[0].username}`);
  const secondRow = page.locator(".playlist-item").nth(1);
  const secondVideo = videos[1];
  const thumbnail = secondRow.locator(".playlist-item-thumbnail");
  const title = secondRow.getByRole("link", { name: secondVideo.title, exact: true });
  const author = secondRow.getByRole("link", { name: secondVideo.channel_name, exact: true });
  const queue = page.getByRole("region", { name: "Очередь плейлиста" });

  async function assertSelection(index) {
    const video = videos[index];
    await page.waitForURL((url) => url.pathname === `/watch/${video.id}` && url.searchParams.get("playlist") === playlist.id);
    await queue.getByText(`${index + 1} из 3`, { exact: true }).waitFor();
    assert.equal(await queue.locator('[aria-current="true"] .playlist-playback-title').textContent(), video.title);
  }

  await thumbnail.click();
  await assertSelection(1);
  await page.reload();
  await assertSelection(1);
  await page.goBack();
  await title.waitFor();
  await page.goForward();
  await assertSelection(1);
  await page.goBack();
  await secondRow.click({ position: { x: 3, y: 3 } });
  await assertSelection(1);
  await page.goBack();
  await author.waitFor();
  const rowBounds = await secondRow.boundingBox();
  const channelBounds = await author.boundingBox();
  const gap = channelBounds.x + channelBounds.width + 14;
  assert.ok(gap < rowBounds.x + rowBounds.width);
  await page.mouse.click(gap, channelBounds.y + channelBounds.height / 2);
  await assertSelection(1);
  await page.goBack();
  await author.click();
  await page.waitForURL(`**/channel/${secondVideo.channel_username}`);
  await page.goBack();
  await title.press("Enter");
  await assertSelection(1);
  await page.locator("video").dispatchEvent("ended");
  await assertSelection(2);
  console.log("PASS full playlist row, channel text, reload, history and routing on ended");
} finally {
  await browser.close();
}
