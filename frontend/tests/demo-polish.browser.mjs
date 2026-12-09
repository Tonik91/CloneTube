import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { join } from "node:path";

const { chromium } = await import(process.env.CLONETUBE_PLAYWRIGHT_MODULE ?? "playwright");
const browser = process.env.CLONETUBE_BROWSER_CDP
  ? await chromium.connectOverCDP(process.env.CLONETUBE_BROWSER_CDP)
  : await chromium.launch({ executablePath: process.env.CLONETUBE_CHROMIUM });
const dist = process.env.CLONETUBE_FRONTEND_DIST ?? fileURLToPath(new URL("../dist/", import.meta.url));
const origin = "http://demo-polish.clonetube.test";
const date = "2026-12-01T10:00:00Z";
const user = { id: "viewer-id", username: "viewer", role: "MODERATOR", channel_id: "channel-id" };
const videos = Array.from({ length: 12 }, (_, index) => ({
  id: `3ea24d88-cd1b-4929-8cdf-${String(index).padStart(12, "0")}`, title: "А".repeat(115), channel_username: user.username,
  channel_id: user.channel_id, channel_name: user.username, thumbnail_url: null,
  created_at: date, visibility: "PUBLIC", duration_ms: 10_000, views_count: "0",
}));
const video = videos[0];
const videoPath = `/api/v1/videos/${video.id}`;
const playlist = { id: "c657bc22-30ab-457c-9271-5c3d92ddb101", title: "Б".repeat(120), description: "", visibility: "PUBLIC",
  channel_id: user.channel_id, created_at: date };
const second = { ...playlist, id: "c657bc22-30ab-457c-9271-5c3d92ddb102", title: "Второй плейлист" };
const list = (items) => ({ items, next_cursor: null });
const root = { id: "root", video_id: video.id, root_id: null, parent_id: null, reply_to_id: null, depth: 0,
  author: "root_author", reply_to_author: null,
  deleted: false, content: "Исходный комментарий", reply_count: 2, created_at: date, updated_at: date };
const firstReply = { ...root, id: "first-reply", root_id: root.id, parent_id: root.id, reply_to_id: root.id, depth: 1,
  author: "reply_author", reply_to_author: "root_author", content: "Первый ответ", reply_count: 0 };
const deleted = { ...firstReply, id: "removed", deleted: true, author: null, reply_to_author: null, content: null, reply_count: 1 };
const orphan = { ...firstReply, id: "orphan", parent_id: deleted.id, reply_to_id: deleted.id, depth: 2,
  reply_to_author: null, content: "Ответ на удалённый комментарий" };
