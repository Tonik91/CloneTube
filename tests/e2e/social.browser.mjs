// Run on an isolated deployment with a synthetic MP4 >= 8 seconds and two HLS variants.
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { createRequire } from "node:module";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";

const {
  CLONETUBE_E2E_ORIGIN: origin,
  CLONETUBE_E2E_FIXTURE: fixture,
  CLONETUBE_E2E_SCREENSHOTS: screenshots,
  CLONETUBE_E2E_SOCIAL_STATE: statePath,
  CLONETUBE_PLAYWRIGHT_MODULE: playwrightModule,
  CLONETUBE_CHROMIUM: executablePath,
  CLONETUBE_BROWSER_CHANNEL: channel,
} = process.env;
const verifyRedeploy = process.argv[2] === "--verify-redeploy";
const verifyPlayer = process.argv[2] === "--verify-player";
assert(origin && (verifyRedeploy || verifyPlayer ? statePath : fixture),
  "Set CLONETUBE_E2E_ORIGIN and CLONETUBE_E2E_FIXTURE, or a verification flag and CLONETUBE_E2E_SOCIAL_STATE");
const { chromium } = createRequire(import.meta.url)(playwrightModule ?? "playwright");
const browser = await chromium.launch({
  executablePath, channel, args: ["--autoplay-policy=document-user-activation-required"],
});
const prefix = "/api/v1";
const csrfTokens = new WeakMap();
const syntheticPng = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAEAAAAAgCAIAAAAt/+nTAAAAGnRFWHRGaXh0dXJlAFNZTlRIRVRJQ19NRVRBREFUQSnRSDgAAABOSURBVHic7c9RCQAgFMDAF8lu5rSTIfw4hMEC3Gbt83XDBQ1oQQNa0IAWNKAFDWhBA1rQgBY0oAUNaEEDWtCAFjSgBQ1oQQNa0IAWPHYBURWApuWWRscAAAAASUVORK5CYII=",
  "base64",
);
const rootText = "Как выставить экспозицию в сумерках?";
const replyText = "Я начал с короткой выдержки и проверил гистограмму.";
const htmlText = "<b>Текст без HTML-разметки</b>";
const savedName = "Лаборатория света";
const savedDescription = "Разбираем свет, цвет и композицию на синтетических сценах.";

async function api(context, path, { method = "GET", status = 200, data, contentType } = {}) {
  const headers = {};
  if (method !== "GET") {
    if (!csrfTokens.has(context)) {
      csrfTokens.set(context, (await api(context, "/auth/csrf")).csrf_token);
    }
    headers.Origin = origin;
    headers["X-CSRF-Token"] = csrfTokens.get(context);
    if (contentType) headers["Content-Type"] = contentType;
  }
  const response = await context.request.fetch(prefix + path, {
    method, headers, data, maxRedirects: 0,
  });
  assert.equal(response.status(), status, `${method} ${path}`);
  if (status === 204) return null;
  if (response.headers()["content-type"]?.startsWith("application/json")) return response.json();
  return response.body();
}

async function addAccount(context, name) {
  const password = randomBytes(20).toString("hex");
  await api(context, "/auth/register", {
    method: "POST", status: 201, data: { username: name, email: `${name}@example.test`, password },
  });
  await new Promise((resolve) => setTimeout(resolve, 150));
  return password;
}

async function signIn(context, name, password) {
  await api(context, "/auth/login", {
    method: "POST", data: { identifier: name, password },
  });
  await new Promise((resolve) => setTimeout(resolve, 150));
  csrfTokens.delete(context);
}

async function upload(owner, title, visibility, data) {
  const result = await api(owner, "/me/videos", {
    method: "POST", status: 201, data: { title, visibility, description: "Синтетическая демонстрационная запись." },
  });
  await api(owner, `/me/videos/${result.id}/source`, {
    method: "PUT", status: 202, data, contentType: "application/octet-stream",
  });
  return result.id;
}

