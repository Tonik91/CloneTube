// Run with the temporary --browser-state from moderation.api.py.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { pathToFileURL } from "node:url";

const [statePath, screenshots] = process.argv.slice(2);
assert(statePath, "Pass the private temporary browser state and an optional screenshot directory");
const { origin, credentials, video, privateReport } = JSON.parse(await readFile(statePath, "utf8"));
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

const desktop = { baseURL: origin, viewport: { width: 1440, height: 900 }, colorScheme: "light" };
const viewer = await browser.newContext(desktop);
const moderator = await browser.newContext(desktop);
const admin = await browser.newContext(desktop);
const secondAdmin = await browser.newContext(desktop);
for (const context of [viewer, moderator, admin, secondAdmin]) context.setDefaultTimeout(12_000);
const viewerTab = await viewer.newPage();
const moderatorTab = await moderator.newPage();
const adminTab = await admin.newPage();
const errors = [];
for (const tab of [viewerTab, moderatorTab, adminTab]) {
  tab.on("pageerror", (error) => errors.push(error.message));
}

const prefix = "/api/v1";
const moderation = "/moderation";
const roles = "/admin/roles";
const queue = "/moderation/reports";
const watch = `/watch/${video.id}`;
const reports = `/videos/${video.id}/reports`;
const description = `Синтетическое описание для независимой приёмки ${randomUUID().slice(0, 8)}`;
const button = (container, name) => container.getByRole("button", { name, exact: true });
const heading = (container, name) => container.getByRole("heading", { name, exact: true });
const link = (container, name) => container.getByRole("link", { name, exact: true });
const nav = (tab) => tab.getByRole("navigation", { name: "Основная навигация" });
const open = (tab, path) => tab.goto(path, { waitUntil: "domcontentloaded" });
const screenshot = (tab, name) => screenshots && tab.screenshot({ path: join(screenshots, name) });

async function action(tab, method, path, status, perform) {
  const wait = tab.waitForResponse((response) =>
    new URL(response.url()).pathname === prefix + path && response.request().method() === method);
  const [response] = await Promise.all([wait, perform()]);
  assert.equal(response.status(), status, `${method} ${path}`);
  return status === 204 || status >= 400 ? undefined : response.json();
}

async function api(context, path, { method = "GET", data, status = 200 } = {}) {
  const headers = {};
  if (method !== "GET") {
    let csrf = await context.request.get(prefix + "/auth/csrf");
    if (csrf.status() === 429) {
      await delay(2_100);
      csrf = await context.request.get(prefix + "/auth/csrf");
    }
    assert.equal(csrf.status(), 200);
    headers.Origin = origin;
    headers["X-CSRF-Token"] = (await csrf.json()).csrf_token;
  }
  const options = { method, headers, data, maxRedirects: 0 };
  let response = await context.request.fetch(prefix + path, options);
  if (path === "/auth/login" && response.status() === 429) {
    await delay(12_100);
    response = await context.request.fetch(prefix + path, options);
  }
  assert.equal(response.status(), status, `${method} ${path}`);
  return status === 204 ? undefined : response.json();
}

async function login(context, account) {
  return api(context, "/auth/login", {
    method: "POST",
    data: { identifier: credentials[account].username, password: credentials[account].password },
  });
}

async function reportDialog(keyboard = false, tab = viewerTab) {
  const menu = tab.getByLabel("Действия с видео");
  if (keyboard) await menu.press("Enter");
  else await menu.click();
  const entry = button(tab, "Пожаловаться");
  if (keyboard) await entry.press("Enter");
  else await entry.click();
  const dialog = tab.getByRole("dialog", { name: "Пожаловаться на видео" });
  await dialog.waitFor();
  return dialog;
}