let replies = [firstReply, deleted, orphan];
let count = 12;
const writes = [];
let writeFailure = 503;
let csrfRequests = 0;
const memberships = new Set([playlist.id]);
let decision;
const cases = process.argv.slice(2);
const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
page.setDefaultTimeout(6000);
const pageErrors = [];
page.on("pageerror", (error) => pageErrors.push(error));
await page.route(`${origin}/**`, async (route) => {
  const request = route.request();
  const method = request.method();
  const { pathname } = new URL(request.url());
  if (pathname === "/api/v1/me") return route.fulfill({ json: user });
  if (pathname === "/api/v1/auth/csrf") {
    csrfRequests++;
    return route.fulfill({ json: { csrf_token: "fixture" } });
  }
  if (pathname === "/api/v1/videos") return route.fulfill({ json: list(videos) });
  if (pathname === videoPath) return route.fulfill({ json: { ...video,
    master_url: `${videoPath}/hls/master.m3u8`,
    variants: [{ label: "640x360", width: 640, height: 360, playlist_url: `${videoPath}/hls/640x360/index.m3u8` }],
    description: "", like_count: 0, my_reaction: null, comment_count: replies.length, my_open_report: false,
  } });
  if (pathname === `${videoPath}/comments`) return route.fulfill({ json: list([{ ...root,
    reply_count: replies.filter((item) => !item.deleted).length }]) });
  if (pathname === `${videoPath}/comments/${root.id}/replies`) {
    if (method === "POST") {
      const body = request.postDataJSON();
      const reply = { ...firstReply, id: "new", author: user.username, content: body.content,
        parent_id: body.reply_to_id, reply_to_id: body.reply_to_id, reply_to_author: firstReply.author, depth: 2, created_at: "2026-12-01T10:01:00Z", updated_at: "2026-12-01T10:01:00Z" };
      replies = [...replies, reply];
      return route.fulfill({ status: 201, json: reply });
    }
    return route.fulfill({ json: list(replies) });
  }
  if (method === "PATCH" && pathname === `${videoPath}/comments/new`) {
    const updated = { ...replies.at(-1), content: request.postDataJSON().content };
    replies = [...replies.slice(0, -1), updated];
    return route.fulfill({ json: updated });
  }
  if (pathname === `/api/v1/channels/${user.username}`) return route.fulfill({ json: {
    id: user.channel_id, username: user.username, display_name: user.username, subscriber_count: 0, description: "",
  } });
  if (pathname === `/api/v1/channels/${user.username}/playlists`) return route.fulfill({ json: list([playlist, second]) });
  for (const item of [playlist, second]) {
    const path = `/api/v1/playlists/${item.id}`;
    if (pathname === path) return route.fulfill({ json: item });
    if (pathname === `${path}/items`) return route.fulfill({ json: list(item === playlist
      ? videos.slice(memberships.has(item.id) ? 0 : 1, count) : memberships.has(item.id) ? [video] : []) });
    if (pathname === `${path}/items/${video.id}`) {
      writes.push([item.id, method]);
      if (item === second && writeFailure) {
        const status = writeFailure;
        writeFailure = 0;
        return route.fulfill({ status });
      }
      if (method === "PUT") memberships.add(item.id);
      if (method === "DELETE") memberships.delete(item.id);
      return route.fulfill({ status: 204 });
    }
  }
  if (pathname === "/api/v1/moderation/reports") return route.fulfill({ json: list([{
    id: "report", video_id: video.id, reason: "OTHER", description: "", status: "OPEN",
    reporter_username: user.username, created_at: date,
  }]) });
  if (method === "PATCH" && pathname === "/api/v1/moderation/reports/report") {
    decision = request.postDataJSON();
    return route.fulfill({ json: { id: "report", video_id: video.id, status: "RESOLVED" } });
  }
  if (pathname.startsWith("/api/")) return route.fulfill({ status: 404 });
  const asset = pathname.startsWith("/assets/") || pathname === "/theme.js" ? pathname.slice(1) : "index.html";
  const path = join(dist, asset);
  return route.fulfill({ path, body: await readFile(path) });
});

const open = (path) => page.goto(origin + path);
const watch = `/watch/${video.id}`;
const button = (parent, name) => parent.getByRole("button", { name, exact: true });
const selectTheme = async (theme) => {
  await page.emulateMedia({ colorScheme: theme });
  await page.evaluate(() => localStorage.clear());
};
let failures = 0;
async function check(id, scenario) {
  if (cases.length && !cases.includes(id)) return;
  try {
    await scenario();
    console.log(`PASS ${id}`);
  } catch (error) {
    failures++;
    console.error(`FAIL ${id}`, error);
  }
}

