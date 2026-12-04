// Run against a deployed instance with a public synthetic READY video at least 7 seconds long.
// Use two or more authorized HLS variants. The retry check aborts the master request.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

async function openSettings(player, name) {
  const trigger = player.getByRole("button", { name: "Настройки", exact: true });
  if (await trigger.getAttribute("aria-expanded") !== "true") {
    await player.hover();
    await trigger.click();
  }
  const submenu = player.getByRole("menuitem", { name, exact: true });
  if (await submenu.count()) await submenu.click();
  return player.getByRole("menu", { name, exact: true });
}

async function chooseSetting(player, name, value) {
  const menu = await openSettings(player, name);
  await menu.getByRole("menuitemradio", { name: value, exact: true }).click();
  const entry = player.getByRole("menu", { name: "Настройки", exact: true })
    .getByRole("menuitem", { name, exact: true });
  await entry.getByText(value, { exact: true }).waitFor();
  assert.equal(await player.getByRole("button", { name: "Настройки", exact: true }).getAttribute("aria-expanded"), "true");
  assert.ok(await entry.evaluate((element) => document.activeElement === element));
}

function chooseQuality(player, variant) {
  return chooseSetting(player, "Качество", variant ? `${variant.width}×${variant.height}` : "Авто");
}

async function verifyWatchLayout(page, { vertical = false } = {}) {
  const video = page.locator(".hls-player video");
  await page.waitForFunction(() => document.querySelector(".hls-player video")?.readyState >= 2);
  for (const [width, height] of [[1920, 1080], [2560, 1080], [3440, 1440], [390, 844]]) {
    await page.setViewportSize({ width, height });
    const bounds = await video.evaluate((element) => {
      const rect = (selector) => document.querySelector(selector).getBoundingClientRect();
      const frame = rect(".hls-player__frame");
      const picture = element.getBoundingClientRect();
      return {
        width: frame.width,
        height: frame.height,
        mainWidth: rect(".watch-main").width,
        title: rect(".watch-main h1").bottom,
        author: rect(".watch-channel").bottom,
        description: rect(".watch-description p").top,
        lineHeight: parseFloat(getComputedStyle(document.querySelector(".watch-description p")).lineHeight),
        overflow: document.documentElement.scrollWidth > innerWidth,
        pictureFitsFrame: picture.width <= frame.width + 1 && picture.height <= frame.height + 1,
        objectFit: getComputedStyle(element).objectFit,
        portrait: element.videoHeight > element.videoWidth,
        ranges: [".hls-player__seek", ".hls-player__volume"].map((selector) => {
          const range = document.querySelector(selector);
          const css = getComputedStyle(range);
          return [css.appearance, css.getPropertyValue("--range-track-size").trim(), range.getBoundingClientRect().height];
        }),
        timeReadable: rect(".hls-player__time").right < rect(".hls-player__settings-trigger").left
          && getComputedStyle(document.querySelector(".hls-player__time")).fontVariantNumeric.includes("tabular-nums"),
        icons: [...document.querySelectorAll(".hls-player__control svg")].map((svg) => svg.getBoundingClientRect().width),
      };
    });
    const scenario = `${width}×${height} ${vertical ? "portrait" : "landscape"}`;
    assert.equal(bounds.overflow, false, scenario);
    assert.equal(bounds.pictureFitsFrame, true, scenario);
    assert.equal(bounds.objectFit, "contain", scenario);
    assert.equal(bounds.portrait, vertical, scenario);
    assert.deepEqual(bounds.ranges.map(([appearance, track]) => [appearance, track]), [["none", "4px"], ["none", "3px"]], scenario);
    assert.ok(bounds.ranges.every(([, , hitArea]) => hitArea >= 20), scenario);
    assert.equal(bounds.timeReadable, true, scenario);
    assert.ok(bounds.icons.every((size) => size === (width < 480 ? 20 : 22)), scenario);
    assert.ok(Math.abs(bounds.width - bounds.mainWidth) < 1, scenario);
    if (width >= 1024) {
      assert.ok(bounds.height <= height * 0.67 + 1, `${scenario}: frame height ${bounds.height}px`);
      assert.ok(bounds.title <= height && bounds.author <= height &&
        bounds.description + bounds.lineHeight <= height, `${scenario}: watch metadata below viewport`);
    } else {
      assert.ok(Math.abs(bounds.height - bounds.width * 9 / 16) < 1, scenario);
    }
    console.log(`${scenario}: frame ${Math.round(bounds.width)}×${Math.round(bounds.height)}, first description line at ${Math.round(bounds.description)}px`);
  }
}

