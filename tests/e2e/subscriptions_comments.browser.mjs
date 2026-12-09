// Run with the temporary --browser-state from subscriptions_comments.api.py.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { pathToFileURL } from "node:url";

const [statePath, screenshots] = process.argv.slice(2);
assert(statePath, "Pass the temporary browser state and an optional existing screenshot directory");
const { origin, credentials, videos, unrelated } = JSON.parse(await readFile(statePath, "utf8"));
const address = new URL(origin);
assert(["localhost", "127.0.0.1"].includes(address.hostname) && address.port && address.port !== "8080");
const modulePath = process.env.CLONETUBE_PLAYWRIGHT_MODULE;
const { chromium } = await import(modulePath ? pathToFileURL(modulePath).href : "playwright");
const browser = process.env.CLONETUBE_BROWSER_CDP
  ? await chromium.connectOverCDP(process.env.CLONETUBE_BROWSER_CDP)
  : await chromium.launch({
    channel: process.env.CLONETUBE_CHROMIUM_CHANNEL,
    executablePath: process.env.CLONETUBE_CHROMIUM,
  });

const viewer = await browser.newContext({ baseURL: origin, viewport: { width: 1440, height: 900 }, colorScheme: "light" });
const guest = await browser.newContext({ baseURL: origin, viewport: { width: 1440, height: 900 } });
const author = await browser.newContext({ baseURL: origin });
const page = await viewer.newPage();
const guestPage = await guest.newPage();
const errors = [];
for (const tab of [page, guestPage]) tab.on("pageerror", (error) => errors.push(error.message));

const prefix = "/api/v1";
const homeTitle = "Новое в подписках";
const channelName = credentials.owner.username;
const emptyChannelName = credentials.other.username;
const subscriptions = "/me/subscriptions";
const first = videos[0];
const watch = `/watch/${first.id}`;
const videoPath = `/videos/${first.id}`;
const comments = videoPath + "/comments";
const editedRoot = "Мой отредактированный комментарий";
const editedReply = "Мой отредактированный ответ";

const button = (container, name) => container.getByRole("button", { name, exact: true });
const heading = (container, name) => container.getByRole("heading", { name, exact: true });
const region = (container, name) => container.getByRole("region", { name, exact: true });
const responsePath = (url) => new URL(url).pathname;
const open = (tab, path) => tab.goto(path, { waitUntil: "domcontentloaded" });
const screenshot = (tab, name) => screenshots && tab.screenshot({ path: join(screenshots, name) });

async function action(tab, method, path, status, perform) {
  const wait = tab.waitForResponse((response) =>
    responsePath(response.url()) === prefix + path && response.request().method() === method);
  const [response] = await Promise.all([wait, perform()]);
  assert.equal(response.status(), status, `${method} ${path}`);
  return response;
}

async function api(context, path, { method = "GET", data, status = 200 } = {}) {
  const headers = {};
  if (method !== "GET") {
    const csrf = await context.request.get(prefix + "/auth/csrf");
    assert.equal(csrf.status(), 200);
    headers.Origin = origin;
    headers["X-CSRF-Token"] = (await csrf.json()).csrf_token;
  }
  const response = await context.request.fetch(prefix + path, { method, headers, data, maxRedirects: 0 });
  assert.equal(response.status(), status, `${method} ${path}`);
  return status === 204 ? undefined : response.json();
}

async function login() {
  await open(page, "/login");
  await page.locator('input[name="identifier"]').fill(credentials.viewer.username);
  await page.locator('input[name="password"]').fill(credentials.viewer.password);
  await action(page, "POST", "/auth/login", 200, () => button(page, "Войти").last().click());
  await page.waitForURL((url) => url.pathname === "/");
}

async function checkLayout(tab, expectedDark) {
  const layout = await tab.locator("body").evaluate((body) => {
    const channels = (color) => color.match(/\d+/g).slice(0, 3).map(Number).reduce((a, b) => a + b, 0);
    const style = getComputedStyle(body);
    return {
      fits: document.documentElement.scrollWidth <= window.innerWidth,
      dark: channels(style.color) > channels(style.backgroundColor),
    };
  });
  assert.equal(layout.fits, true);
  assert.equal(layout.dark, expectedDark);
}

async function assertScroll(track, direction) {
  for (let attempt = 0; attempt < 30; attempt += 1) {
    const position = await track.evaluate((element) => element.scrollLeft);
    if (direction === "forward" ? position > 20 : position <= 1) return;
    await delay(50);
  }
  assert.fail(`The carousel did not scroll ${direction}`);
}