async function checkReport() {
  await open(viewerTab, roles);
  await viewerTab.waitForURL((url) => url.pathname === "/login" && url.searchParams.get("next") === roles);
  await open(viewerTab, watch);
  await heading(viewerTab, video.title).waitFor();
  const guestDialog = await reportDialog(true);
  await link(guestDialog, "Войти").press("Enter");
  await viewerTab.waitForURL((url) => url.pathname === "/login" && url.searchParams.get("next") === watch);
  await viewerTab.locator('input[name="identifier"]').fill(credentials.viewer.username);
  await viewerTab.locator('input[name="password"]').fill(credentials.viewer.password);
  await action(viewerTab, "POST", "/auth/login", 200, () => button(viewerTab, "Войти").last().click());
  await viewerTab.waitForURL((url) => url.pathname === watch);
  await heading(viewerTab, video.title).waitFor();

  let dialog = await reportDialog(true);
  const category = dialog.getByLabel("Категория");
  assert(await category.evaluate((field) => field === document.activeElement));
  assert(await button(dialog, "Отправить").isDisabled());
  await viewerTab.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  assert(await viewerTab.getByLabel("Действия с видео").evaluate((field) => field === document.activeElement));

  dialog = await reportDialog();
  await dialog.getByLabel("Категория").selectOption("ABUSE");
  const input = dialog.getByRole("textbox", { name: /Описание/ });
  await input.fill("🙂".repeat(1000) + "x");
  await dialog.getByRole("alert").waitFor();
  assert(await button(dialog, "Отправить").isDisabled());
  await input.fill(description);
  await screenshot(viewerTab, "report-desktop-light.png");
  const secondTab = await viewer.newPage();
  await open(secondTab, watch);
  await heading(secondTab, video.title).waitFor();
  const secondDialog = await reportDialog(false, secondTab);
  await secondDialog.getByLabel("Категория").selectOption("SPAM");

  // Both submit events arrive before React can disable the submit button.
  let sent = 0;
  const count = (request) => {
    if (new URL(request.url()).pathname === prefix + reports && request.method() === "POST") sent += 1;
  };
  viewerTab.on("request", count);
  const created = await action(viewerTab, "POST", reports, 201, () => dialog.locator("form").evaluate((form) => {
    form.requestSubmit();
    form.requestSubmit();
  }));
  assert.equal(created.description, description);
  await dialog.getByText("Жалоба отправлена.", { exact: true }).waitFor();
  await button(dialog, "Готово").press("Enter");
  await dialog.waitFor({ state: "hidden" });
  assert.equal(sent, 1);
  viewerTab.off("request", count);
  console.log("Браузер жалобы: гостевой вход, клавиатура и фокус, отмена, лимит и однократная отправка с HTTP 201");

  await action(secondTab, "POST", reports, 409, () => button(secondDialog, "Отправить").click());
  await secondDialog.getByText(/уже есть открытая жалоба/i).waitFor();
  assert.equal(await secondDialog.getByText("Жалоба отправлена.", { exact: true }).count(), 0);
  await button(secondDialog, "Отмена").click();
  await secondTab.close();
  await viewerTab.reload({ waitUntil: "domcontentloaded" });
  await heading(viewerTab, video.title).waitFor();
  await viewerTab.getByLabel("Действия с видео").click();
  await viewerTab.getByText("Жалоба отправлена", { exact: true }).waitFor();
  assert.equal(await button(viewerTab, "Пожаловаться").count(), 0);
  assert.equal(await link(nav(viewerTab), "Модерация").count(), 0);
  assert.equal(await link(nav(viewerTab), "Пользователи и роли").count(), 0);
  console.log("Браузер жалобы: показан реальный HTTP 409 без ложного подтверждения, разделы сотрудников скрыты");
  return created;
}

async function checkLayout(tab, expectedDark) {
  const result = await tab.locator("body").evaluate((body) => {
    const brightness = (color) => color.match(/\d+/g).slice(0, 3).map(Number).reduce((a, b) => a + b, 0);
    const style = getComputedStyle(body);
    return {
      fits: document.documentElement.scrollWidth <= window.innerWidth,
      dark: brightness(style.color) > brightness(style.backgroundColor),
    };
  });
  assert.equal(result.fits, true);
  assert.equal(result.dark, expectedDark);
}

