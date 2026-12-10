// Run against the isolated PostgreSQL/MinIO installation seeded by the HTTP acceptance script.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const [statePath, screenshots] = process.argv.slice(2);
assert(statePath, "Pass the temporary browser-state.json and an optional screenshot directory");
const { origin, credential, videos: [first, second] } = JSON.parse(await readFile(statePath, "utf8"));
const address = new URL(origin);
assert(["localhost", "127.0.0.1"].includes(address.hostname) && address.port && address.port !== "8080");
const module = process.env.CLONETUBE_PLAYWRIGHT_MODULE;
const { chromium } = await import(module ? pathToFileURL(module).href : "playwright");
const browser = process.env.CLONETUBE_BROWSER_CDP
  ? await chromium.connectOverCDP(process.env.CLONETUBE_BROWSER_CDP)
  : await chromium.launch({
    channel: process.env.CLONETUBE_CHROMIUM_CHANNEL,
    executablePath: process.env.CLONETUBE_CHROMIUM,
    args: ["--autoplay-policy=no-user-gesture-required"],
  });

const owner = await browser.newPage({ viewport: { width: 1440, height: 900 }, colorScheme: "light" });
const guest = await browser.newPage({ viewport: { width: 1440, height: 900 }, colorScheme: "light" });
const marker = Date.now().toString(36);
const title = `Список браузерной приёмки ${marker}`;
const renamed = "Плейлист после правки";
const privateTitle = `Личный список браузерной приёмки ${marker}`;
const errors = [];
for (const page of [owner, guest]) page.on("pageerror", (error) => errors.push(error.message));

const watch = (video) => `/watch/${video.id}`;
const button = (container, name) => container.getByRole("button", { name, exact: true });
const dialog = (page, name) => page.getByRole("dialog", { name, exact: true });
const heading = (page, name) => page.getByRole("heading", { name, exact: true });
const open = (page, path) => page.goto(origin + path, { waitUntil: "domcontentloaded" });
const screenshot = (page, name) => screenshots && page.screenshot({ path: join(screenshots, name) });

async function action(page, method, path, status, perform) {
  const response = page.waitForResponse((event) =>
    event.request().method() === method && new URL(event.url()).pathname === "/api/v1" + path);
  const [result] = await Promise.all([response, perform()]);
  assert.equal(result.status(), status, `${method} ${path}`);
  return result;
}

async function fillForm(form, name, visibility, description) {
  await form.getByLabel("Название").fill(name);
  await form.getByLabel("Описание").fill(description);
  await form.getByLabel("Видимость").selectOption(visibility);
}

function member(container, name) {
  return container.getByRole("checkbox", { name, exact: true });
}

async function assertOrder(page, names) {
  await page.waitForFunction((expected) => {
    const rows = [...document.querySelectorAll(".playlist-item-title")];
    return JSON.stringify(rows.map((row) => row.textContent.trim())) === JSON.stringify(expected);
  }, names);
}

async function loseWriteResponse(page, path, playlistPath) {
  const writeUrl = origin + "/api/v1" + path;
  const readUrl = (url) => url.origin === origin && url.pathname === "/api/v1" + playlistPath + "/items";
  const result = { status: 0, requests: 0, failReads: true };
  const write = async (route) => {
    result.requests += 1;
    result.status = (await route.fetch()).status();
    await route.fulfill({ status: 503, body: "" });
  };
  const read = async (route) => {
    if (result.failReads) await route.fulfill({ status: 503, body: "" });
    else await route.continue();
  };
  await page.route(writeUrl, write);
  await page.route(readUrl, read);
  return {
    result,
    stop: () => Promise.all([page.unroute(writeUrl, write), page.unroute(readUrl, read)]),
  };
}

async function waitForReconciliation(container) {
  await container.getByRole("alert").filter({ hasText: "Не удалось сверить плейлист" }).waitFor();
  return button(container, "Обновить список");
}

async function videoPlaying(page, video) {
  await heading(page, video.title).waitFor();
  const manual = button(page, "Воспроизвести видео");
  if (await manual.isVisible()) await manual.click();
  await page.waitForFunction(() => document.querySelector("video")?.currentTime > 0.12);
}

async function mutationHeaders() {
  const cookies = await owner.context().cookies(origin);
  const token = cookies.find((cookie) => cookie.name === "yc_csrf");
  assert.ok(token, "The last UI mutation has issued a CSRF cookie");
  return { Origin: origin, "X-CSRF-Token": token.value };
}