async function checkHomeAndChannels() {
  const guestRequests = [];
  guestPage.on("request", (request) => guestRequests.push(responsePath(request.url())));
  await open(guestPage, "/");
  await guestPage.locator(".catalog-grid").getByRole("link", { name: unrelated.title }).waitFor();
  assert.equal(await heading(guestPage, homeTitle).count(), 0);
  assert(!guestRequests.includes(prefix + subscriptions + "/videos"));

  await login();
  const carousel = region(page, homeTitle);
  const track = carousel.getByRole("list", { name: homeTitle });
  await carousel.getByRole("link", { name: first.title, exact: true }).waitFor();
  assert.equal(await track.locator("li.catalog-item").count(), videos.length);
  assert.equal(await carousel.getByRole("link", { name: unrelated.title }).count(), 0);
  const regular = page.locator(".catalog-grid").getByRole("link", { name: unrelated.title });
  await regular.waitFor();
  assert((await carousel.boundingBox()).y < (await regular.boundingBox()).y);
  await checkLayout(page, false);
  await screenshot(page, "subscriptions-home-light.png");

  assert.equal(await button(carousel, "Следующие видео").count(), 0);
  assert.equal(await button(carousel, "Предыдущие видео").count(), 0);
  await track.press("ArrowRight");
  await assertScroll(track, "forward");
  await track.press("ArrowLeft");
  await assertScroll(track, "back");
  await track.hover();
  await page.mouse.wheel(0, 250);
  await assertScroll(track, "forward");

  await carousel.getByRole("link", { name: "Подписки", exact: true }).click();
  await page.waitForURL("**/subscriptions");
  const subscribed = page.getByRole("main").getByRole("list", { name: "Подписанные каналы" });
  await subscribed.getByRole("link", { name: channelName }).waitFor();
  await subscribed.getByRole("link", { name: emptyChannelName }).waitFor();
  assert.equal(await region(page, emptyChannelName).count(), 0);
  const channelGallery = region(page, channelName);
  await channelGallery.getByRole("link", { name: first.title, exact: true }).waitFor();
  assert.equal(await channelGallery.locator("li.catalog-item").count(), 8);
  assert.equal(await channelGallery.getByRole("link", { name: videos[8].title, exact: true }).count(), 0);
  await screenshot(page, "subscriptions-desktop-light.png");

  assert.equal(await channelGallery.getByRole("link", { name: "Все видео" }).count(), 0);
  await heading(channelGallery, channelName).getByRole("link", { name: channelName, exact: true }).click();
  await page.waitForURL(`**/channel/${channelName}`);
  await page.locator(".catalog-grid").getByRole("link", { name: videos[8].title, exact: true }).waitFor();
  await page.goBack();
  await channelGallery.getByRole("link", { name: first.title, exact: true }).waitFor();
  await page.goForward();
  await heading(page, channelName).waitFor();
  await page.goBack();
  await page.reload({ waitUntil: "domcontentloaded" });
  await channelGallery.getByRole("link", { name: first.title, exact: true }).waitFor();

  const mobile = await browser.newContext({
    baseURL: origin, viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true,
    deviceScaleFactor: 1, storageState: await viewer.storageState(), colorScheme: "dark",
  });
  try {
    const tab = await mobile.newPage();
    await open(tab, "/subscriptions");
    const gallery = region(tab, channelName);
    const mobileTrack = gallery.getByRole("list", { name: channelName });
    await mobileTrack.waitFor();
    await checkLayout(tab, true);
    await screenshot(tab, "subscriptions-mobile-dark.png");
    await mobileTrack.scrollIntoViewIfNeeded();
    const rect = await mobileTrack.boundingBox();
    assert(rect && rect.width > 150);
    const session = await mobile.newCDPSession(tab);
    const start = { x: Math.round(rect.x + rect.width * .78), y: Math.round(rect.y + rect.height * .45) };
    await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [start] });
    for (const distance of [25, 55, 85, 125, 165]) {
      await session.send("Input.dispatchTouchEvent", {
        type: "touchMove", touchPoints: [{ ...start, x: start.x - distance }],
      });
    }
    await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await assertScroll(mobileTrack, "forward");
    await tab.emulateMedia({ colorScheme: "light" });
    await checkLayout(tab, false);
    await screenshot(tab, "subscriptions-mobile-light.png");
  } finally {
    await mobile.close();
  }

  await channelGallery.getByRole("link", { name: first.title, exact: true }).click();
  await page.waitForURL(`**${watch}`);
  await heading(page, first.title).waitFor();
  console.log("Browser home, guest exclusion, public feed, channel carousel, empty channel, all videos, mouse/keyboard/touch, themes, mobile and history passed");
}