async function verifyFullscreen(page) {
  await page.setViewportSize({ width: 2560, height: 1080 });
  const player = page.getByRole("region", { name: "Видеоплеер" });
  await player.press("f");
  await page.waitForFunction(() => {
    const element = document.fullscreenElement;
    if (!element?.matches(".hls-player")) return false;
    const { width, height } = element.getBoundingClientRect();
    return Math.abs(width - innerWidth) < 1 && Math.abs(height - innerHeight) < 1 &&
      document.activeElement === element;
  });
  const menu = player.getByRole("menu", { name: "Скорость", exact: true });
  await chooseSetting(player, "Скорость", "1.25×");
  assert.equal(await player.locator("video").evaluate((video) => video.playbackRate), 1.25);
  await chooseSetting(player, "Скорость", "Обычная (1×)");
  await page.keyboard.press("Escape");
  await menu.waitFor({ state: "hidden" });
  if (!await player.evaluate((element) => document.fullscreenElement === element)) {
    await player.press("f");
    await page.waitForFunction(() => document.fullscreenElement?.matches(".hls-player"));
  }
  await openSettings(player, "Скорость");
  await page.evaluate(() => document.exitFullscreen());
  await menu.waitFor({ state: "hidden" });
  assert.equal(await player.getByRole("button", { name: "Настройки" }).getAttribute("aria-expanded"), "false");
  await player.press("f");
  await page.waitForFunction(() => document.fullscreenElement?.matches(".hls-player"));
  await player.press("f");
  await page.waitForFunction(() => document.fullscreenElement === null &&
    document.activeElement === document.querySelector(".hls-player"));
}

async function verifyAudioFixture(chromium, origin, id) {
  const launch = (policy) => chromium.launch({
    executablePath: process.env.CLONETUBE_CHROMIUM,
    args: [`--autoplay-policy=${policy}`],
  });
  const url = `${origin}/watch/${encodeURIComponent(id)}`;
  const allowed = await launch("no-user-gesture-required");
  try {
    const page = await allowed.newPage();
    const response = await page.request.get(`${origin}/api/v1/videos/${encodeURIComponent(id)}`);
    assert.equal(response.status(), 200);
    const { duration_ms: duration, variants } = await response.json();
    assert.equal(duration, 5733);
    assert.deepEqual(variants.map(({ label }) => label), ["494x360", "988x720", "1482x1080"]);
    await page.goto(url);
    const video = page.locator("video");
    await page.waitForFunction(() => document.querySelector("video")?.currentTime > 0.2);
    assert.equal(await video.evaluate((element) => element.muted), false);
    for (const variant of variants) {
      await page.goto(url);
      await page.waitForFunction(() => document.querySelector("video")?.readyState >= 2);
      await chooseQuality(page.getByRole("region", { name: "Видеоплеер" }), variant);
      await page.waitForFunction(({ width, height }) => {
        const element = document.querySelector("video");
        return element?.videoWidth === width && element.videoHeight === height && element.currentTime > 0.2;
      }, variant);
      const actualDuration = await video.evaluate((element) => element.duration);
      assert.ok(Math.abs(actualDuration - duration / 1000) < 0.10, `${variant.label}: ${actualDuration}s`);
    }
  } finally {
    await allowed.close();
  }

  const restricted = await launch("document-user-activation-required");
  try {
    const page = await restricted.newPage();
    // Observe the fallback before issuing Playwright evaluations, which can activate the document.
    await page.addInitScript(() => {
      const observer = new MutationObserver(() => {
        if (document.querySelector(".hls-player__start")) {
          observer.disconnect();
          console.log("autoplay fallback rendered");
        }
      });
      observer.observe(document, { childList: true, subtree: true });
    });
    const fallback = page.waitForEvent("console", {
      predicate: (message) => message.text() === "autoplay fallback rendered",
    });
    await page.goto(url);
    await fallback;
    const video = page.locator("video");
    const start = page.getByRole("button", { name: "Воспроизвести видео" });
    await start.waitFor();
    assert.equal(await video.evaluate((element) => element.paused && !element.muted), true);
    await start.press("Enter");
    await page.waitForFunction(() => document.querySelector("video")?.currentTime > 0.2);
    await start.waitFor({ state: "hidden" });
    assert.equal(await video.evaluate((element) => element.muted), false);
  } finally {
    await restricted.close();
  }
  console.log("Audio fixture: API and browser durations agree in every variant; autoplay and keyboard fallback passed");
}

