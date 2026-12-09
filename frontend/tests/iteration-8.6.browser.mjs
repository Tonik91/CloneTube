// Targeted regressions using the production frontend and a synthetic API fixture.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";

const { chromium } = await import(process.env.CLONETUBE_PLAYWRIGHT_MODULE ?? "playwright");
const browser = await chromium.launch({
  executablePath: process.env.CLONETUBE_CHROMIUM,
  channel: process.env.CLONETUBE_CHROMIUM_CHANNEL,
});
const page = await browser.newPage({ viewport: { width: 390, height: 850 },
  locale: "en-GB", timezoneId: "Asia/Yekaterinburg" });
page.setDefaultTimeout(7500);
const origin = "http://iteration.clonetube.test";
const user = { id: "fixture-user", username: "tester", role: "USER", channel_id: "fixture-channel" };
const channelPath = "/channel/tester";
const avatar = "/api/v1/channels/tester/avatar";
const channel = {
  id: user.channel_id, username: user.username, display_name: "Тестовый канал",
  description: "", avatar_url: avatar, banner_url: null, subscriber_count: 0, subscribed: false,
};
const image = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aLncAAAAASUVORK5CYII=", "base64");
const videoId = "3ea24d88-cd1b-4929-8cdf-b54863cea1a3";
const videoPath = `/api/v1/videos/${videoId}`;
const moderationReportsPath = "/api/v1/moderation/reports";
const moderationDescription = "Описание доступно до изменения прав просмотра";
const commentsPath = `${videoPath}/comments`;
const repliesPath = `${commentsPath}/root/replies`;
const watchPath = `/watch/${videoId}`;
const video = {
  id: videoId, channel_id: channel.id, channel_username: user.username, channel_name: channel.display_name,
  title: "Тестовое видео", description: "", visibility: "PUBLIC", duration_ms: 1000, views_count: "0",
  created_at: "2026-12-01T10:00:00Z",
  master_url: "/empty.m3u8", thumbnail_url: avatar, variants: [], like_count: 0, my_reaction: null, comment_count: 5,
};
const date = (second) => `2026-12-01T10:00:${String(second).padStart(2, "0")}Z`;
function comment(id, content, second, parent = null, replyCount = 0, deleted = false, depth = parent ? 1 : 0) {
  return {
    id, video_id: videoId, author: deleted ? null : user.username, content,
    root_id: parent ? "root" : null, parent_id: parent, reply_to_id: parent, depth,
    reply_to_author: parent && parent !== "deleted" && !deleted ? user.username : null,
    created_at: date(second), updated_at: date(second), deleted, reply_count: replyCount,
  };
}
const roots = [comment("empty", "Пустая ветка", 15), comment("root", "Ветка с ответами", 10, null, 2)];
const replyBatches = [
  [comment("old", "Самый ранний ответ", 20, "root")],
  [comment("deleted", null, 25, "root", 1, true), comment("new", "Более новый ответ", 30, "deleted", 0, false, 2)],
];
for (const [index, item] of replyBatches.flat().entries()) {
  item.updated_at = item.created_at = `2026-12-01T10:00:20.12300${index + 1}Z`;
}
let authenticated = false;
let accountRole = "USER";
let rejectLogin = false;
let retryLogin = true;
let retryAllowedAt = 0;
let registerCount = 0;
let rootPosts = 0;
let reportPosts = 0;
let openReport = false;
let watchStatus = 200;
let targetRole = "MODERATOR";
const roleCalls = [];
let avatarUploads = 0;
function controlledRequest() {
  let markStarted;
  let respond;
  const started = new Promise((resolve) => { markStarted = resolve; });
  const response = new Promise((resolve) => { respond = resolve; });
  return { started, respond, handle: () => { markStarted(); return response; } };
}
const commentRequest = controlledRequest();
const firstReport = controlledRequest();
const secondReport = controlledRequest();
const slowRole = controlledRequest();
const authFlow = [];
const replyCursors = [];
const emptyPage = { items: [], next_cursor: null };

