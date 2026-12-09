// Run after npm run build. Use CLONETUBE_PLAYWRIGHT_MODULE for a separate Playwright installation.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";

const { chromium } = await import(process.env.CLONETUBE_PLAYWRIGHT_MODULE ?? "playwright");
const browser = await chromium.launch({
  executablePath: process.env.CLONETUBE_CHROMIUM,
  channel: process.env.CLONETUBE_CHROMIUM_CHANNEL,
});
const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
const origin = "http://clonetube.test";
const buildPath = process.env.CLONETUBE_FRONTEND_BUILD_DIR;

const account = {
  id: "cee9fad7-ab8a-4b64-bbae-789e39d06101",
  username: "channel_name",
  role: "USER",
  channel_id: "c657bc22-30ab-457c-9271-5c3d92ddb102",
};
const video = {
  id: "3ea24d88-cd1b-4929-8cdf-b54863cea1a3",
  channel_id: account.channel_id,
  title: "Проверка обработки",
  description: "",
  visibility: "PRIVATE",
  moderation: "VISIBLE",
  status: "QUEUED",
  failure_code: null,
  created_at: "2026-11-29T10:15:00Z",
  likes_count: 3,
  dislikes_count: 1,
};

const sharedVideo = {
  id: "91ccee5b-6f21-45fa-9709-b9dc8104a956", channel_id: "996ddf00-3356-44ae-8aa5-8fa24769bc73",
  channel_username: "other_channel", channel_name: "Другой канал", title: "Приватное приглашение",
  duration_ms: 4200, views_count: "0", thumbnail_url: "/shared-thumb.jpg", visibility: "PRIVATE", created_at: video.created_at,
};
const studioPath = `/api/v1/me/videos/${video.id}`;
const grants = new Set();
let deleteAttempts = 0;
let deleted = false;

await page.route(`${origin}/**`, async (route) => {
  const request = route.request();
  const { pathname } = new URL(request.url());
  if (pathname === "/api/v1/me") {
    return route.fulfill({ json: account });
  }
  if (pathname === "/api/v1/me/videos") {
    return route.fulfill({ json: { items: deleted ? [] : [video], next_cursor: null } });
  }
  if (pathname === "/api/v1/auth/csrf") return route.fulfill({ json: { csrf_token: "csrf-test" } });
  if (pathname === "/api/v1/me/shared-videos") {
    return route.fulfill({ json: { items: [sharedVideo], next_cursor: null } });
  }
  if (pathname === studioPath && request.method() === "PATCH") {
    assert.equal(request.headers()["x-csrf-token"], "csrf-test");
    Object.assign(video, request.postDataJSON());
    return route.fulfill({ json: video });
  }
  if (pathname === studioPath && request.method() === "DELETE") {
    assert.equal(request.headers()["x-csrf-token"], "csrf-test");
    if (++deleteAttempts === 1) return route.fulfill({ status: 503 });
    deleted = true;
    return route.fulfill({ status: 204 });
  }
  if (pathname === `${studioPath}/grants`) {
    return route.fulfill({ json: {
      items: [...grants].map((username) => ({ username, created_at: video.created_at })), next_cursor: null,
    } });
  }
  if (pathname === `${studioPath}/grants/viewer_name`) {
    assert.equal(request.headers()["x-csrf-token"], "csrf-test");
    if (request.method() === "PUT") grants.add("viewer_name");
    else if (request.method() === "DELETE") grants.delete("viewer_name");
    else assert.fail(`Unexpected grants method ${request.method()}`);
    return route.fulfill({ status: 204 });
  }
  const asset = ["/", "/studio", "/shared-videos"].includes(pathname) ? "index.html" : pathname.slice(1);
  if (asset === "index.html" || asset === "theme.js" || asset.startsWith("assets/")) {
    return route.fulfill({ path: buildPath ? `${buildPath}/${asset}`
      : fileURLToPath(new URL(`../dist/${asset}`, import.meta.url)) });
  }
  return route.fulfill({ status: 404 });
});