async function changeVideoVisibility(video, visibility) {
  const response = await owner.request.patch(`${origin}/api/v1/me/videos/${video.id}`, {
    headers: await mutationHeaders(),
    data: { visibility },
  });
  assert.equal(response.status(), 200);
}

try {
  await open(owner, watch(first));
  await owner.getByRole("link", { name: "Войти, чтобы сохранить видео" }).click();
  assert.ok(new URL(owner.url()).searchParams.get("next")?.includes(watch(first)));
  await owner.locator('input[name="identifier"]').fill(credential.username);
  await owner.locator('input[name="password"]').fill(credential.password);
  await action(owner, "POST", "/auth/login", 200, () => button(owner, "Войти").last().click());
  await owner.waitForURL((url) => url.pathname === watch(first));
  await button(owner, "Сохранить").click();
  const save = dialog(owner, "Сохранить в плейлист");
  await button(save, "Создать плейлист").click();
  const create = dialog(owner, "Новый плейлист");
  await fillForm(create, title, "PUBLIC", "Публичное описание");
  const created = await action(owner, "POST", "/playlists", 201, () => button(create, "Создать").click());
  const { id } = await created.json();
  const api = `/playlists/${id}`;
  await save.getByText("Видео добавлено в новый плейлист.", { exact: true }).waitFor();
  assert.equal(await member(save, title).isChecked(), true);
  await screenshot(owner, "playlist-save.png");
  await member(save, title).uncheck();
  await action(owner, "DELETE", `${api}/items/${first.id}`, 204, () => button(save, "Готово").click());
  await save.waitFor({ state: "hidden" });
  await button(owner, "Сохранить").click();
  await member(save, title).check();
  await action(owner, "PUT", `${api}/items/${first.id}`, 204, () => button(save, "Готово").click());
  await save.waitFor({ state: "hidden" });

  await open(owner, watch(second));
  await button(owner, "Сохранить").click();
  await member(save, title).check();
  await action(owner, "PUT", `${api}/items/${second.id}`, 204, () => button(save, "Готово").click());
  await save.waitFor({ state: "hidden" });
  assert.equal(await button(owner, "Сохранить").evaluate((element) => element === document.activeElement), true);

  await owner.locator('nav a[href="/playlists"]').click();
  const publicCard = owner.getByRole("link").filter({ has: heading(owner, title) });
  await publicCard.getByText("2 видео", { exact: true }).waitFor();
  const href = await publicCard.getAttribute("href");
  assert.ok(href.startsWith(api));
  await button(owner, "Создать плейлист").click();
  await fillForm(create, privateTitle, "PRIVATE", "Личное описание");
  const privateCreated = await action(owner, "POST", "/playlists", 201, () => button(create, "Создать").click());
  const ownPrivate = await privateCreated.json();
  const privateCard = owner.getByRole("link").filter({ has: heading(owner, privateTitle) });
  await privateCard.getByText("0 видео", { exact: true }).waitFor();
  assert.equal(await privateCard.locator("img").count(), 0);
  await publicCard.click();

  await assertOrder(owner, [first.title, second.title]);
  const details = owner.getByRole("region", { name: "Сведения о плейлисте" });
  await details.getByRole("link", { name: credential.username, exact: true }).waitFor();
  assert.deepEqual(await owner.locator(".playlist-item .duration").allTextContents(), ["0:04", "0:04"]);
  const handle = button(owner, `Изменить порядок: ${second.title}`);
  await handle.press("Space");
  await handle.press("ArrowUp");
  await action(owner, "PUT", `${api}/items/${second.id}/position`, 204, () => handle.press("Space"));
  await assertOrder(owner, [second.title, first.title]);
  assert.equal(await owner.getByText("Порядок сохранён", { exact: false }).count(), 0);
  await owner.reload();
  await assertOrder(owner, [second.title, first.title]);
  {
    const firstHandle = button(owner, `Изменить порядок: ${first.title}`);
    const path = `${api}/items/${first.id}/position`;
    const network = await loseWriteResponse(owner, path, api);
    await firstHandle.press("Space");
    await firstHandle.press("ArrowUp");
    await action(owner, "PUT", path, 503, () => firstHandle.press("Space"));
    const retry = await waitForReconciliation(owner);
    assert.equal(network.result.status, 204);
    await assertOrder(owner, [second.title, first.title]);
    assert.equal(await firstHandle.isDisabled(), true);
    assert.equal(await button(owner, "Добавить видео").isDisabled(), true);
    await firstHandle.press("Space");
    await firstHandle.press("ArrowUp");
    await firstHandle.press("Space");
    assert.equal(network.result.requests, 1);
    await action(owner, "GET", `${api}/items`, 503, () => retry.click());
    await waitForReconciliation(owner);
    assert.equal(await firstHandle.isDisabled(), true);
    network.result.failReads = false;
    await action(owner, "GET", `${api}/items`, 200, () => retry.click());
    await assertOrder(owner, [first.title, second.title]);
    await network.stop();
    await handle.press("Space");
    await handle.press("ArrowUp");
    await action(owner, "PUT", `${api}/items/${second.id}/position`, 204, () => handle.press("Space"));
    await assertOrder(owner, [second.title, first.title]);
    console.log("PASS lost reorder response and failed refresh block writes until successful reconciliation");
  }
  {
    const privatePath = `/playlists/${ownPrivate.id}`;
    await open(owner, privatePath);
    await button(owner, "Добавить видео").click();
    const add = dialog(owner, "Добавить видео");
    const firstCandidate = button(add, `Добавить: ${first.title}`);
    await action(owner, "PUT", `${privatePath}/items/${first.id}`, 204, () => firstCandidate.click());
    await button(add, `Добавлено: ${first.title}`).waitFor();
    const secondCandidate = button(add, `Добавить: ${second.title}`);
    const path = `${privatePath}/items/${second.id}`;
    const network = await loseWriteResponse(owner, path, privatePath);
    await action(owner, "PUT", path, 503, () => secondCandidate.click());
    const retry = await waitForReconciliation(add);
    assert.equal(network.result.status, 204);
    assert.equal(await button(add, `Добавлено: ${first.title}`).isDisabled(), true);
    assert.equal(await secondCandidate.isDisabled(), true);
    await secondCandidate.press("Enter");
    assert.equal(network.result.requests, 1);
    network.result.failReads = false;
    await action(owner, "GET", `${privatePath}/items`, 200, () => retry.click());
    await button(add, `Добавлено: ${second.title}`).waitFor();
    await network.stop();
    await button(add, "Закрыть").click();
    await assertOrder(owner, [first.title, second.title]);
    for (const video of [first, second]) {
      await action(owner, "DELETE", `${privatePath}/items/${video.id}`, 204,
        () => button(owner, `Убрать из плейлиста: ${video.title}`).click());
    }
    await assertOrder(owner, []);
    await open(owner, href);
    await assertOrder(owner, [second.title, first.title]);
    console.log("PASS uncertain sequential addition retains prior success and reconciles without duplicate writes");
  }
  const geometry = (page) => page.evaluate(() => {
    const info = document.querySelector(".playlist-info").getBoundingClientRect();
    const list = document.querySelector(".playlist-videos").getBoundingClientRect();
    const styles = getComputedStyle(document.body);
    const brightness = (color) => color.match(/\d+/g).slice(0, 3).map(Number).reduce((a, b) => a + b);
    return {
      beside: info.right <= list.left, stacked: info.bottom <= list.top,
      fits: document.documentElement.scrollWidth <= innerWidth,
      dark: brightness(styles.backgroundColor) < brightness(styles.color),
    };
  });
  assert.deepEqual(await geometry(owner), { beside: true, stacked: false, fits: true, dark: false });
  await screenshot(owner, "playlist-desktop-light.png");

  const channel = `/channel/${credential.username}`;
  await open(guest, channel);
  await guest.getByRole("navigation", { name: "Разделы канала" }).getByRole("link", { name: "Плейлисты" }).click();
  await heading(guest, title).waitFor();
  assert.equal(await heading(guest, privateTitle).count(), 0);
  await guest.goBack();
  assert.equal(new URL(guest.url()).search, "");
  await guest.goForward();
  await heading(guest, title).waitFor();
  await open(guest, `/playlists/${ownPrivate.id}`);
  await heading(guest, "Плейлист недоступен").waitFor();
  await open(guest, href);
  await assertOrder(guest, [second.title, first.title]);
  assert.equal(await button(guest, "Редактировать").count(), 0);

  await open(guest, "/settings");
  await guest.getByLabel("Автоматический переход к следующему видео", { exact: true }).check();
  await open(guest, href);
  await guest.getByRole("link", { name: "Воспроизвести", exact: true }).click();
  await guest.waitForURL((url) => url.pathname === watch(second));
  await videoPlaying(guest, second);
  const segment = guest.waitForResponse((response) =>
    new URL(response.url()).pathname.startsWith(`/api/v1/videos/${first.id}/hls/`) &&
    response.url().endsWith(".ts"));
  await guest.waitForURL((url) => url.pathname === watch(first), { timeout: 15000 });
  assert.equal((await segment).status(), 200);
  await videoPlaying(guest, first);
  const player = guest.getByRole("region", { name: "Видеоплеер" });
  const queue = guest.getByRole("region", { name: "Очередь плейлиста" });
  const queueRows = queue.getByRole("listitem");
  await queue.getByText("2 из 2", { exact: true }).waitFor();
  await player.locator("video").evaluate((media) => media.pause());
  assert.deepEqual(await queueRows.locator(".playlist-playback-title").allTextContents(), [second.title, first.title]);
  assert.deepEqual(await queueRows.locator(".playlist-playback-number").allTextContents(), ["1", "2"]);
  assert.equal(await queueRows.locator("img").count(), 2);
  assert.equal(await queueRows.locator(".playlist-playback-author").count(), 2);
  assert.equal(await queueRows.locator(".duration").count(), 2);
  assert.equal(await queue.locator("button[aria-current='true']").locator(".playlist-playback-title").textContent(), first.title);
  assert.equal(await queue.locator("button[aria-current='true'] .playlist-playback-indicator").count(), 0);
  assert.equal(new URL(await queue.getByRole("link", { name: "Открыть плейлист" })
    .evaluate((element) => element.href)).pathname, new URL(href, origin).pathname);
  const [desktopPlayer, desktopQueue] = await Promise.all([player.boundingBox(), queue.boundingBox()]);
  assert.ok(desktopQueue.x > desktopPlayer.x + desktopPlayer.width);
  const related = await guest.locator(".watch-related").boundingBox();
  assert.ok(related.y - desktopQueue.y - desktopQueue.height < 20);
  assert.ok(related.y >= desktopQueue.y + desktopQueue.height);
  await screenshot(guest, "watch-queue-desktop.png");
  await guest.setViewportSize({ width: 390, height: 844 });
  const [mobilePlayer, mobileQueue] = await Promise.all([player.boundingBox(), queue.boundingBox()]);
  assert.ok(mobileQueue.y >= mobilePlayer.y + mobilePlayer.height);
  assert.ok(mobileQueue.x + mobileQueue.width <= 390);
  await screenshot(guest, "watch-queue-mobile.png");
  await guest.setViewportSize({ width: 1440, height: 900 });
  assert.equal(await button(queue, "Предыдущее").count(), 0);
  assert.equal(await button(queue, "Следующее").count(), 0);
  assert.equal(await button(player, "Следующее").isDisabled(), true);
  await button(player, "Предыдущее").press("Enter");
  await guest.waitForURL((url) => url.pathname === watch(second));
  await queue.getByText("1 из 2", { exact: true }).waitFor();
  assert.equal(await button(player, "Предыдущее").isDisabled(), true);
  await player.hover();
  await button(player, "Следующее").click();
  await guest.waitForURL((url) => url.pathname === watch(first));
  await queue.getByText("2 из 2", { exact: true }).waitFor();
  await queueRows.nth(0).getByRole("button").click();
  await guest.waitForURL((url) => url.pathname === watch(second) && url.searchParams.get("playlist"));
  await queue.getByText("1 из 2", { exact: true }).waitFor();
  await guest.reload();
  await queue.getByText("1 из 2", { exact: true }).waitFor();
  await guest.goBack();
  await queue.getByText("2 из 2", { exact: true }).waitFor();
  await guest.goForward();
  await queue.getByText("1 из 2", { exact: true }).waitFor();
  await queueRows.nth(1).getByRole("button").click();
  await queue.getByText("2 из 2", { exact: true }).waitFor();
  console.log("PASS guest login return, dialogs, membership, library, channel history, keyboard order, F5 and real sequential HLS");

  await changeVideoVisibility(second, "PRIVATE");
  const staleRowRefresh = guest.waitForResponse((response) =>
    response.request().method() === "GET" && new URL(response.url()).pathname === `/api/v1${api}/items`);
  await queueRows.nth(0).getByRole("button").click();
  assert.equal((await staleRowRefresh).status(), 200);
  await queue.getByText("1 из 1", { exact: true }).waitFor();
  assert.equal(new URL(guest.url()).pathname, watch(first));
  assert.equal(await queue.getByText(second.title, { exact: true }).count(), 0);
  assert.equal(await queue.locator(`img[src*="${second.id}"]`).count(), 0);
  await open(guest, href);
  await assertOrder(guest, [first.title]);
  const info = guest.getByRole("region", { name: "Сведения о плейлисте" });
  await info.getByText("1 видео", { exact: true }).waitFor();
  assert.equal(await info.locator("img").getAttribute("src"), `/api/v1/videos/${first.id}/thumbnail.jpg`);
  assert.equal(await guest.locator(`a[href*="${second.id}"],img[src*="${second.id}"]`).count(), 0);
  assert.equal(await guest.getByText(second.title, { exact: true }).count(), 0);
  assert.deepEqual(await guest.locator(".playlist-item-number").allTextContents(), ["1"]);
  await open(guest, `${channel}?tab=playlists`);
  const filteredCard = guest.getByRole("link").filter({ has: heading(guest, title) });
  await filteredCard.getByText("1 видео", { exact: true }).waitFor();
  assert.equal(await filteredCard.locator("img").getAttribute("src"), `/api/v1/videos/${first.id}/thumbnail.jpg`);
  await changeVideoVisibility(second, "PUBLIC");

  await button(owner, "Редактировать").click();
  const edit = dialog(owner, "Редактировать плейлист");
  await fillForm(edit, renamed, "PRIVATE", "Изменённое описание");
  await action(owner, "PATCH", api, 200, () => button(edit, "Сохранить").click());
  await heading(owner, renamed).waitFor();
  await owner.getByText("Изменённое описание", { exact: true }).waitFor();
  await open(guest, href);
  await heading(guest, "Плейлист недоступен").waitFor();

  await owner.setViewportSize({ width: 360, height: 800 });
  for (const scheme of ["light", "dark"]) {
    await owner.emulateMedia({ colorScheme: scheme });
    assert.deepEqual(await geometry(owner), { beside: false, stacked: true, fits: true, dark: scheme === "dark" });
    await screenshot(owner, `playlist-mobile-${scheme}.png`);
  }

  await action(owner, "DELETE", `${api}/items/${second.id}`, 204,
    () => button(owner, `Убрать из плейлиста: ${second.title}`).click());
  await assertOrder(owner, [first.title]);
  await button(owner, "Удалить плейлист").click();
  const remove = dialog(owner, "Удалить плейлист?");
  assert.equal(await button(remove, "Отмена").evaluate((element) => element === document.activeElement), true);
  await screenshot(owner, "playlist-delete-confirmation.png");
  await button(remove, "Отмена").press("Enter");
  await heading(owner, renamed).waitFor();
  await button(owner, "Удалить плейлист").click();
  await action(owner, "DELETE", api, 204, () => button(remove, "Удалить плейлист").click());
  await owner.waitForURL((url) => url.pathname === "/playlists");
  await open(owner, watch(first));
  await heading(owner, first.title).waitFor();
  console.log("PASS filtered thumbnail/count, editor, private view denial, mobile themes, removal, deletion and preserved video");
  await button(owner, "Сохранить").click();
  const privateMember = member(save, privateTitle);
  await privateMember.and(owner.locator(":enabled")).waitFor();
  assert.equal(await privateMember.isChecked(), false);
  assert.equal((await owner.request.delete(`${origin}/api/v1/playlists/${ownPrivate.id}`, {
    headers: await mutationHeaders(),
  })).status(), 204);
  await privateMember.check();
  await action(owner, "PUT", `/playlists/${ownPrivate.id}/items/${first.id}`, 404, () => button(save, "Готово").click());
  await save.getByRole("alert").waitFor();
  assert.equal(await privateMember.isChecked(), true);
  await privateMember.uncheck();
  await button(save, "Готово").click();
  await save.waitFor({ state: "hidden" });
  assert.deepEqual(errors, []);
  console.log("PASS stale membership keeps the dialog open until the user clears the failed choice");
} finally {
  await guest.close();
  await owner.close();
  await browser.close();
}