async function routeFixture(route) {
  const request = route.request();
  const method = request.method();
  const { pathname, searchParams } = new URL(request.url());
  if (pathname === "/api/v1/me") {
    return authenticated ? route.fulfill({ json: { ...user, role: accountRole } }) : route.fulfill({ status: 401 });
  }
  if (pathname === "/api/v1/auth/csrf") {
    const token = authenticated ? "session" : "guest";
    authFlow.push(token);
    return route.fulfill({ json: { csrf_token: token } });
  }
  if (pathname === "/api/v1/auth/register") {
    registerCount++;
    authFlow.push("register");
    assert.equal(request.headers()["x-csrf-token"], "guest");
    return route.fulfill({ status: 201, json: user });
  }
  if (pathname === "/api/v1/auth/login") {
    authFlow.push("login");
    assert.equal(request.headers()["x-csrf-token"], "guest");
    assert.deepEqual(request.postDataJSON(), { identifier: user.username, password: "synthetic-password" });
    if (rejectLogin) return route.fulfill({ status: 429, headers: { "Retry-After": "60" } });
    if (retryLogin) {
      retryLogin = false;
      retryAllowedAt = Date.now() + 1000;
      return route.fulfill({ status: 429, headers: { "Retry-After": "1" } });
    }
    assert.ok(Date.now() >= retryAllowedAt, "automatic login must wait for Retry-After");
    authenticated = true;
    return route.fulfill({ json: user });
  }
  if (pathname === "/api/v1/channels/tester") return route.fulfill({ json: channel });
  if (pathname === avatar) return route.fulfill({ contentType: "image/png", body: image });
  if (pathname === "/api/v1/me/channel/avatar") {
    avatarUploads++;
    return route.fulfill({ json: channel });
  }
  if (pathname === videoPath) {
    return watchStatus === 200
      ? route.fulfill({ json: { ...video, my_open_report: authenticated && openReport } })
      : route.fulfill({ status: watchStatus });
  }
  if (pathname === commentsPath) {
    if (method === "GET") return route.fulfill({ json: { ...emptyPage, items: roots } });
    rootPosts++;
    const content = request.postDataJSON().content;
    if (rootPosts === 1) await commentRequest.handle();
    if (rootPosts === 2) return route.fulfill({ status: 503 });
    return route.fulfill({ status: 201, json: comment(`added-${rootPosts}`, content, 45 + rootPosts) });
  }
  if (pathname === repliesPath) {
    if (method === "POST") {
      assert.equal(request.postDataJSON().reply_to_id, "old");
      return route.fulfill({ status: 201, json: comment("reply-added", request.postDataJSON().content, 40, "old", 0, false, 2) });
    }
    const cursor = searchParams.get("cursor");
    replyCursors.push(cursor);
    return route.fulfill({ json: {
      items: cursor ? replyBatches[1] : replyBatches[0], next_cursor: cursor ? null : "next",
    } });
  }
  if (pathname === `${videoPath}/reports`) {
    const pending = [firstReport, secondReport][reportPosts++];
    const status = pending ? await pending.handle() : 201;
    if (status === 201) {
      openReport = true;
      return route.fulfill({ status, json: {
        id: "report-new", video_id: videoId, reason: "OTHER", description: null, status: "OPEN", created_at: date(50),
      } });
    }
    if (status === 409) openReport = true;
    return route.fulfill({ status });
  }
  if (pathname === moderationReportsPath) {
    if (accountRole !== "MODERATOR" && accountRole !== "ADMIN") return route.fulfill({ status: 403 });
    return route.fulfill({ json: { ...emptyPage, items: [{
      id: "fixture-moderation-report", video_id: videoId, reason: "SPAM", description: moderationDescription,
      status: "OPEN", created_at: date(50),
    }] } });
  }
  const roleMatch = pathname.match(/^\/api\/v1\/admin\/users\/([^/]+)\/role$/);
  if (roleMatch) {
    const [, username] = roleMatch;
    roleCalls.push([method, username]);
    if (accountRole !== "ADMIN") return route.fulfill({ status: 403 });
    if (username === "slow_user") return route.fulfill({ json: { role: await slowRole.handle() } });
    if (username === "missing_user") return route.fulfill({ status: 404 });
    if (username === "unavailable_user") return route.fulfill({ status: 503 });
    assert.equal(username, "target_user");
    if (method === "PUT") {
      targetRole = request.postDataJSON().role;
      return route.fulfill({ status: 204 });
    }
    assert.equal(method, "GET");
    return route.fulfill({ json: { role: targetRole } });
  }
  if (pathname.startsWith("/api/v1/")) return route.fulfill({ json: emptyPage });
  const asset = pathname.startsWith("/assets/") || pathname === "/theme.js" ? pathname.slice(1) : "index.html";
  return route.fulfill({ path: fileURLToPath(new URL(`../dist/${asset}`, import.meta.url)) });
}
await page.route(`${origin}/**`, routeFixture);

