// Run against a disposable Compose installation with its own database and media worker.
// Pass a synthetic MP4 of at least 7 seconds and at least two supported HLS levels.
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { mkdir, readFile } from "node:fs/promises";
import { join } from "node:path";

const { CLONETUBE_E2E_ORIGIN: origin, CLONETUBE_E2E_FIXTURE: fixture,
  CLONETUBE_E2E_SCREENSHOTS: screenshots } = process.env;
assert(origin && fixture, "Set CLONETUBE_E2E_ORIGIN and CLONETUBE_E2E_FIXTURE");
const { chromium } = await import(process.env.CLONETUBE_PLAYWRIGHT_MODULE ?? "playwright");
const browser = await chromium.launch({ executablePath: process.env.CLONETUBE_CHROMIUM });
const prefix = "/api/v1";
const tag = randomBytes(5).toString("hex");
const username = `review_${tag}`;
const password = randomBytes(20).toString("hex");
const mainTitle = `Студийный свет ${tag}`;
const uploadTitle = `Новая съёмка ${tag}`;
const widths = [360, 390, 768, 1024, 1440, 1920, 2560, 3440];
const csrfTokens = new WeakMap();

async function api(context, path, { method = "GET", data, status = 200 } = {}) {
  const headers = {};
  if (method !== "GET") {
    if (!csrfTokens.has(context)) {
      const csrf = await context.request.get(prefix + "/auth/csrf");
      assert.equal(csrf.status(), 200, "Issue CSRF token for the authenticated fixture context");
      csrfTokens.set(context, (await csrf.json()).csrf_token);
    }
    headers.Origin = origin;
    headers["X-CSRF-Token"] = csrfTokens.get(context);
    if (Buffer.isBuffer(data)) headers["Content-Type"] = "application/octet-stream";
  }
  const response = await context.request.fetch(prefix + path, { method, headers, data });
  assert.equal(response.status(), status, `${method} ${path}`);
  return response;
}

async function upload(context, content, title, description, visibility) {
  const card = await (await api(context, "/me/videos", {
    method: "POST", data: { title, description, visibility }, status: 201,
  })).json();
  assert.equal(card.status, "UPLOADING");
  const enqueued = await (await api(context, `/me/videos/${card.id}/source`, {
    method: "PUT", data: content, status: 202,
  })).json();
  assert.equal(enqueued.status, "QUEUED");
  return card.id;
}

async function ready(context, ids) {
  const remaining = new Set(ids);
  const deadline = Date.now() + 180_000;
  while (remaining.size && Date.now() < deadline) {
    for (const id of remaining) {
      const video = await (await api(context, `/me/videos/${id}`)).json();
      assert(video.status !== "FAILED", `Synthetic video failed: ${video.failure_code}`);
      if (video.status === "READY") remaining.delete(id);
    }
    if (remaining.size) await new Promise((resolve) => setTimeout(resolve, 1500));
  }
  assert.equal(remaining.size, 0, "Synthetic videos did not reach READY");
}

async function expectPlayback(page) {
  const video = page.locator("video");
  await video.waitFor();
  await page.waitForFunction(() => document.querySelector("video")?.readyState >= 2);
  await video.evaluate((media) => {
    media.muted = true;
    return media.play();
  });
  await page.waitForFunction(() => document.querySelector("video")?.currentTime > 0.4);
}

async function dropFile(page, picker, filename, bytes) {
  const transfer = await page.evaluateHandle(({ name, content }) => {
    const dataTransfer = new DataTransfer();
    const view = Uint8Array.from(atob(content), (character) => character.charCodeAt(0));
    dataTransfer.items.add(new File([view], name, { type: "video/mp4" }));
    return dataTransfer;
  }, { name: filename, content: bytes.toString("base64") });
  try {
    const dispatch = (type) => picker.evaluate((element, { type, dataTransfer }) =>
      element.dispatchEvent(new DragEvent(type, { dataTransfer, bubbles: true, cancelable: true })),
    { type, dataTransfer: transfer });
    assert.equal(await dispatch("dragover"), false, "Dragover must be accepted");
    await picker.and(page.locator(".file-picker-dragging")).waitFor();
    assert.equal(await dispatch("drop"), false, "Drop must suppress browser navigation");
    assert.equal(await picker.and(page.locator(".file-picker-dragging")).count(), 0);
  } finally {
    await transfer.dispose();
  }
}