async function waitReady(owner, ids) {
  const waiting = new Set(ids);
  const deadline = Date.now() + 180_000;
  while (waiting.size && Date.now() < deadline) {
    for (const id of waiting) {
      const current = await api(owner, `/me/videos/${id}`);
      assert.notEqual(current.status, "FAILED", current.failure_code);
      if (current.status === "READY") waiting.delete(id);
    }
    if (waiting.size) await new Promise((resolve) => setTimeout(resolve, 750));
  }
  assert.equal(waiting.size, 0, "Synthetic MP4 did not reach READY");
}

async function watchRequests(page, suffix, method, status) {
  const response = await page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith(suffix) &&
    response.request().method() === method);
  assert.equal(response.status(), status, `${method} ${suffix}`);
  return response;
}

async function action(page, button, suffix, method, status) {
  const [response] = await Promise.all([
    watchRequests(page, suffix, method, status),
    button.click(),
  ]);
  return response;
}

async function checkAutoplayAndKeyboard(page, videoId) {
  // Waiting via a console event avoids Playwright evaluations that can activate the document.
  await page.addInitScript(() => {
    new MutationObserver((_, observer) => {
      if (document.querySelector(".hls-player__start")) {
        observer.disconnect();
        console.log("qa-autoplay-fallback");
      }
    }).observe(document, { childList: true, subtree: true });
  });
  const fallback = page.waitForEvent("console", { predicate: (message) => message.text() === "qa-autoplay-fallback" });
  await page.goto(`/watch/${videoId}`);
  await fallback;
  const player = page.getByRole("region", { name: "Видеоплеер" });
  const play = player.getByRole("button", { name: "Воспроизвести видео" });
  const video = player.locator("video");
  await play.waitFor();
  if (screenshots) await page.screenshot({ path: join(screenshots, "watch-autoplay-light-1440.png") });
  assert.equal((await play.textContent()).trim(), "");
  assert.equal(await play.locator("svg").count(), 1);
  const centers = await Promise.all([play.boundingBox(), video.boundingBox()]);
  assert.ok(centers[0].width >= 44 && centers[0].height >= 44);
  for (const [axis, dimension] of [["x", "width"], ["y", "height"]]) {
    const [button, picture] = centers.map((rect) => rect[axis] + rect[dimension] / 2);
    assert.ok(Math.abs(button - picture) < 3, `Play is not centered on ${axis}`);
  }
  assert.equal(await video.evaluate((media) => media.paused && !media.muted), true);
  await play.press("Enter");
  await page.waitForFunction(() => document.querySelector("video")?.currentTime > 0.2);
  await play.waitFor({ state: "hidden" });
  assert.equal(await video.evaluate((media) => media.muted), false);

  await player.press("Space");
  assert.equal(await video.evaluate((media) => media.paused), true);
  const position = await video.evaluate((media) => media.currentTime);
  await player.press("ArrowRight");
  assert.ok(Math.abs(await video.evaluate((media) => media.currentTime) - position - 5) < 0.2);
  await player.press("ArrowLeft");
  assert.ok(Math.abs(await video.evaluate((media) => media.currentTime) - position) < 0.2);
  const volume = await video.evaluate((media) => media.volume);
  await player.press("ArrowDown");
  assert.ok(await video.evaluate((media) => media.volume) < volume);
  await player.press("ArrowUp");
  assert.ok(Math.abs(await video.evaluate((media) => media.volume) - volume) < 0.001);
  await player.press("m");
  assert.equal(await video.evaluate((media) => media.muted), true);
  await player.press("m");
  assert.equal(await video.evaluate((media) => media.muted), false);
  await player.press("f");
  await page.waitForFunction(() => document.fullscreenElement !== null);
  await page.keyboard.press("f");
  await page.waitForFunction(() => document.fullscreenElement === null);
  await player.press("Enter");
  assert.equal(await video.evaluate((media) => media.paused), false);
  await player.press("Enter");
  assert.equal(await video.evaluate((media) => media.paused), true);
  await video.focus();
  assert.equal(await video.evaluate((media) => document.activeElement === media), true);
  for (const key of ["Space", "Enter"]) {
    await page.keyboard.press(key);
    assert.equal(await video.evaluate((media) => media.paused), false, `${key} on the video should play once`);
    await page.keyboard.press(key);
    assert.equal(await video.evaluate((media) => media.paused), true, `${key} on the video should pause once`);
  }
  const beforeVolume = await video.evaluate((media) => media.volume);
  await player.getByRole("button", { name: "Настройки", exact: true }).press("Enter");
  await player.getByRole("menuitem", { name: "Качество", exact: true }).waitFor();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  const quality = player.getByRole("menu", { name: "Качество", exact: true });
  const automatic = quality.getByRole("menuitemradio", { name: "Авто", exact: true });
  const manual = quality.getByRole("menuitemradio").nth(1);
  const manualName = (await manual.textContent()).trim();
  const qualityEntry = player.getByRole("menu", { name: "Настройки", exact: true })
    .getByRole("menuitem", { name: "Качество", exact: true });
  assert.equal(await automatic.getAttribute("aria-checked"), "true");
  await page.keyboard.press("ArrowDown");
  assert.equal(await automatic.getAttribute("aria-checked"), "true");
  assert.equal(await video.evaluate((media) => media.volume), beforeVolume);
  await page.keyboard.press("Enter");
  assert.equal(await qualityEntry.locator("small").textContent(), manualName);
  assert.ok(await qualityEntry.evaluate((element) => element === document.activeElement));
  await page.keyboard.press("Enter");
  assert.equal(await manual.getAttribute("aria-checked"), "true");
  assert.equal(await automatic.getAttribute("aria-checked"), "false");
  await page.keyboard.press("ArrowUp");
  await page.keyboard.press("Enter");
  assert.equal(await qualityEntry.locator("small").textContent(), "Авто");
  await page.keyboard.press("Enter");
  assert.equal(await automatic.getAttribute("aria-checked"), "true");
  assert.equal(await video.evaluate((media) => media.volume), beforeVolume);
  await page.keyboard.press("Escape");
  await quality.waitFor({ state: "hidden" });
  console.log("Guest HLS, central Play with sound, keyboard playback/seek/audio/fullscreen passed");
}