async function edit(row, inputLabel, path, text, original, { screenshotName } = {}) {
  const showForm = async () => {
    await row.getByLabel("Действия комментария").click();
    await button(row, "Редактировать").click();
    const input = row.getByRole("textbox", { name: inputLabel });
    assert.equal(await input.inputValue(), original);
    return input;
  };
  let input = await showForm();
  await input.fill("   ");
  assert.equal(await button(row, "Сохранить").isDisabled(), true);
  await input.fill("я".repeat(4_001));
  assert.equal(await button(row, "Сохранить").isDisabled(), true);
  await row.getByText("Допустимо до 4000 символов.").waitFor();
  await button(row, "Отмена").click();
  await row.getByText(original, { exact: true }).waitFor();

  input = await showForm();
  await input.fill(text);
  if (screenshotName) {
    await screenshot(page, screenshotName);
    // Inject a single upstream failure to verify feedback and preserve the draft.
    await page.route(`**${prefix}${path}`, (route) => route.fulfill({
      status: 503, json: { code: "UNAVAILABLE", message: "Контрольная ошибка QA" },
    }), { times: 1 });
    await action(page, "PATCH", path, 503, () => button(row, "Сохранить").click());
    await row.getByRole("alert").waitFor();
    assert.equal(await input.inputValue(), text);
  }
  await action(page, "PATCH", path, 200, () => button(row, "Сохранить").click());
  await row.getByText(text, { exact: true }).waitFor();
  await row.getByText("ред.", { exact: true }).waitFor();
}

function rootThread(text) {
  return page.locator(".comment-thread").filter({ has: page.getByText(text, { exact: true }) });
}

async function checkComments() {
  const initial = await api(guest, videoPath);
  const original = "Мой комментарий для браузерной приёмки";
  const own = await action(page, "POST", comments, 201, async () => {
    await page.getByRole("textbox", { name: "Текст комментария" }).fill(original);
    await button(page, "Оставить комментарий").click();
  });
  const ownId = (await own.json()).id;
  const root = `${comments}/${ownId}`;
  const replies = root + "/replies";
  await rootThread(original).waitFor();
  await edit(page.locator(".comment-thread").first().locator(".comment-row").first(), "Текст комментария", root, editedRoot, original,
    { screenshotName: "comments-edit-light.png" });
  const thread = rootThread(editedRoot);
  const ownReplyText = "Мой ответ для браузерной приёмки";
  await thread.locator(".comment-row").first().hover();
  await button(thread, "Ответить").click();
  const ownReply = await action(page, "POST", replies, 201, async () => {
    await thread.getByRole("textbox", { name: "Текст ответа" }).fill(ownReplyText);
    await button(thread, "Отправить ответ").click();
  });
  const ownReplyId = (await ownReply.json()).id;

  await api(author, "/auth/login", {
    method: "POST", data: { identifier: credentials.owner.username, password: credentials.owner.password },
  });
  const foreignText = "Ответ другого участника браузерной приёмки";
  await api(author, replies, { method: "POST", data: { content: foreignText, reply_to_id: ownReplyId }, status: 201 });
  await page.reload({ waitUntil: "domcontentloaded" });
  await thread.getByRole("button", { name: /^Показать ответы/ }).click();
  const foreignRow = thread.locator(".comment-row").filter({ hasText: foreignText });
  await foreignRow.waitFor();
  assert.equal(await foreignRow.getByLabel("Действия комментария").count(), 0);
  const answer = `${comments}/${ownReplyId}`;
  const row = thread.locator(`#comment-${ownReplyId}`);
  await edit(row, "Текст ответа", answer, editedReply, ownReplyText);
  await page.reload({ waitUntil: "domcontentloaded" });
  await thread.getByRole("button", { name: /^Показать ответы/ }).click();
  await thread.getByText(editedReply, { exact: true }).waitFor();
  assert.equal(await thread.getByText("ред.", { exact: true }).count(), 2);
  assert.equal((await api(guest, videoPath)).comment_count, initial.comment_count + 3);
  await thread.getByRole("button", { name: "Скрыть ответы (2 ответа)", exact: true }).waitFor();

  const editedRow = thread.locator(".comment-row").filter({ hasText: editedReply });
  await editedRow.getByLabel("Действия комментария").click();
  await action(page, "DELETE", answer, 200, () => button(editedRow, "Удалить").click());
  const tombstone = thread.locator(".comment-row").filter({ hasText: "Комментарий удалён" });
  await tombstone.waitFor();
  assert.equal(await tombstone.getByLabel("Действия комментария").count(), 0);
  await thread.getByRole("button", { name: "Скрыть ответы (1 ответ)", exact: true }).waitFor();
  assert.equal((await api(guest, videoPath)).comment_count, initial.comment_count + 2);

  const rootRow = thread.locator(".comment-row").first();
  await rootRow.getByLabel("Действия комментария").click();
  await action(page, "DELETE", root, 200, () => button(rootRow, "Удалить").click());
  const retainedThread = page.locator(`.comment-thread:has(> #comment-${ownId})`);
  await retainedThread.locator(`#comment-${ownId}`).getByText("Комментарий удалён").waitFor();
  await retainedThread.getByText(foreignText, { exact: false }).waitFor();
  const after = initial.comment_count + 1;
  await page.getByRole("heading", { name: new RegExp(`^${after} `) }).waitFor();
  assert.equal((await api(guest, videoPath)).comment_count, after);
  const remaining = (await api(guest, replies)).items;
  assert.equal(remaining.length, 2);
  assert.equal(remaining[1].content, foreignText);
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.getByText("Другая видимая ветка QA", { exact: true }).waitFor();
  await retainedThread.getByRole("button", { name: /^Показать ответы/ }).click();
  await retainedThread.getByText(foreignText, { exact: false }).waitFor();
  console.log("Browser root and reply edit, validation, cancel, HTTP error recovery, edited badge, author-only action, tombstones and counters passed");
}