async function checkTransferColor(page, dialog, state, token) {
  const progress = dialog.locator(`.transfer[data-transfer="${state}"] progress`);
  await progress.waitFor();
  for (const colorScheme of ["light", "dark"]) {
    await page.emulateMedia({ colorScheme });
    const colors = await progress.evaluate((element, token) => ({
      actual: getComputedStyle(element).getPropertyValue("--transfer-color").trim(),
      expected: getComputedStyle(element).getPropertyValue(token).trim(),
      accent: getComputedStyle(element).accentColor,
    }), token);
    assert.ok(colors.expected);
    assert.equal(colors.actual, colors.expected, `${colorScheme}: ${state}`);
    const channels = colors.expected.slice(1).match(/../g).map((hex) => parseInt(hex, 16));
    const rgb = channels.length === 1 ? Array(3).fill(channels[0]) : channels;
    assert.equal(colors.accent, `rgb(${rgb.join(", ")})`);
  }
}

async function captureAndCheck(page, screen, theme) {
  for (const width of widths) {
    await page.setViewportSize({ width, height: 920 });
    await page.locator("main").waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      `${screen}, ${theme}, ${width}px: horizontal overflow`);
  }
  if (screenshots) {
    for (const width of [390, 1440]) {
      await page.setViewportSize({ width, height: 920 });
      await page.screenshot({ path: join(screenshots, `${screen}-${theme}-${width}.png`) });
    }
  }
}

async function checkTheme(page, theme) {
  const { foreground, background } = await page.locator("body").evaluate((body) => {
    const { color, backgroundColor } = getComputedStyle(body);
    const luminance = (value) => value.match(/\d+/g).slice(0, 3).map((component) => {
      const channel = Number(component) / 255;
      return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
    }).reduce((sum, channel, index) => sum + channel * [0.2126, 0.7152, 0.0722][index], 0);
    return { foreground: luminance(color), background: luminance(backgroundColor) };
  });
  assert.equal(background < foreground, theme === "dark");
  assert((Math.max(foreground, background) + 0.05) / (Math.min(foreground, background) + 0.05) >= 4.5);
}