try {
  await check("UI-53", async () => {
    await open(`${watch}?playlist=${playlist.id}`);
    const queue = page.locator(".playlist-playback-list");
    const rows = queue.locator("li");
    await rows.nth(11).waitFor();
    assert.equal(await queue.evaluate((node) => {
      const bottom = node.getBoundingClientRect().bottom;
      return [...node.children].filter((child) => child.getBoundingClientRect().bottom <= bottom).length;
    }), 10);
    assert.ok(await queue.evaluate((node) => node.scrollHeight > node.clientHeight));
    count = 3;
    await page.reload();
    await rows.nth(2).waitFor();
    assert.equal(await queue.evaluate((node) => node.scrollHeight - node.clientHeight), 0);
    const panel = await page.locator(".playlist-playback").boundingBox();
    const related = await page.getByRole("heading", { name: "Другие видео" }).boundingBox();
    assert.ok(related.y - panel.y - panel.height < 30);
    await page.setViewportSize({ width: 375, height: 740 });
    await page.reload();
    await rows.nth(2).waitFor();
    assert.equal(await queue.evaluate((node) => node.scrollHeight - node.clientHeight), 0);
    await page.setViewportSize({ width: 1440, height: 1100 });
    count = 12;
  });

  await check("UI-55", async () => {
    await open(watch);
    await button(page, "Сохранить").click();
    const dialog = page.getByRole("dialog", { name: "Сохранить в плейлист" });
    const first = dialog.getByRole("checkbox", { name: playlist.title });
    const other = dialog.getByRole("checkbox", { name: second.title });
    await first.and(page.locator("input:checked:enabled")).waitFor();
    await first.click();
    await other.click();
    await first.and(page.locator("input:enabled")).waitFor();
    await other.and(page.locator("input:enabled")).waitFor();
    await button(dialog, "Закрыть").click();
    assert.deepEqual(writes, []);
    assert.equal(csrfRequests, 0);
    await button(page, "Сохранить").click();
    await first.and(page.locator("input:checked:enabled")).waitFor();
    await first.uncheck();
    await other.and(page.locator("input:enabled")).waitFor();
    await other.check();
    const done = button(dialog, "Готово");
    const actions = page.locator(".watch-actions");
    await done.click();
    await dialog.getByRole("alert").waitFor();
    assert.deepEqual(writes, [[playlist.id, "DELETE"], [second.id, "PUT"]]);
    assert.equal(csrfRequests, 1);
    const actionBounds = await actions.boundingBox();
    await done.click();
    await dialog.waitFor({ state: "hidden" });
    const toast = page.getByRole("status").filter({ hasText: "Выбор плейлистов сохранён." });
    await toast.waitFor();
    assert.equal(await actions.getByText("Выбор плейлистов сохранён.", { exact: true }).count(), 0);
    assert.deepEqual(await actions.boundingBox(), actionBounds);
    assert.equal(await toast.evaluate((node) => getComputedStyle(node).position), "fixed");
    const shown = Date.now();
    await toast.waitFor({ state: "hidden", timeout: 3100 });
    assert.ok(Date.now() - shown >= 1800);

    assert.deepEqual(writes, [[playlist.id, "DELETE"], [second.id, "PUT"], [second.id, "PUT"]]);
    await button(page, "Сохранить").click();
    await first.and(page.locator("input:enabled")).waitFor();
    await other.and(page.locator("input:enabled")).waitFor();
    assert.equal(await first.isChecked(), false);
    assert.equal(await other.isChecked(), true);
    await done.click();
    await dialog.waitFor({ state: "hidden" });
    assert.equal(writes.length, 3);
    assert.equal(csrfRequests, 2);

    writeFailure = 404;
    await button(page, "Сохранить").click();
    await other.and(page.locator("input:checked:enabled")).waitFor();
    await other.uncheck();
    await first.check();
    await done.click();
    await dialog.getByRole("alert").waitFor();
    assert.deepEqual(writes.slice(3), [[second.id, "DELETE"]]);
    await other.check();
    await done.click();
    await dialog.waitFor({ state: "hidden" });
    assert.deepEqual(writes.slice(3), [[second.id, "DELETE"], [playlist.id, "PUT"]]);
    assert.deepEqual(memberships, new Set([playlist.id, second.id]));
  });

  await check("UI-58", async () => {
    for (const theme of ["light", "dark"]) {
      await selectTheme(theme);
      for (const width of [1440, 360]) {
        await page.setViewportSize({ width, height: 800 });
        await open("/moderation");
        await button(page, "Завершить рассмотрение").click();
        const dialog = page.getByRole("dialog");
        const select = dialog.getByRole("combobox");
        const actions = dialog.locator(".studio-dialog-actions");
        const fieldBox = await select.boundingBox();
        const actionsBox = await actions.boundingBox();
        assert.ok(actionsBox.y - fieldBox.y - fieldBox.height >= 10);
        assert.equal(await dialog.evaluate((node) => node.scrollWidth - node.clientWidth), 0);
        await button(dialog, "Отмена").click();
      }
    }
    await button(page, "Завершить рассмотрение").click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("combobox").selectOption("RESOLVE");
    await button(dialog, "Подтвердить").click();
    await dialog.waitFor({ state: "hidden" });
    assert.deepEqual(decision, { decision: "RESOLVE" });
  });

  await check("UI-59", async () => {
    await open(`/playlists/${playlist.id}`);
    for (const theme of ["light", "dark"]) {
      await selectTheme(theme);
      for (const width of [1280, 1920, 2560, 3440, 820, 740, 360]) {
        await page.setViewportSize({ width, height: 900 });
        await open(`/playlists/${playlist.id}`);
        const panel = page.locator(".playlist-info");
        await panel.locator(".thumbnail").waitFor();
        await page.locator(".playlist-item-thumbnail").first().waitFor();
        const layout = page.locator(".playlist-layout");
        const measure = () => layout.evaluate((node) => {
          const content = node.parentElement;
          const style = getComputedStyle(content);
          const available = content.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
          const contentCenter = content.getBoundingClientRect().x + parseFloat(style.paddingLeft) + available / 2;
          const bounds = node.getBoundingClientRect();
          const panel = node.querySelector(".playlist-info");
          const info = panel.getBoundingClientRect();
          const cover = panel.querySelector(".thumbnail").getBoundingClientRect();
          const list = node.querySelector(".playlist-videos").getBoundingClientRect();
          const preview = node.querySelector(".playlist-item-thumbnail .thumbnail").getBoundingClientRect();
          return { available, width: bounds.width, centerOffset: Math.abs(bounds.x + bounds.width / 2 - contentCenter),
            infoWidth: info.width, infoBottom: info.bottom, listTop: list.top, listWidth: list.width,
            coverRatio: cover.width / cover.height, previewWidth: preview.width, previewRatio: preview.width / preview.height,
            panelOverflow: panel.scrollWidth - panel.clientWidth, pageOverflow: document.documentElement.scrollWidth - innerWidth };
        });
        function assertGeometry(g) {
          const { available } = g;
          assert.ok(Math.abs(g.coverRatio - 16 / 9) < .02);
          assert.ok(Math.abs(g.previewRatio - 16 / 9) < .02);
          assert.equal(g.pageOverflow, 0);
          assert.equal(g.panelOverflow, 0);
          assert.ok(g.centerOffset < 4);
          if (available < 750) {
            assert.ok(g.listTop >= g.infoBottom, "stacked layout");
          } else {
            assert.ok(g.listTop < g.infoBottom && g.listWidth > g.infoWidth, "two-column layout");
            if (available >= 1000) {
              assert.ok(g.infoWidth / g.width >= .30 && g.infoWidth / g.width <= .35, "panel share");
              assert.ok(g.previewWidth >= 170 && g.previewWidth <= 385, "desktop preview size");
            }
          }
          if (available >= 1500) {
            assert.ok(g.width / available >= .79 && g.width / available <= .91,
              `playlist occupies ${g.width}px of ${available}px`);
            assert.ok(g.width <= 2600);
          }
          if (available >= 2100) assert.ok(g.previewWidth >= 300, "larger previews on wide screens");
        }
        const original = await measure();
        assertGeometry(original);
        if (width === 2560) {
          await button(page, "Навигация").click();
          const compact = await measure();
          assert.ok(Math.abs(compact.available - original.available) >= 100, "sidebar changes the workspace");
          assertGeometry(compact);
          await button(page, "Навигация").click();
        }
      }
    }
  });

  await check("UI-60", async () => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await open(watch);
    const thread = page.locator(".comment-thread");
    await thread.getByRole("button", { name: /Показать ответы/ }).click();
    const row = (id) => thread.locator(`[data-comment-id="${id}"]`);
    await row("first-reply").getByRole("link", { name: "@root_author" }).waitFor();
    await row("orphan").getByText("Адресат недоступен", { exact: true }).waitFor();
    assert.equal(await row("orphan").locator(".comment-text a").count(), 0);
    await row("first-reply").hover();
    await button(row("first-reply"), "Ответить").click();
    await thread.getByText("Ответ для @reply_author", { exact: true }).waitFor();
    await thread.getByRole("textbox", { name: "Текст ответа" }).fill("Новый ответ");
    await button(thread, "Отправить ответ").click();
    await row("new").getByRole("link", { name: "@reply_author" }).waitFor();
    await page.reload();
    await thread.getByRole("button", { name: /Показать ответы/ }).click();
    await row("new").getByRole("link", { name: "@reply_author" }).waitFor();
    await row("new").getByLabel("Действия комментария").click();
    await button(row("new"), "Редактировать").click();
    const editor = row("new").getByRole("textbox", { name: "Текст ответа" });
    assert.equal(await editor.inputValue(), "Новый ответ");
    await editor.fill("Исправленный ответ");
    await button(row("new"), "Сохранить").click();
    await row("new").getByText("Исправленный ответ", { exact: false }).waitFor();
    assert.equal(await row("new").getByRole("link", { name: "@reply_author" }).count(), 1);
    assert.equal(await page.locator(".comment-thread").count(), 1);
  });
  assert.deepEqual(pageErrors, []);
} finally {
  await page.close();
  await browser.close();
}
process.exitCode = Number(failures > 0);