export async function verifyPlayback(page, variants) {
  const player = page.getByRole("region", { name: "Видеоплеер" });
  const video = player.locator("video");
  await page.waitForFunction(() => document.querySelector("video")?.readyState >= 2);
  const quality = await openSettings(player, "Качество");
  assert.equal(await page.getByRole("combobox", { name: "Качество" }).count(), 0);
  assert.deepEqual((await quality.getByRole("menuitemradio").allTextContents()).map((value) => value.trim()),
    ["Авто", ...variants.map(({ width, height }) => `${width}×${height}`)]);
  assert.equal(await quality.getByRole("menuitemradio", { name: "Авто" }).getAttribute("aria-checked"), "true");
  await page.keyboard.press("ArrowUp");
  assert.equal(await video.evaluate((element) => element.volume), 0.5,
    "Navigation inside the quality menu leaves player volume unchanged");
  await quality.getByRole("menuitem", { name: "Назад к настройкам" }).click();
  await chooseSetting(player, "Скорость", "1.25×");
  await openSettings(player, "Качество");

  const videoDuration = await video.evaluate((element) => element.duration);
  assert.ok(videoDuration >= 6.8, `Expected at least 7 seconds of synthetic video, got ${videoDuration}`);
  await video.evaluate(async (element) => {
    element.muted = true;
    await element.play();
    element.currentTime = 2;
  });
  await page.waitForFunction(() => document.querySelector("video")?.currentTime > 2.2);

  const width = await video.evaluate((element) => element.videoWidth);
  const manual = variants.find((variant) => variant.width !== width);
  assert.ok(manual, "The fixture must provide variant widths that differ");
  const playlist = new URL(manual.playlist_url, page.url());
  const segmentPrefix = new URL("./", playlist).href;
  const segment = page.waitForResponse((response) => response.url().startsWith(segmentPrefix)
    && response.url().endsWith(".ts") && response.status() === 200);
  const beforeSwitch = await video.evaluate((element) => element.currentTime);
  await chooseQuality(player, manual);
  assert.equal((await segment).headers()["cache-control"], "private, no-store");
  await page.waitForFunction(({ width, beforeSwitch }) => {
    const video = document.querySelector("video");
    return video && !video.paused && video.videoWidth === width && video.currentTime > beforeSwitch + 0.15;
  }, { width: manual.width, beforeSwitch });
  assert.ok(await video.evaluate((element) => element.currentTime) < beforeSwitch + 1.5,
    "A short seek should render the new quality without waiting for the next segment boundary");
  assert.deepEqual(await video.evaluate(({ playbackRate, volume, muted }) => [playbackRate, volume, muted]),
    [1.25, 0.5, true]);

  const pausedAt = await video.evaluate((element) => {
    element.pause();
    return element.currentTime;
  });
  const alternate = variants.find((variant) => variant.width !== manual.width);
  const alternatePrefix = new URL("./", new URL(alternate.playlist_url, page.url())).href;
  const alternateSegment = page.waitForResponse((response) => response.url().startsWith(alternatePrefix)
    && response.url().endsWith(".ts") && response.status() === 200);
  await chooseQuality(player, alternate);
  await alternateSegment;
  assert.ok(await video.evaluate((element) => element.paused));
  assert.ok(Math.abs(await video.evaluate((element) => element.currentTime) - pausedAt) < 0.25);
  await video.evaluate((element) => element.play());
  await page.waitForFunction((width) => {
    const video = document.querySelector("video");
    return video && video.readyState >= 2 && video.videoWidth === width;
  }, alternate.width);
  await chooseQuality(player);
  await page.keyboard.press("Escape");
  for (const key of ["Space", "Enter"]) {
    await video.press(key);
    assert.ok(await video.evaluate((element) => element.paused), `${key} pauses once when video has focus`);
    await video.press(key);
    assert.equal(await video.evaluate((element) => element.paused), false, `${key} resumes once when video has focus`);
  }
}