async function checkModeration(item) {
  assert.equal((await login(moderator, "staff")).role, "MODERATOR");
  await open(moderatorTab, "/");
  await link(nav(moderatorTab), "Модерация").click();
  await moderatorTab.waitForURL("**/moderation");
  await heading(moderatorTab, "Модерация").waitFor();
  await moderatorTab.getByText(description, { exact: true }).waitFor();
  assert.equal(await link(nav(moderatorTab), "Пользователи и роли").count(), 0);
  await moderatorTab.goBack();
  await heading(moderatorTab, "Главная").waitFor();
  await moderatorTab.goForward();
  await moderatorTab.getByText(description, { exact: true }).waitFor();
  const filter = moderatorTab.getByLabel("Статус жалобы");
  await filter.selectOption("RESOLVED");
  await moderatorTab.getByText(description, { exact: true }).waitFor({ state: "hidden" });
  await filter.selectOption("DISMISSED");
  const more = button(moderatorTab, "Показать ещё");
  await more.waitFor();
  const rows = moderatorTab.getByRole("list", { name: "Жалобы" }).getByRole("listitem");
  const firstPageCount = await rows.count();
  const next = await action(moderatorTab, "GET", queue, 200, () => more.click());
  assert(next.items.length > 0);
  await more.waitFor({ state: "hidden" });
  assert.equal(await rows.count(), firstPageCount + next.items.length);
  await filter.selectOption("OPEN");
  await moderatorTab.getByText(description, { exact: true }).waitFor();
  await moderatorTab.reload({ waitUntil: "domcontentloaded" });
  await moderatorTab.getByText(description, { exact: true }).waitFor();
  const reportRow = moderatorTab.getByRole("listitem").filter({ hasText: item.id });
  await reportRow.locator(`a[href="${watch}"] img`).waitFor();
  assert.equal(await button(reportRow, "Восстановить видео").count(), 0);
  await screenshot(moderatorTab, "moderation-desktop-light.png");

  await button(moderatorTab, "Скрыть видео").click();
  let dialog = moderatorTab.getByRole("dialog");
  await dialog.waitFor();
  await button(dialog, "Отмена").press("Enter");
  assert.equal((await api(viewer, `/videos/${video.id}`)).id, video.id);
  await button(moderatorTab, "Скрыть видео").click();
  dialog = moderatorTab.getByRole("dialog");
  const hidden = await action(moderatorTab, "PATCH", `${queue}/${item.id}`, 200,
    () => button(dialog, "Подтвердить").click());
  assert.equal(hidden.description, null);
  await moderatorTab.getByText(description, { exact: true }).waitFor({ state: "hidden" });
  await moderatorTab.getByText(/жалоб.*(нет|не найден)|очередь пуста/i).first().waitFor();
  await open(viewerTab, watch);
  await heading(viewerTab, "Видео недоступно").waitFor();
  await filter.selectOption("RESOLVED");
  const restore = button(reportRow, "Восстановить видео");
  await restore.waitFor();

  const mobile = await browser.newContext({
    baseURL: origin, viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true,
    deviceScaleFactor: 1, storageState: await moderator.storageState(), colorScheme: "dark",
  });
  mobile.setDefaultTimeout(12_000);
  try {
    const tab = await mobile.newPage();
    tab.on("pageerror", (error) => errors.push(error.message));
    const requestedMedia = [];
    tab.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if ([video.id, privateReport.video_id].some((id) => path.includes(id)) && /thumbnail|hls/.test(path)) {
        requestedMedia.push(path);
      }
    });
    await open(tab, moderation);
    await heading(tab, "Модерация").waitFor();
    await tab.getByLabel("Статус жалобы").selectOption("RESOLVED");
    const closed = tab.getByRole("listitem").filter({ hasText: item.id });
    await closed.getByText("Описание отсутствует или недоступно.", { exact: true }).waitFor();
    assert.equal(await button(closed, "Восстановить видео").count(), 0);
    assert.equal(await button(closed, "Скрыть видео").count(), 0);
    const privateRow = tab.getByRole("listitem").filter({ hasText: privateReport.id });
    await privateRow.getByText("Описание отсутствует или недоступно.", { exact: true }).waitFor();
    await privateRow.getByRole("img", { name: "Превью недоступно" }).waitFor();
    assert.equal(await privateRow.locator("img, a").count(), 0);
    assert.equal(await tab.getByText(privateReport.description, { exact: true }).count(), 0);
    assert.equal(await tab.getByText(description, { exact: true }).count(), 0);
    assert.deepEqual(requestedMedia, []);
    await checkLayout(tab, true);
    await screenshot(tab, "moderation-mobile-dark.png");
    await tab.emulateMedia({ colorScheme: "light" });
    await checkLayout(tab, false);
    await screenshot(tab, "moderation-mobile-light.png");

    await tab.reload({ waitUntil: "domcontentloaded" });
    await button(closed, "Действия с видео").click();
    const confirm = tab.getByRole("dialog", { name: "Действия с видео" });
    assert.equal(await button(confirm, "Подтвердить").isDisabled(), true);
    await confirm.getByLabel("Действие с видео").selectOption("RESTORE");
    await action(tab, "PUT", `/moderation/videos/${video.id}`, 204,
      () => button(confirm, "Подтвердить").click());
  } finally {
    await mobile.close();
  }
  await open(viewerTab, watch);
  await heading(viewerTab, video.title).waitFor();
  console.log("Браузер модерации: фильтры, пагинация, история и F5, скрытие и отмена, закрытое дело, восстановление, приватность текста и медиа, обе темы и 390 px");
}