async function checkThemesAndLayout(page, screen) {
  for (const theme of ["light", "dark"]) {
    await page.emulateMedia({ colorScheme: theme });
    const colors = await page.locator("body").evaluate((body) => {
      const style = getComputedStyle(body);
      const level = (value) => value.match(/\d+/g).slice(0, 3).map(Number)
        .reduce((sum, channel) => sum + channel, 0);
      return { foreground: level(style.color), background: level(style.backgroundColor) };
    });
    assert.equal(colors.background < colors.foreground, theme === "dark");
    for (const [width, height] of [[390, 840], [1440, 980], [2560, 1080]]) {
      await page.setViewportSize({ width, height });
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
        `${screen} ${theme} overflow at ${width}px`);
      if (screen === "watch") {
        const frame = await page.locator(".hls-player__frame").boundingBox();
        if (width >= 1024) {
          assert.ok(frame.height <= height * 0.67 + 1, "UI-12 desktop height cap");
          assert.ok((await page.locator(".watch-related").boundingBox()).x > frame.x + frame.width);
        } else {
          assert.ok((await page.locator(".watch-related").boundingBox()).y > frame.y + frame.height);
        }
      }
      if (screenshots && width !== 2560) {
        await page.evaluate(() => {
          document.activeElement?.blur();
          window.scrollTo({ top: 0, left: 0, behavior: "instant" });
        });
        await page.screenshot({ path: join(screenshots, `${screen}-${theme}-${width}.png`), fullPage: true });
      }
    }
  }
  await page.emulateMedia({ colorScheme: "light" });
  await page.setViewportSize({ width: 1440, height: 980 });
}