async function verifySettingsAndShortcuts(page, watchUrl) {
  await page.goto(watchUrl);
  const player = page.getByRole("region", { name: "Видеоплеер" });
  const video = player.locator("video");
  await page.waitForFunction(() => document.querySelector("video")?.readyState >= 2);
  await video.evaluate((element) => { element.pause(); element.currentTime = 1; });
  const volumeControl = player.getByRole("slider", { name: "Громкость" });
  assert.deepEqual(await video.evaluate(({ volume, muted }) => [volume, muted]), [0.5, false]);
  assert.equal(await page.evaluate(() => document.activeElement === document.body), true);
  await page.keyboard.press("Space");
  assert.equal(await video.evaluate(({ paused }) => paused), false);
  await page.keyboard.press("Space");
  assert.equal(await video.evaluate(({ paused }) => paused), true);
  await video.evaluate((element) => { element.currentTime = 1; });
  await page.keyboard.press("ArrowRight");
  assert.ok(Math.abs(await video.evaluate(({ currentTime }) => currentTime) - 6) < 0.1);
  await page.keyboard.press("ArrowLeft");
  assert.ok(Math.abs(await video.evaluate(({ currentTime }) => currentTime) - 1) < 0.1);
  await page.keyboard.press("ArrowUp");
  assert.equal(await video.evaluate(({ volume }) => volume), 0.6);
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("m");
  assert.deepEqual(await video.evaluate(({ volume, muted }) => [volume, muted]), [0.5, true]);
  assert.equal(await volumeControl.inputValue(), "0");
  await page.keyboard.press("m");
  assert.equal(await volumeControl.inputValue(), "0.5");
  await page.keyboard.press("f");
  await page.waitForFunction(() => document.fullscreenElement?.matches(".hls-player"));
  await page.keyboard.press("f");
  await page.waitForFunction(() => !document.fullscreenElement);
  await page.keyboard.press("Control+m");
  assert.equal(await video.evaluate(({ muted }) => muted), false);
  await player.press("ArrowRight");
  assert.ok(Math.abs(await video.evaluate(({ currentTime }) => currentTime) - 6) < 0.1,
    "The focused player must seek five seconds only once");
  await player.press("ArrowLeft");

  const speed = await openSettings(player, "Скорость");
  const rates = ["0.25×", "0.5×", "0.75×", "Обычная (1×)", "1.25×", "1.5×", "1.75×", "2×"];
  assert.deepEqual(await speed.getByRole("menuitemradio").allTextContents(), rates);
  for (const [index, name] of rates.entries()) {
    await chooseSetting(player, "Скорость", name);
    await openSettings(player, "Скорость");
    const option = speed.getByRole("menuitemradio", { name, exact: true });
    assert.equal(await option.getAttribute("aria-checked"), "true");
    const state = await video.evaluate(({ playbackRate, paused, currentTime }) => [playbackRate, paused, currentTime]);
    assert.deepEqual(state.slice(0, 2), [(index + 1) / 4, true]);
    assert.ok(Math.abs(state[2] - 1) < 0.1);
  }
  const trigger = player.getByRole("button", { name: "Настройки" });
  await page.keyboard.press("Escape");
  assert.equal(await trigger.getAttribute("aria-expanded"), "false");
  assert.ok(await trigger.evaluate((element) => document.activeElement === element));

  const search = page.getByRole("searchbox", { name: "Поиск видео" });
  await search.press("Space");
  await search.press("m");
  await search.press("f");
  await search.press("ArrowLeft");
  await search.press("ArrowRight");
  assert.equal(await search.inputValue(), " mf");
  assert.equal(await video.evaluate(({ muted, volume }) => !muted && volume === 0.5), true);
  assert.equal(await page.evaluate(() => document.fullscreenElement), null);
  assert.equal(await video.evaluate((element) => element.paused), true);
  await page.evaluate(() => document.activeElement.blur());
  const before = await page.evaluate(() => window.scrollY);
  await page.keyboard.down("Space");
  await page.keyboard.down("Space");
  await page.keyboard.up("Space");
  assert.equal(await video.evaluate((element) => element.paused), false);
  assert.equal(await page.evaluate(() => window.scrollY), before);
  await player.press("Space");
  assert.equal(await video.evaluate((element) => element.paused), true);
  await trigger.press("Space");
  assert.equal(await trigger.getAttribute("aria-expanded"), "true");
  await search.click();
  assert.equal(await trigger.getAttribute("aria-expanded"), "false");
  assert.equal(await video.evaluate((element) => element.paused), true);

  await video.dblclick();
  await page.waitForFunction(() => document.fullscreenElement?.matches(".hls-player"));
  assert.equal(await video.evaluate((element) => element.paused), true);
  await video.dblclick();
  await page.waitForFunction(() => !document.fullscreenElement);
  assert.equal(await video.evaluate((element) => element.paused), true);

  await volumeControl.press("Home");
  assert.deepEqual(await video.evaluate(({ volume, muted }) => [volume, muted]), [0, false]);
  await player.getByRole("button", { name: "Выключить звук" }).press("Enter");
  assert.deepEqual(await video.evaluate(({ volume, muted }) => [volume, muted]), [0, true]);
  await page.reload();
  await page.waitForFunction(() => document.querySelector("video")?.readyState >= 2);
  assert.deepEqual(await video.evaluate(({ volume, muted }) => [volume, muted]), [0, true]);

  await page.goto(`${watchUrl}?playlist=${randomUUID()}`);
  const queue = page.getByRole("region", { name: "Очередь плейлиста" });
  await queue.getByRole("alert").waitFor();
  await video.waitFor();
  assert.equal(await player.getByRole("button", { name: "Предыдущее", exact: true }).count(), 0);
  assert.equal(await player.getByRole("button", { name: "Следующее", exact: true }).count(), 0);
  console.log("Settings menu, all playback speeds, page shortcuts and zero volume/mute after reload passed");
}