async function checkPlaylistRegression() {
  await page.locator(".watch-actions").getByRole("button", { name: "Сохранить", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Сохранить в плейлист" });
  await button(dialog, "Создать плейлист").click();
  const create = page.getByRole("dialog", { name: "Новый плейлист" });
  const name = `Проверка плейлиста QA ${Date.now().toString(36)}`;
  await create.getByLabel("Название").fill(name);
  const response = await action(page, "POST", "/playlists", 201, () => button(create, "Создать").click());
  const playlist = await response.json();
  await dialog.getByText("Видео добавлено в новый плейлист.").waitFor();
  assert.equal(await dialog.getByRole("checkbox", { name }).isChecked(), true);
  assert.deepEqual((await api(viewer, `/playlists/${playlist.id}/items`)).items.map((item) => item.id), [first.id]);
  console.log("Browser playlist creation and saving the watched video passed against the real API");
}

async function checkRefreshAndFailure() {
  // The preceding scripted mutations consume the shared Nginx CSRF burst.
  // Its normal refill rate is one request per two seconds.
  await delay(6_100);
  await open(page, `/channel/${channelName}`);
  await action(page, "DELETE", `/channels/${channelName}/subscription`, 200, () => button(page, "Отписаться").click());
  const refreshed = await action(page, "GET", subscriptions + "/videos", 200, () => open(page, "/"));
  assert.deepEqual((await refreshed.json()).items, []);
  await page.locator(".catalog-grid").getByRole("link", { name: unrelated.title }).waitFor();
  assert.equal(await heading(page, homeTitle).count(), 0);

  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  await page.route((url) => url.pathname === prefix + subscriptions, async (route) => {
    await gate;
    await route.fulfill({ status: 503, json: { code: "UNAVAILABLE", message: "Контрольная ошибка списка QA" } });
  }, { times: 1 });
  await open(page, "/subscriptions");
  try {
    await page.getByText("Загружаем подписки…", { exact: true }).waitFor();
  } finally {
    release();
  }
  await page.getByRole("alert").waitFor();
  await action(page, "GET", subscriptions, 200, () => button(page, "Повторить").click());
  const subscribed = page.getByRole("list", { name: "Подписанные каналы" });
  await subscribed.getByRole("link", { name: emptyChannelName }).waitFor();
  assert.equal(await subscribed.getByRole("link", { name: channelName }).count(), 0);
  await open(page, `/channel/${emptyChannelName}`);
  await button(page, "Отписаться").click();
  await button(page, "Подписаться").waitFor();
  await open(page, "/subscriptions");
  await heading(page, "У вас пока нет подписок").waitFor();
  console.log("Browser refresh after unsubscribe, optional carousel, recoverable list failure and empty state passed");
}

try {
  await checkHomeAndChannels();
  await checkComments();
  await checkPlaylistRegression();
  await checkRefreshAndFailure();
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