try {
  await page.goto(origin);
  await page.getByRole("button", { name: "Навигация" }).press("Enter");
  await page.getByRole("link", { name: "Мои видео" }).click();
  const card = page.getByRole("row").filter({ hasText: video.title });
  await card.getByText("В очереди", { exact: true }).waitFor();

  video.status = "PROCESSING";
  const refresh = page.waitForResponse((response) => response.url().includes("/me/videos?limit=20"));
  await page.getByRole("button", { name: "Обновить" }).click();
  assert.equal((await refresh).status(), 200);
  await card.getByText("Обрабатывается", { exact: true }).waitFor();
  assert.equal(await card.getByText("В очереди", { exact: true }).count(), 0);

  video.status = "READY";
  video.moderation = "HIDDEN";
  await page.getByRole("button", { name: "Обновить" }).click();
  const hidden = card.locator(".status-hidden");
  await hidden.filter({ hasText: "Скрыто модератором" }).waitFor();
  assert.equal(await card.getByText("Готово", { exact: true }).count(), 0);
  for (const [theme, color] of [["light", "rgb(128, 80, 0)"], ["dark", "rgb(255, 205, 112)"]]) {
    await page.evaluate((choice) => { document.documentElement.dataset.theme = choice; }, theme);
    assert.equal(await hidden.evaluate((badge) => getComputedStyle(badge).color), color);
  }
  video.moderation = "VISIBLE";
  video.status = "PROCESSING";
  await page.getByRole("button", { name: "Обновить" }).click();
  await card.getByText("Обрабатывается", { exact: true }).waitFor();
  assert.equal(await hidden.count(), 0);

  let pollCount = 0;
  page.on("request", (request) => {
    if (request.url().includes("/me/videos?limit=20")) pollCount++;
  });
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", { configurable: true, value: true });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await page.waitForTimeout(3300);
  assert.equal(pollCount, 0, "background studio should not poll");
  video.status = "READY";
  const resume = page.waitForRequest((request) => request.url().includes("/me/videos?limit=20"), { timeout: 1500 });
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", { configurable: true, value: false });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await resume;
  await card.getByText("Готово", { exact: true }).waitFor();
  assert.equal(await card.getByRole("link", { name: video.title }).getAttribute("href"), `/watch/${video.id}`);
  assert.equal(await card.locator("a").filter({ has: page.locator(".thumbnail") }).getAttribute("href"), `/watch/${video.id}`);
  assert.equal(await card.getByRole("link", { name: "Смотреть" }).count(), 0);
  await page.waitForTimeout(3300);
  assert.equal(pollCount, 1, "studio should stop after terminal statuses");

  for (const theme of ["light", "dark"]) {
    await page.evaluate((theme) => { document.documentElement.dataset.theme = theme; }, theme);
    for (const width of [360, 390]) {
      await page.setViewportSize({ width, height: 800 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true,
        `Studio should fit ${width}px in the ${theme} theme`);
    }
  }

  await card.locator(".studio-reactions summary").click();
  await card.getByText("Лайки: 3, дизлайки: 1", { exact: true }).waitFor();
  assert.equal(await card.getByRole("meter").getAttribute("value"), "75");

  const actionMenu = card.locator(".studio-menu summary");
  const edit = card.getByRole("button", { name: "Редактировать" });
  await actionMenu.click();
  await edit.waitFor();
  await page.keyboard.press("Escape");
  await edit.waitFor({ state: "hidden" });
  await actionMenu.click();
  await page.getByRole("heading", { name: "Мои видео" }).click();
  await edit.waitFor({ state: "hidden" });

  await actionMenu.click();
  await edit.click();
  const editor = page.getByRole("dialog", { name: "Редактировать видео" });
  await editor.getByLabel("Название").fill("Новое название");
  await editor.getByLabel("Описание").fill("Новое описание");
  await editor.getByRole("button", { name: "Сохранить" }).click();
  await editor.waitFor({ state: "hidden" });
  const edited = page.getByRole("row").filter({ hasText: "Новое название" });
  await edited.getByText("Новое описание").waitFor();

  const visibility = edited.getByLabel("Видимость видео Новое название");
  await visibility.selectOption("PUBLIC");
  const visibilityDialog = page.getByRole("dialog", { name: "Изменить видимость" });
  assert.equal(await visibility.inputValue(), "PRIVATE");
  await visibilityDialog.getByRole("button", { name: "Сохранить" }).click();
  await visibilityDialog.waitFor({ state: "hidden" });
  assert.equal(await visibility.inputValue(), "PUBLIC");
  const editedMenu = edited.locator(".studio-menu summary");
  await editedMenu.click();
  assert.equal(await edited.getByRole("button", { name: "Приватный доступ" }).count(), 0);
  await visibility.selectOption("PRIVATE");
  await visibilityDialog.getByRole("button", { name: "Сохранить" }).click();
  await visibilityDialog.waitFor({ state: "hidden" });

  await editedMenu.click();
  await edited.getByRole("button", { name: "Приватный доступ" }).click();
  const access = page.getByRole("dialog", { name: "Приватный доступ" });
  await access.getByLabel("Имя пользователя").fill("viewer_name");
  await access.getByRole("button", { name: "Предоставить доступ" }).click();
  await access.getByText("Доступ предоставлен @viewer_name.").waitFor();
  await access.getByRole("button", { name: "Отозвать доступ @viewer_name" }).click();
  await access.getByText("Доступ @viewer_name отозван.").waitFor();
  await access.getByRole("button", { name: "Закрыть" }).click();
  await access.waitFor({ state: "hidden" });

  await editedMenu.click();
  await edited.getByRole("button", { name: "Удалить видео" }).click();
  const confirmation = page.getByRole("dialog", { name: "Удалить видео" });
  await confirmation.getByText("Удалить видео «Новое название»? Это действие необратимо.").waitFor();
  assert.equal(await confirmation.getByRole("button", { name: "Отмена" }).evaluate((button) => button === document.activeElement), true);
  await confirmation.getByRole("button", { name: "Отмена" }).press("Enter");
  assert.equal(deleteAttempts, 0);
  await editedMenu.click();
  await edited.getByRole("button", { name: "Удалить видео" }).click();
  await confirmation.getByRole("button", { name: "Удалить навсегда" }).click();
  await confirmation.getByRole("alert").waitFor();
  assert.equal(await edited.count(), 1);
  await confirmation.getByRole("button", { name: "Удалить навсегда" }).click();
  await edited.waitFor({ state: "detached" });
  await page.getByText("Видео удалено.").waitFor();
  assert.equal(deleteAttempts, 2);

  await page.getByRole("navigation", { name: "Разделы моих видео" })
    .getByRole("link", { name: "Доступные мне" }).click();
  await page.getByRole("heading", { name: "Доступные мне" }).waitFor();
  assert.equal(await page.getByRole("link", { name: sharedVideo.title }).getAttribute("href"), `/watch/${sharedVideo.id}`);

  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  console.log("Studio polling, editing, visibility, grants, owner statistics, confirmation and deletion, shared navigation and mobile layout passed.");
} finally {
  await browser.close();
}