async function main() {
  const { CLONETUBE_PLAYER_BASE_URL, CLONETUBE_PLAYER_VIDEO_ID, CLONETUBE_PLAYER_PRIVATE_ID,
    CLONETUBE_PLAYER_VERTICAL_ID, CLONETUBE_PLAYER_AUDIO_ID } = process.env;
  assert.ok(CLONETUBE_PLAYER_BASE_URL && CLONETUBE_PLAYER_VIDEO_ID,
    "Set CLONETUBE_PLAYER_BASE_URL and CLONETUBE_PLAYER_VIDEO_ID to use a synthetic READY fixture");
  const { chromium } = await import(process.env.CLONETUBE_PLAYWRIGHT_MODULE ?? "playwright");
  const browser = await chromium.launch({ executablePath: process.env.CLONETUBE_CHROMIUM });
  try {
    const page = await browser.newPage();
    const origin = new URL(CLONETUBE_PLAYER_BASE_URL).origin;
    const id = encodeURIComponent(CLONETUBE_PLAYER_VIDEO_ID);
    const detail = await page.request.get(`${origin}/api/v1/videos/${id}`);
    assert.equal(detail.status(), 200);
    const { master_url: masterUrl, variants } = await detail.json();
    assert.ok(variants.length >= 2);

    const watchUrl = `${origin}/watch/${id}`;
    assert.equal((await page.goto(watchUrl)).status(), 200);
    await verifyWatchLayout(page);
    await verifyFullscreen(page);
    await verifyPlayback(page, variants);
    assert.equal((await page.reload()).status(), 200);
    assert.equal(page.url(), watchUrl);
    await page.waitForFunction(() => document.querySelector("video")?.readyState >= 2);

    const previous = await page.locator("video").elementHandle();
    await page.locator("a[href='/']").first().click();
    await page.waitForURL(`${origin}/`);
    await previous.waitForElementState("hidden");
    assert.ok(await previous.evaluate((video) => video.paused && !video.hasAttribute("src")));
    await previous.dispose();

    const masterRequest = new URL(masterUrl, origin).href;
    await page.route(masterRequest, (route) => route.abort());
    await page.goto(watchUrl);
    await page.getByRole("alert").filter({ hasText: "Не удалось воспроизвести видео." }).waitFor();
    assert.equal(await page.locator("video").getAttribute("src"), null);
    await page.unroute(masterRequest);
    await page.getByRole("button", { name: "Повторить", exact: true }).click();
    await page.waitForFunction(() => document.querySelector("video")?.readyState >= 2);

    if (CLONETUBE_PLAYER_VERTICAL_ID) {
      await page.goto(`${origin}/watch/${encodeURIComponent(CLONETUBE_PLAYER_VERTICAL_ID)}`);
      await verifyWatchLayout(page, { vertical: true });
      await page.locator("video").evaluate((element) => {
        element.muted = true;
        return element.play();
      });
      await page.waitForFunction(() => document.querySelector("video")?.currentTime > 0.3);
    }

    if (CLONETUBE_PLAYER_PRIVATE_ID) {
      const privateId = encodeURIComponent(CLONETUBE_PLAYER_PRIVATE_ID);
      const privateUrl = `${origin}/watch/${privateId}`;
      const response = page.waitForResponse(`${origin}/api/v1/videos/${privateId}`);
      await page.goto(privateUrl);
      assert.equal((await response).status(), 404);
      await page.getByText(/видео недоступно/i).first().waitFor();
      assert.equal(await page.locator("video").count(), 0);
      const master = await page.request.get(`${origin}/api/v1/videos/${privateId}/hls/master.m3u8`);
      assert.equal(master.status(), 404);
    }
    console.log(`Playback, HLS quality switches, reload, resource release and retry passed for video ${id}`);
    const settingsPage = await browser.newPage();
    await verifySettingsAndShortcuts(settingsPage, watchUrl);
    if (CLONETUBE_PLAYER_AUDIO_ID) await verifyAudioFixture(chromium, origin, CLONETUBE_PLAYER_AUDIO_ID);
  } finally {
    await browser.close();
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await main();
}