const errors = [];
try {
  if (screenshots) await mkdir(screenshots, { recursive: true });
  const owner = await browser.newContext({ baseURL: origin });
  const page = await owner.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/studio?upload=1");
  await page.waitForURL(/\/login\?next=/);
  await page.getByRole("link", { name: "Создать аккаунт" }).click();
  await page.waitForURL(/\/register\?next=/);
  const name = page.locator('input[name="username"]');
  const email = page.locator('input[name="email"]');
  const pass = page.locator('input[name="password"]');
  await name.fill("!");
  await email.fill("broken");
  await pass.fill("short");
  for (const field of [name, email, pass]) {
    assert.equal(await field.getAttribute("aria-invalid"), "true");
  }
  await name.fill(username);
  await email.fill(`${username}@example.test`);
  await pass.fill(password);
  const loggedIn = page.waitForResponse((response) => response.url().endsWith("/auth/login") && response.ok());
  await page.locator('main form button[type="submit"]').click();
  await loggedIn;
  await api(owner, "/me");
  await page.waitForURL("**/studio?upload=1");
  await page.getByRole("dialog").getByRole("button", { name: "Закрыть" }).click();
  await page.waitForURL("**/studio");
  console.log("UI registration, live validation, login and resumed upload intent passed");

  const content = await readFile(fixture);
  const smallContent = process.env.CLONETUBE_E2E_SMALL_FIXTURE
    ? await readFile(process.env.CLONETUBE_E2E_SMALL_FIXTURE) : content;
  const publicId = await upload(owner, content, mainTitle, "Синтетические материалы для проверки интерфейса.", "PUBLIC");
  const privateId = await upload(owner, smallContent, `Личное видео ${tag}`, "", "PRIVATE");
  const publicTitles = [
    "Контраст и цвет",
    "Вертикальная композиция",
    "Длинное название синтетического тестового выпуска для проверки переноса текста и выравнивания соседних карточек",
    "Один кадр",
    "Переходы в движении",
  ];
  const publicIds = [publicId];
  for (const [index, title] of publicTitles.entries()) {
    publicIds.push(await upload(owner, smallContent, title, index % 2 ? "Описание кадра. ".repeat(40) : "", "PUBLIC"));
  }
  await ready(owner, [...publicIds, privateId]);
  console.log(`Synthetic READY videos: public ${publicId}, private ${privateId}`);

  for (const theme of ["light", "dark"]) {
    const guest = await browser.newContext({ baseURL: origin, colorScheme: theme });
    const open = await guest.newPage();
    open.on("pageerror", (error) => errors.push(error.message));
    await open.goto("/");
    const card = open.locator(`main a[href="/watch/${publicId}"]`).first();
    await card.waitFor();
    const thumbnail = open.locator(`img[src="${prefix}/videos/${publicId}/thumbnail.jpg"]`).first();
    await thumbnail.scrollIntoViewIfNeeded();
    await open.waitForFunction((src) => [...document.images].some((image) => image.getAttribute("src") === src && image.naturalWidth > 0),
      `${prefix}/videos/${publicId}/thumbnail.jpg`);
    assert.equal(await open.locator(`main a[href="/watch/${privateId}"]`).count(), 0);
    assert.equal(await open.getByRole("link", { name: /swagger/i }).count(), 0);
    assert.equal((await guest.request.get("/docs")).status(), 200);
    assert.equal((await guest.request.get("/api/v1/no-such-route")).status(), 404);
    await checkTheme(open, theme);
    await open.setViewportSize({ width: 1440, height: 920 });
    const toggle = open.getByRole("button", { name: "Навигация" });
    await toggle.focus();
    assert(await toggle.evaluate((button) => button.matches(":focus-visible")));
    await open.keyboard.press("Enter");
    assert.equal(await toggle.getAttribute("aria-expanded"), "false");
    await open.keyboard.press("Enter");
    assert.equal(await toggle.getAttribute("aria-expanded"), "true");
    await open.getByRole("link", { name: "Настройки", exact: true }).click();
    const themeRadio = open.getByRole("radio", { name: theme === "light" ? "Светлая" : "Тёмная", exact: true });
    await open.locator(".settings-choice").filter({ has: themeRadio }).click();
    await open.locator(".brand").click();
    await open.reload();
    await card.waitFor();
    assert.equal(await open.locator("html").getAttribute("data-theme"), theme);
    assert.deepEqual(await open.evaluate(() => Object.keys(localStorage)), ["clonetube:preferences:guest"]);
    assert.equal(await open.evaluate(() => JSON.parse(localStorage.getItem("clonetube:preferences:guest")).preferences.theme), theme);
    await captureAndCheck(open, "home", theme);
    await open.setViewportSize({ width: 390, height: 920 });
    await open.waitForFunction(() => document.querySelector(".menu-toggle")?.getAttribute("aria-expanded") === "false");
    assert.equal(await toggle.getAttribute("aria-expanded"), "false");
    await toggle.click();
    await open.getByRole("navigation", { name: "Основная навигация" }).getByRole("link", { name: "Мои видео" }).waitFor();
    await open.keyboard.press("Escape");
    assert.equal(await toggle.getAttribute("aria-expanded"), "false");
    await open.setViewportSize({ width: 3440, height: 920 });
    const columns = await open.locator(".catalog-grid").evaluate((grid) =>
      getComputedStyle(grid).gridTemplateColumns.split(" ").length);
    assert(columns >= 5, `Only ${columns} feed columns at 3440 px`);
    assert.equal(await open.locator(".catalog-grid h2").evaluateAll((headings) =>
      new Set(headings.map((heading) => heading.getBoundingClientRect().height)).size), 1);

    const search = open.locator('header input[type="search"], header input[name="q"]').first();
    await search.fill(mainTitle);
    await search.press("Enter");
    await open.waitForURL(/\/search\?q=/);
    assert.equal(new URL(open.url()).searchParams.get("q"), mainTitle);
    await card.waitFor();
    await captureAndCheck(open, "search", theme);
    await card.click();
    await open.waitForURL(`**/watch/${publicId}`);
    await expectPlayback(open);
    await open.reload();
    assert.equal(new URL(open.url()).pathname, `/watch/${publicId}`);
    await expectPlayback(open);
    await captureAndCheck(open, "watch", theme);
    await open.goBack();
    await open.waitForURL(/\/search\?q=/);
    await open.goForward();
    await open.waitForURL(`**/watch/${publicId}`);

    await open.goto(`/search?q=${encodeURIComponent(`Личное видео ${tag}`)}`);
    await open.getByRole("heading", { name: "Ничего не найдено" }).waitFor();
    await open.goto(`/watch/${privateId}`);
    await api(guest, `/videos/${privateId}`, { status: 404 });
    await api(guest, `/videos/${privateId}/thumbnail.jpg`, { status: 404 });
    await api(guest, `/videos/${privateId}/hls/master.m3u8`, { status: 404 });
    await open.getByRole("heading", { name: "Видео недоступно" }).waitFor();
    assert.equal(await open.locator("video").count(), 0);
    await open.goto("/login");
    await open.getByRole("heading", { name: "Вход", exact: true }).waitFor();
    await captureAndCheck(open, "login", theme);
    await open.goto("/register");
    await open.getByRole("heading", { name: "Регистрация", exact: true }).waitFor();
    await captureAndCheck(open, "register", theme);
    await guest.close();

    await page.emulateMedia({ colorScheme: theme });
    await page.goto("/studio");
    await page.getByText(mainTitle, { exact: true }).first().waitFor();
    const studioPreview = page.locator(`main img[src="${prefix}/videos/${privateId}/thumbnail.jpg"]`).first();
    await studioPreview.waitFor();
    await captureAndCheck(page, "studio", theme);
  }

  await page.getByRole("button", { name: /загрузить/i }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.waitFor();
  for (const theme of ["light", "dark"]) {
    await page.emulateMedia({ colorScheme: theme });
    await captureAndCheck(page, "upload", theme);
  }
  const fileInput = dialog.getByLabel("Видеофайл");
  const choose = page.waitForEvent("filechooser");
  await fileInput.click();
  await (await choose).setFiles(fixture);
  assert.equal(await fileInput.evaluate((input) => input.files.length), 1);
  const failedSource = "**/api/v1/me/videos/*/source";
  await page.route(failedSource, (route) => route.abort());
  await dialog.locator('input[name="title"]').fill(`Прерванная передача ${tag}`);
  await dialog.locator('form button[type="submit"]').click();
  await dialog.getByText("Передача не подтверждена").waitFor();
  await checkTransferColor(page, dialog, "failed", "--error");
  await page.unroute(failedSource);
  await dialog.getByRole("button", { name: "Закрыть" }).click();
  await dialog.waitFor({ state: "hidden" });
  await page.getByRole("button", { name: /загрузить/i }).first().click();
  const picker = dialog.locator(".file-picker");
  const beforeDrop = page.url();
  await dropFile(page, picker, "empty.mp4", Buffer.alloc(0));
  await dialog.getByRole("alert").filter({ hasText: "Выберите один непустой файл" }).waitFor();
  assert.equal(await fileInput.evaluate((input) => input.files.length), 0);
  await dropFile(page, picker, "drag-and-drop.mp4", content);
  await picker.getByText("drag-and-drop.mp4", { exact: true }).waitFor();
  assert.equal(await fileInput.evaluate((input) => input.files[0].name), "drag-and-drop.mp4");
  assert.equal(page.url(), beforeDrop);
  await dialog.locator('input[name="title"]').fill(uploadTitle);
  await dialog.locator('select[name="visibility"]').selectOption("PRIVATE");
  await dialog.getByText("MP4, MOV, MKV или WebM. До 200 МБ и 10 минут.").waitFor();
  const network = await owner.newCDPSession(page);
  await network.send("Network.enable");
  const bytesPerSecond = Math.min(700_000, content.length / 3);
  await network.send("Network.emulateNetworkConditions", {
    offline: false, latency: 30, downloadThroughput: -1, uploadThroughput: bytesPerSecond,
  });
  const transfer = page.waitForResponse((response) => response.url().endsWith("/source")
    && response.request().method() === "PUT");
  const updated = page.waitForResponse(async (response) => {
    if (!response.url().includes("/me/videos") || response.request().method() !== "GET" || !response.ok()) return false;
    const payload = await response.json().catch(() => null);
    const videos = Array.isArray(payload?.items) ? payload.items : [payload];
    return videos.some((video) => video?.title === uploadTitle && video.status === "READY");
  }, { timeout: 90_000 });
  await dialog.locator('form button[type="submit"]').click();
  await page.waitForFunction(() => {
    const progress = document.querySelector("progress");
    return progress && progress.value > 0 && progress.value < progress.max;
  });
  await checkTransferColor(page, dialog, "sending", "--focus");
  assert.equal((await transfer).status(), 202);
  await dialog.getByText("Файл передан", { exact: true }).waitFor();
  await checkTransferColor(page, dialog, "received", "--positive");
  await network.detach();
  await updated;
  if (await dialog.isVisible()) await dialog.getByRole("button", { name: "Закрыть" }).click();
  const uploaded = page.locator('main a[href^="/watch/"]').filter({ hasText: uploadTitle }).first();
  await uploaded.waitFor();
  await uploaded.click();
  await expectPlayback(page);
  await page.getByLabel(`Профиль @${username}`, { exact: true }).click();
  const signedOut = page.waitForResponse((response) => response.url().endsWith("/auth/logout") && response.ok());
  await page.getByRole("button", { name: "Выйти", exact: true }).click();
  assert.equal((await signedOut).status(), 204);
  await page.getByRole("heading", { name: "Видео недоступно" }).waitFor();
  assert.equal(await page.locator("video").count(), 0);
  assert.deepEqual(errors, []);
  console.log(`Real upload, automatic READY, playback, logout, both themes and ${widths.length} widths passed`);
} catch (error) {
  console.error(String(error.stack ?? error.message).replaceAll(password, "[redacted]"));
  process.exitCode = 1;
} finally {
  await browser.close();
}