async function checkAdmin() {
  assert.equal((await login(admin, "admin")).role, "ADMIN");
  await open(adminTab, "/");
  await link(nav(adminTab), "Модерация").waitFor();
  await link(nav(adminTab), "Пользователи и роли").click();
  await adminTab.waitForURL("**/admin/roles");
  await heading(adminTab, "Пользователи и роли").waitFor();
  const target = credentials.viewer.username;
  const rolePath = `/admin/users/${target}/role`;
  const roleField = adminTab.getByRole("textbox", { name: "Имя пользователя" });
  assert.deepEqual(await action(adminTab, "GET", rolePath, 200, () => roleField.fill(target)), { role: "USER" });
  const displayedRole = adminTab.getByText("Текущая роль", { exact: false });
  await displayedRole.getByText("Пользователь", { exact: true }).waitFor();
  await adminTab.getByLabel("Новая роль").selectOption("MODERATOR");
  await button(adminTab, "Изменить роль").click();
  let confirm = adminTab.getByRole("dialog");
  await confirm.waitFor();
  await screenshot(adminTab, "admin-roles-desktop-light.png");
  await button(confirm, "Отмена").click();
  assert.equal((await api(viewer, "/me")).role, "USER");

  await button(adminTab, "Изменить роль").click();
  confirm = adminTab.getByRole("dialog");
  const updatedRole = adminTab.waitForResponse((response) =>
    new URL(response.url()).pathname === prefix + rolePath && response.request().method() === "GET");
  await action(adminTab, "PUT", rolePath, 204, () => button(confirm, "Подтвердить").click());
  const updatedResponse = await updatedRole;
  assert.equal(updatedResponse.status(), 200);
  assert.deepEqual(await updatedResponse.json(), { role: "MODERATOR" });
  await displayedRole.getByText("Модератор", { exact: true }).waitFor();
  assert.equal((await api(viewer, "/me")).role, "MODERATOR");
  await viewerTab.reload({ waitUntil: "domcontentloaded" });
  await link(nav(viewerTab), "Модерация").waitFor();
  assert.equal(await link(nav(viewerTab), "Пользователи и роли").count(), 0);

  await api(admin, `/admin/users/${credentials.other.username}/role`,
    { method: "PUT", data: { role: "ADMIN" }, status: 204 });
  assert.equal((await login(secondAdmin, "other")).role, "ADMIN");
  await adminTab.getByLabel("Новая роль").selectOption("USER");
  await button(adminTab, "Изменить роль").click();
  confirm = adminTab.getByRole("dialog");
  await confirm.waitFor();
  // Two independent clients need a CSRF request for the final pair of writes.
  await delay(4_100);
  await api(secondAdmin, `/admin/users/${credentials.admin.username}/role`,
    { method: "PUT", data: { role: "USER" }, status: 204 });
  await action(adminTab, "PUT", `/admin/users/${target}/role`, 403,
    () => button(confirm, "Подтвердить").click());
  await adminTab.getByLabel("Новая роль").waitFor({ state: "hidden" });
  await link(nav(adminTab), "Пользователи и роли").waitFor({ state: "hidden" });
  await link(nav(adminTab), "Модерация").waitFor({ state: "hidden" });
  assert.equal(await adminTab.locator("main").getByText(target, { exact: true }).count(), 0);
  await open(viewerTab, roles);
  await heading(viewerTab, "Недостаточно полномочий").waitFor();
  assert.equal(await viewerTab.getByLabel("Новая роль").count(), 0);
  console.log("Браузер управления ролями: поиск, подтверждение и отмена, смена роли, новая навигация, реальный 403, очистка защищённого интерфейса и прямая ссылка");
}

try {
  const item = await checkReport();
  await checkModeration(item);
  await checkAdmin();
  assert.deepEqual(errors, []);
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  await Promise.all([viewer.close(), moderator.close(), admin.close(), secondAdmin.close()]);
  await browser.close();
}