const button = (parent, name) => parent.getByRole("button", { name, exact: true });
const thread = (text) => page.locator(".comment-thread").filter({ hasText: text });
async function register(next) {
  await page.goto(`${origin}/register?next=${encodeURIComponent(next)}`);
  await page.getByLabel("Имя пользователя").fill(user.username);
  await page.getByLabel("Email").fill("fixture@example.test");
  await page.getByLabel("Пароль").fill("synthetic-password");
  await button(page, "Создать аккаунт").click();
}

try {
  await register(channelPath);
  await page.waitForURL(`**${channelPath}`);
  assert.deepEqual(authFlow, ["guest", "register", "guest", "login", "guest", "login", "session"]);
  const profile = page.getByLabel("Профиль @tester");
  const headerAvatar = profile.locator("img");
  await headerAvatar.waitFor();
  assert.equal(await headerAvatar.getAttribute("src"), avatar);
  await profile.click();
  const ownChannel = page.getByRole("link", { name: /Мой канал/ });
  assert.equal(await ownChannel.getAttribute("href"), channelPath);
  await page.keyboard.press("Escape");
  const tabs = page.locator(".channel-tabs");
  assert.equal(await tabs.evaluate((element) => getComputedStyle(element).borderBottomWidth), "1px");
  assert.equal(await page.locator(".channel-videos").evaluate((element) => getComputedStyle(element).borderTopWidth), "0px");
  await button(page, "Редактировать канал").click();
  await page.getByLabel("Аватар", { exact: true }).setInputFiles({ name: "avatar.png", mimeType: "image/png", buffer: image });
  await button(page, "Сохранить").click();
  await page.getByText("Изменения сохранены.").waitFor();
  assert.equal(avatarUploads, 1);
  assert.match(await headerAvatar.getAttribute("src"), /\/avatar\?v=/);
  await headerAvatar.evaluate((element) => element.decode());

  await page.goto(origin + watchPath);
  const empty = thread("Пустая ветка");
  const populated = thread("Ветка с ответами");
  await empty.waitFor();
  assert.equal(await empty.locator("time").getAttribute("datetime"), roots[0].created_at);
  assert.match(await empty.locator("time").textContent(), /1 Dec 2026.*15:00/);
  assert.equal(await empty.locator(".replies-toggle").count(), 0);
  assert.deepEqual(replyCursors, []);
  const expand = button(populated, "Показать ответы (2 ответа)");
  assert.equal(await expand.locator("svg").count(), 0);
  const rootMenu = populated.getByLabel("Действия комментария");
  assert.equal(await rootMenu.evaluate((element) => getComputedStyle(element).listStyleType), "none");
  await rootMenu.click();
  await button(populated, "Редактировать").waitFor();
  await page.getByRole("heading", { name: video.title }).click();
  await button(populated, "Редактировать").waitFor({ state: "hidden" });
  await rootMenu.press("Enter");
  await button(populated, "Редактировать").focus();
  await page.keyboard.press("Escape");
  assert.equal(await rootMenu.evaluate((element) => document.activeElement === element), true);
  await button(populated, "Редактировать").waitFor({ state: "hidden" });

  const visibleReplies = page.locator('[data-reply-action="visible"]');
  await page.getByRole("heading", { name: video.title }).hover();
  assert.equal(await visibleReplies.count(), 0);
  const position = await populated.evaluate((element) => element.offsetTop);
  await empty.locator(".comment-row").hover();
  assert.equal(await visibleReplies.count(), 1);
  assert.equal(await populated.evaluate((element) => element.offsetTop), position);
  await button(empty, "Ответить").click();
  await empty.getByRole("textbox", { name: "Текст ответа" }).waitFor();
  await populated.locator(".comment-row").first().hover();
  await button(populated, "Ответить").click();
  assert.equal(await page.getByRole("textbox", { name: "Текст ответа" }).count(), 1);
  assert.equal(await empty.getByRole("textbox", { name: "Текст ответа" }).count(), 0);
  await button(populated, "Отмена").click();
  await expand.click();
  await populated.getByText("Самый ранний ответ", { exact: false }).waitFor();
  assert.deepEqual(replyCursors, [null]);
  await button(populated, "Показать ещё ответы").click();
  await populated.getByText("Более новый ответ", { exact: false }).waitFor();
  const threadOrder = async () => (await populated.locator(".thread-replies > ul > li .comment-body > p").allTextContents())
    .map((text) => text.replace(/^(?:@\w+|Адресат недоступен)\s+/, ""));

  const oldest = populated.locator("li").filter({ hasText: "Самый ранний ответ" });
  await oldest.waitFor();
  assert.equal(await oldest.locator("time").getAttribute("datetime"), replyBatches[0][0].created_at);
  assert.match(await oldest.locator("time").textContent(), /1 Dec 2026.*15:00/);
  assert.deepEqual(replyCursors, [null, "next"]);
  assert.deepEqual(await threadOrder(), ["Самый ранний ответ", "Комментарий удалён", "Более новый ответ"]);
  await oldest.locator(".comment-row").hover();
  await button(oldest, "Ответить").click();
  const replyInput = oldest.getByRole("textbox", { name: "Текст ответа" });
  await replyInput.fill("Новый ответ");
  await replyInput.press("Shift+Enter");
  assert.equal(await replyInput.inputValue(), "Новый ответ\n");
  await replyInput.press("Enter");
  await populated.locator(".comment-text").filter({ hasText: /Новый ответ\s*$/ }).waitFor();
  assert.deepEqual((await threadOrder()).map((value) => value.trim()),
    ["Самый ранний ответ", "Комментарий удалён", "Более новый ответ", "Новый ответ"]);
  await button(populated, "Скрыть ответы (3 ответа)").waitFor();

  const input = page.getByRole("textbox", { name: "Текст комментария" });
  await input.fill("Новый комментарий");
  await input.dispatchEvent("keydown", { key: "Enter", isComposing: true });
  assert.equal(rootPosts, 0);
  await input.press("Shift+Enter");
  await input.press("Enter");
  await commentRequest.started;
  await input.press("Enter");
  assert.equal(await input.inputValue(), "Новый комментарий\n");
  assert.equal(rootPosts, 1);
  commentRequest.respond();
  await page.locator(".comment-text").filter({ hasText: /^Новый комментарий\s*$/ }).waitFor();
  assert.equal(await page.locator(".comment-thread").first().getByText("Новый комментарий").count(), 1);
  assert.equal(await input.inputValue(), "");
  assert.equal(await input.evaluate((field) => document.activeElement === field), false);
  assert.equal(await button(page, "Оставить комментарий").count(), 0);
  await input.focus();
  const submitComment = button(page, "Оставить комментарий");
  await submitComment.waitFor();
  await input.fill("Комментарий для повторной отправки");
  await submitComment.click();
  await page.locator(".watch-comments").getByRole("alert").waitFor();
  assert.equal(await input.inputValue(), "Комментарий для повторной отправки");
  assert.equal(await input.evaluate((field) => document.activeElement === field), true);
  await input.press("Enter");
  await page.locator(".comment-text").filter({ hasText: /^Комментарий для повторной отправки$/ }).waitFor();
  assert.equal(rootPosts, 3);

  await page.getByLabel("Действия с видео").click();
  await button(page, "Пожаловаться").click();
  const dialog = page.getByRole("dialog", { name: "Пожаловаться на видео" });
  await dialog.getByLabel("Категория").selectOption("SPAM");
  await dialog.getByLabel("Описание").fill("Описание сохраняется");
  await dialog.evaluate((element) => { element.dataset.fixtureInstance = "first"; });
  const send = button(dialog, "Отправить");
  await send.click();
  await dialog.locator("form[aria-busy=true]").waitFor();
  await firstReport.started;
  // Programmatic submits exercise the synchronous guard even while the button is aria-disabled.
  await dialog.locator("form").evaluate((form) => { form.requestSubmit(); form.requestSubmit(); });
  assert.equal(await send.evaluate((element) => document.activeElement === element), true);
  assert.equal(reportPosts, 1);
  firstReport.respond(503);
  await dialog.getByRole("alert").filter({ hasText: /Сервис временно недоступен/ }).waitFor();
  assert.equal(await dialog.getByLabel("Описание").inputValue(), "Описание сохраняется");
  assert.equal(await dialog.getByLabel("Категория").inputValue(), "SPAM");
  assert.equal(await dialog.getAttribute("data-fixture-instance"), "first");
  await send.click();
  await secondReport.started;
  assert.equal(reportPosts, 2);
  secondReport.respond(409);
  await dialog.getByText("У вас уже есть открытая жалоба на это видео.").waitFor();
  await dialog.locator("form").evaluate((form) => form.requestSubmit());
  assert.equal(await send.getAttribute("aria-disabled"), "true");
  assert.equal(reportPosts, 2);
  assert.equal(await dialog.getAttribute("data-fixture-instance"), "first");

  await dialog.getByRole("button", { name: "Закрыть" }).click();
  await page.getByLabel("Действия с видео").click();
  await page.getByText("Жалоба отправлена", { exact: true }).waitFor();
  assert.equal(await button(page, "Пожаловаться").count(), 0);
  assert.equal(reportPosts, 2);

  await page.reload();
  const videoMenu = page.getByLabel("Действия с видео");
  await page.getByLabel("Профиль @tester").waitFor();
  await videoMenu.click();
  await page.getByText("Жалоба отправлена", { exact: true }).waitFor();
  assert.equal(await page.getByRole("dialog", { name: "Пожаловаться на видео" }).count(), 0);
  await videoMenu.click();
  watchStatus = 503;
  await videoMenu.click();
  const reportError = page.getByRole("alert").filter({ hasText: /Сервис временно недоступен/ });
  await reportError.waitFor();
  assert.equal(await reportError.evaluate((element) => {
    const { left, right } = element.getBoundingClientRect();
    return left >= 0 && right <= window.innerWidth;
  }), true);
  assert.equal(await button(page, "Пожаловаться").count(), 0);
  watchStatus = 200;
  openReport = false;
  await button(page, "Повторить").click();
  await button(page, "Пожаловаться").click();
  await dialog.waitFor();
  await dialog.getByLabel("Категория").selectOption("OTHER");
  await button(dialog, "Отправить").click();
  await dialog.getByText("Жалоба отправлена.", { exact: true }).waitFor();
  await button(dialog, "Готово").click();
  await videoMenu.click();
  await page.getByText("Жалоба отправлена", { exact: true }).waitFor();
  assert.equal(await button(page, "Пожаловаться").count(), 0);
  assert.equal(reportPosts, 3);

  const mobile = await browser.newPage({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 850 } });
  await mobile.route(`${origin}/**`, routeFixture);
  await mobile.goto(origin + watchPath);
  const mobileFirst = mobile.locator('[data-comment-id="empty"]');
  const mobileSecond = mobile.locator('[data-comment-id="root"]');
  const mobileActions = mobile.locator('[data-reply-action="visible"]');
  await mobileFirst.waitFor();
  assert.equal(await mobileActions.count(), 0);
  await mobileFirst.locator(".comment-text").tap();
  assert.equal(await mobileActions.count(), 1);
  assert.equal(await mobileFirst.locator('[data-reply-action="visible"]').count(), 1);
  await mobileSecond.locator(".comment-text").tap();
  assert.equal(await mobileActions.count(), 1);
  assert.equal(await mobileSecond.locator('[data-reply-action="visible"]').count(), 1);
  await mobile.getByRole("heading", { name: video.title }).tap();
  assert.equal(await mobileActions.count(), 0);
  await mobile.close();

  accountRole = "MODERATOR";
  await page.goto(origin + "/moderation");
  const reportRow = page.getByRole("list", { name: "Жалобы" }).getByRole("listitem");
  await reportRow.getByText(moderationDescription, { exact: true }).waitFor();
  await reportRow.getByRole("link", { name: `Смотреть видео «${video.title}»` }).waitFor();
  watchStatus = 404;
  const unavailableWatch = page.waitForResponse((response) =>
    new URL(response.url()).pathname === videoPath && response.status() === 404);
  await button(page, "Обновить").click();
  await unavailableWatch;
  await page.getByText("Загружаем жалобы…", { exact: true }).waitFor({ state: "hidden" });
  await reportRow.getByRole("img", { name: "Превью недоступно" }).waitFor();
  assert.equal(await reportRow.getByText(moderationDescription, { exact: true }).count(), 0);
  assert.equal(await reportRow.getByRole("link", { name: `Смотреть видео «${video.title}»` }).count(), 0);
  watchStatus = 200;

  accountRole = "ADMIN";
  await page.goto(origin + "/admin/roles");
  const username = page.getByRole("textbox", { name: "Имя пользователя" });
  await username.fill("slow_user");
  await slowRole.started;
  await page.getByText("Загружаем текущую роль…", { exact: true }).waitFor();
  assert.equal(await page.getByLabel("Новая роль").count(), 0);
  const firstRole = page.waitForEvent("requestfailed", {
    predicate: (request) => new URL(request.url()).pathname === "/api/v1/admin/users/slow_user/role",
  });
  await username.fill("@TARGET_USER");
  const card = page.locator(".staff-role-card");
  await card.getByRole("heading", { name: "@target_user" }).waitFor();
  await card.getByText("Модератор", { exact: true }).first().waitFor();
  // The target changed while the first request was pending. Release its stale answer after the second result.
  slowRole.respond("ADMIN");
  await firstRole;
  assert.equal(await card.getByRole("heading", { name: "@slow_user" }).count(), 0);
  assert.match(await card.locator("p").innerText(), /Текущая роль Модератор/);
  assert.equal(await page.getByLabel("Новая роль").inputValue(), "");
  assert.deepEqual(roleCalls, [["GET", "slow_user"], ["GET", "target_user"]]);

  await page.getByLabel("Новая роль").selectOption("USER");
  await button(page, "Изменить роль").click();
  await button(page.getByRole("dialog"), "Подтвердить").click();
  await page.getByText("Роль @target_user изменена.", { exact: true }).waitFor();
  assert.match(await card.locator("p").innerText(), /Текущая роль Пользователь/);
  assert.deepEqual(roleCalls.slice(-2), [["PUT", "target_user"], ["GET", "target_user"]]);

  await username.fill("missing_user");
  await page.getByRole("alert").filter({ hasText: "Пользователь с таким именем не найден." }).waitFor();
  assert.equal(await card.count(), 0);
  await username.fill("unavailable_user");
  await page.getByRole("alert").filter({ hasText: /Сервис временно недоступен/ }).waitFor();
  assert.equal(await card.count(), 0);
  accountRole = "USER";
  await username.fill("target_user");
  await page.getByRole("heading", { name: "Недостаточно полномочий" }).waitFor();
  assert.equal(await username.count(), 0);
  assert.equal(await card.count(), 0);

  authenticated = false;
  rejectLogin = true;
  await register("https://external.test/");
  await page.waitForURL((url) => url.pathname === "/login");
  await page.getByText("Аккаунт создан. Войдите, чтобы продолжить.").waitFor();
  await page.getByText(/Повторите через 60 с/).waitFor();
  assert.equal(new URL(page.url()).searchParams.get("next"), null);
  assert.equal(await page.getByLabel("Пароль").inputValue(), "");
  assert.equal(await page.getByLabel("Имя пользователя или email").inputValue(), user.username);
  assert.deepEqual(await page.evaluate(() => [localStorage.length, sessionStorage.length]), [0, 0]);
  assert.equal(registerCount, 2);
  console.log("Registration, avatar refresh, comments, report retry, moderation visibility, and current role checks passed.");
} finally {
  await browser.close();
}