async function checkPersisted(context, state) {
  const detail = await api(context, `/videos/${state.videoId}`);
  assert.equal(detail.like_count, 1);
  assert.equal(detail.comment_count, 2);
  assert.equal(detail.my_reaction, null);
  const channel = await api(context, `/channels/${state.ownerName}`);
  assert.equal(channel.display_name, savedName);
  assert.equal(channel.description, savedDescription);
  assert.equal(channel.subscriber_count, 1);
  for (const url of [channel.avatar_url, channel.banner_url]) {
    assert(url?.startsWith(prefix));
    const jpeg = await api(context, url.slice(prefix.length));
    assert.equal(jpeg.subarray(0, 2).toString("hex"), "ffd8");
  }
  const comments = await api(context, `/videos/${state.videoId}/comments`);
  assert(comments.items.some((item) => item.content === htmlText));
  const root = comments.items.find((item) => item.id === state.rootId);
  assert.deepEqual([root.deleted, root.author, root.content, root.reply_count], [true, null, null, 1]);
  const replies = await api(context, `/videos/${state.videoId}/comments/${state.rootId}/replies`);
  assert.equal(replies.items.length, 1);
  assert.equal(replies.items[0].content, replyText);
}

try {
  const guest = await browser.newContext({ baseURL: origin, viewport: { width: 1440, height: 980 } });
  if (verifyRedeploy || verifyPlayer) {
    const state = JSON.parse(await readFile(statePath, "utf8"));
    if (verifyRedeploy) {
      await checkPersisted(guest, state);
      console.log("Reactions, comment tombstone, channel profile, subscriptions and both images survived redeploy");
    } else {
      await checkAutoplayAndKeyboard(await guest.newPage(), state.videoId);
    }
  } else {
    if (screenshots) await mkdir(screenshots, { recursive: true });
    const tag = randomBytes(5).toString("hex");
    const ownerName = `qa_creator_${tag}`;
    const viewerName = `qa_user_${tag}`;
    const owner = await browser.newContext({ baseURL: origin, viewport: { width: 1440, height: 980 } });
    const ownerPassword = await addAccount(owner, ownerName);
    await signIn(owner, ownerName, ownerPassword);
    const viewerPassword = await addAccount(guest, viewerName);
    const content = await readFile(fixture);
    const videoTitle = `Урок экспозиции ${tag}`;
    const publicId = await upload(owner, videoTitle, "PUBLIC", content);
    const otherId = await upload(owner, "Композиция в движении", "PUBLIC", content);
    const personalId = await upload(owner, "Закрытый контрольный ролик", "PRIVATE", content);
    await waitReady(owner, [publicId, otherId, personalId]);
    const videoPath = `/videos/${publicId}`;
    const commentsPath = videoPath + "/comments";
    const root = await api(owner, commentsPath, {
      method: "POST", data: { content: rootText }, status: 201,
    });
    const guestPage = await guest.newPage();
    const errors = [];
    guestPage.on("pageerror", (error) => errors.push(error.message));
    for (const route of ["/", `/search?${new URLSearchParams({ q: videoTitle })}`]) {
      for (const kind of ["catalog-avatar", "catalog-channel"]) {
        await guestPage.goto(route);
        const card = guestPage.locator(".catalog-item").filter({ hasText: videoTitle });
        await card.locator(`a.${kind}[href="/channel/${ownerName}"]`).click();
        await guestPage.waitForURL(`**/channel/${ownerName}`);
        await guestPage.getByRole("heading", { name: ownerName }).waitFor();
      }
    }
    await checkAutoplayAndKeyboard(guestPage, publicId);

    await guestPage.getByRole("link", { name: /^Войти, чтобы оценить: Нравится/ }).click();
    await guestPage.waitForURL(/\/login\?next=/);
    await guestPage.locator('input[name="identifier"]').fill(viewerName);
    await guestPage.locator('input[name="password"]').fill(viewerPassword);
    await action(guestPage, guestPage.locator('main form button[type="submit"]'), "/auth/login", "POST", 200);
    await guestPage.waitForURL(`**/watch/${publicId}`);
    csrfTokens.delete(guest);
    const like = guestPage.getByRole("button", { name: /^Нравится,/ });
    const dislike = guestPage.getByRole("button", { name: "Не нравится" });
    await action(guestPage, like, "/reaction", "PUT", 200);
    await guestPage.getByRole("button", { name: "Нравится, 1", pressed: true }).waitFor();
    await action(guestPage, dislike, "/reaction", "PUT", 200);
    await guestPage.getByRole("button", { name: "Не нравится", pressed: true }).waitFor();
    await guestPage.getByRole("button", { name: "Нравится, 0", pressed: false }).waitFor();
    await action(guestPage, dislike, "/reaction", "DELETE", 200);
    await guestPage.getByRole("button", { name: "Не нравится", pressed: false }).waitFor();
    await action(guestPage, like, "/reaction", "PUT", 200);
    await guestPage.getByRole("button", { name: "Нравится, 1", pressed: true }).waitFor();

    const input = guestPage.getByRole("textbox", { name: "Текст комментария" });
    const video = guestPage.locator("video");
    await video.waitFor();
    await video.evaluate((media) => media.pause());
    const before = await video.evaluate((media) => [media.currentTime, media.volume, media.muted]);
    await input.fill("начало");
    for (const key of ["Space", "m", "f", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Enter"]) {
      await input.press(key);
    }
    assert.equal(await video.evaluate((media) => media.paused), true);
    assert.deepEqual(await video.evaluate((media) => [media.currentTime, media.volume, media.muted]), before);
    assert.equal(await guestPage.evaluate(() => document.fullscreenElement), null);
    assert.match(await input.inputValue(), / mf/);
    await input.fill(htmlText);
    await action(guestPage, guestPage.getByRole("button", { name: "Оставить комментарий" }), commentsPath, "POST", 201);
    await guestPage.getByText(htmlText, { exact: true }).waitFor();
    assert.equal(await guestPage.locator(".comment-text b").count(), 0);
    const firstThread = guestPage.locator(".comment-thread").filter({ hasText: rootText });
    assert.equal(await firstThread.getByLabel("Действия комментария").count(), 0);
    await firstThread.locator(".comment-row").first().hover();
    await firstThread.getByRole("button", { name: "Ответить" }).click();
    await guestPage.getByRole("textbox", { name: "Текст ответа" }).fill(replyText);
    await action(guestPage, guestPage.getByRole("button", { name: "Отправить ответ" }), "/replies", "POST", 201);
    await firstThread.getByText(replyText).waitFor();
    await firstThread.getByRole("button", { name: "Скрыть ответы" }).click();
    await firstThread.getByText(replyText).waitFor({ state: "hidden" });
    await firstThread.getByRole("button", { name: "Показать ответы" }).click();
    await firstThread.getByText(replyText).waitFor();

    await action(guestPage, guestPage.getByRole("button", { name: "Подписаться" }), "/subscription", "PUT", 200);
    await guestPage.getByRole("button", { name: "Отписаться" }).waitFor();
    await checkThemesAndLayout(guestPage, "watch");
    await guestPage.locator(`.watch-channel a[href="/channel/${ownerName}"]`).first().click();
    await guestPage.waitForURL(`**/channel/${ownerName}`);
    await guestPage.locator(`main a[href="/watch/${publicId}"]`).first().waitFor();
    assert.equal(await guestPage.locator(`main a[href="/watch/${personalId}"]`).count(), 0);
    assert.equal(await guestPage.getByRole("button", { name: "Редактировать канал" }).count(), 0);
    await action(guestPage, guestPage.getByRole("button", { name: "Отписаться" }), "/subscription", "DELETE", 200);
    await guestPage.getByRole("button", { name: "Подписаться" }).waitFor();
    await action(guestPage, guestPage.getByRole("button", { name: "Подписаться" }), "/subscription", "PUT", 200);
    await guestPage.getByRole("button", { name: "Отписаться" }).waitFor();

    const ownerPage = await owner.newPage();
    ownerPage.on("pageerror", (error) => errors.push(error.message));
    await ownerPage.goto(`/channel/${ownerName}`);
    const edit = ownerPage.getByRole("button", { name: "Редактировать канал" });
    await edit.waitFor();
    assert.equal(await ownerPage.getByRole("button", { name: "Подписаться" }).count(), 0);
    await edit.click();
    await ownerPage.getByLabel("Отображаемое имя").fill("Несохранённое имя");
    await ownerPage.getByRole("button", { name: "Отмена", exact: true }).click();
    await ownerPage.getByRole("heading", { name: ownerName }).waitFor();
    await edit.click();
    assert.equal(await ownerPage.getByLabel("Отображаемое имя").inputValue(), ownerName);
    await ownerPage.getByLabel("Отображаемое имя").fill(savedName);
    await ownerPage.getByLabel("Описание", { exact: true }).fill(savedDescription);
    for (const label of ["Аватар", "Баннер"]) {
      await ownerPage.getByLabel(label, { exact: true }).setInputFiles({
        name: "qa-synthetic.png", mimeType: "image/png", buffer: syntheticPng,
      });
    }
    await ownerPage.waitForFunction(() => {
      const previews = [...document.querySelectorAll(".channel-image-preview")];
      return previews.length === 2 && previews.every((image) =>
        image.src.startsWith("data:image/png;") && image.complete && image.naturalWidth > 0);
    });
    await checkThemesAndLayout(ownerPage, "channel-edit");
    // The preceding burst includes ten CSRF grants across this client IP.
    // Leave capacity for the profile and both sequential image mutations.
    await new Promise((resolve) => setTimeout(resolve, 8_000));
    await Promise.all([
      watchRequests(ownerPage, "/me/channel", "PATCH", 200),
      watchRequests(ownerPage, "/me/channel/avatar", "PUT", 200),
      watchRequests(ownerPage, "/me/channel/banner", "PUT", 200),
      ownerPage.getByRole("button", { name: "Сохранить", exact: true }).click(),
    ]);
    await ownerPage.getByRole("heading", { name: savedName }).waitFor();
    await guestPage.reload();
    await guestPage.getByRole("heading", { name: savedName }).waitFor();
    await guestPage.getByText(savedDescription).waitFor();
    await guestPage.waitForFunction((username) => ["avatar", "banner"].every((kind) =>
      [...document.images].some((image) =>
        (image.getAttribute("src") ?? "").startsWith(`/api/v1/channels/${username}/${kind}`) &&
        image.complete && image.naturalWidth > 0)), ownerName);
    await checkThemesAndLayout(guestPage, "channel");

    const nav = guestPage.getByRole("navigation", { name: "Основная навигация" });
    await nav.getByRole("link", { name: "Подписки", exact: true }).click();
    await guestPage.waitForURL("**/subscriptions");
    await guestPage.getByRole("heading", { name: "Подписки" }).waitFor();
    await guestPage.getByRole("list", { name: "Подписанные каналы" }).getByRole("link", { name: savedName }).waitFor();
    await guestPage.getByRole("region", { name: savedName }).getByRole("link", { name: videoTitle }).waitFor();
    await checkThemesAndLayout(guestPage, "subscriptions");

    await ownerPage.goto(`/watch/${publicId}`);
    const ownerThread = ownerPage.locator(".comment-thread").filter({ hasText: rootText });
    await ownerThread.getByLabel("Действия комментария").click();
    await action(ownerPage, ownerThread.getByRole("button", { name: "Удалить", exact: true }),
      `${commentsPath}/${root.id}`, "DELETE", 200);
    await ownerPage.locator(`#comment-${root.id}`).getByText("Комментарий удалён").waitFor();
    await guestPage.goto(`/watch/${publicId}`);
    await guestPage.getByText(htmlText, { exact: true }).waitFor();
    assert.equal(await guestPage.getByText(rootText, { exact: true }).count(), 0);
    const guestThread = guestPage.locator(`.comment-thread:has(> #comment-${root.id})`);
    await guestThread.getByRole("button", { name: /^Показать ответы/ }).click();
    await guestThread.getByText(replyText, { exact: false }).waitFor();
    assert.equal(await guestPage.locator(`.watch-related a[href="/watch/${otherId}"]`).count() > 0, true);
    assert.deepEqual(errors, []);
    const state = { videoId: publicId, ownerName, rootId: root.id };
    const freshGuest = await browser.newContext({ baseURL: origin });
    await checkPersisted(freshGuest, state);
    if (statePath) await writeFile(statePath, JSON.stringify(state) + "\n");
    console.log("Login return, reactions, secure comments/replies, hidden thread, channel, subscription, editing, uploads and layouts passed");
  }
} finally {
  await browser.close();
}
