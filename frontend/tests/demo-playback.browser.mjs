// Run against the isolated demo catalogue. Requires an installed Chromium and Playwright.
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { isAbsolute, join } from "node:path";
import { pathToFileURL } from "node:url";

const { CLONETUBE_PLAYER_BASE_URL, CLONETUBE_PLAYWRIGHT_MODULE = "playwright",
  CLONETUBE_CHROMIUM, CLONETUBE_PLAYER_HEADED, CLONETUBE_PLAYER_EVIDENCE } = process.env;
assert.ok(CLONETUBE_PLAYER_BASE_URL, "Set CLONETUBE_PLAYER_BASE_URL to the demo stand");
const origin = new URL(CLONETUBE_PLAYER_BASE_URL).origin;
const entry = isAbsolute(CLONETUBE_PLAYWRIGHT_MODULE)
  ? pathToFileURL(CLONETUBE_PLAYWRIGHT_MODULE).href : CLONETUBE_PLAYWRIGHT_MODULE;
const { chromium } = await import(entry);
const browser = await chromium.launch({
  channel: CLONETUBE_CHROMIUM ? undefined : "msedge",
  executablePath: CLONETUBE_CHROMIUM,
  headless: CLONETUBE_PLAYER_HEADED !== "1",
  args: ["--autoplay-policy=no-user-gesture-required"],
});
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
page.setDefaultTimeout(10_000);
const video = page.locator(".hls-player video");

if (CLONETUBE_PLAYER_EVIDENCE) await mkdir(CLONETUBE_PLAYER_EVIDENCE, { recursive: true });

async function useWatchLink(locator) {
  const target = await locator.getAttribute("href");
  assert.ok(target?.startsWith("/watch/"));
  await locator.click();
  await page.waitForURL(new URL(target, origin).href);
}

async function displayedFrames(label, startAt = 0.1) {
  await video.scrollIntoViewIfNeeded();
  const result = await video.evaluate((element, minimumTime) => new Promise((resolve) => {
    const canvas = document.createElement("canvas");
    canvas.width = 32;
    canvas.height = 18;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    const frames = [];
    let ticket;
    const finish = (error) => {
      clearTimeout(timer);
      element.cancelVideoFrameCallback(ticket);
      resolve({
        frames, error, document: window.ui61Document, time: element.currentTime,
        displayed: [element.videoWidth, element.videoHeight],
        decoded: element.getVideoPlaybackQuality().totalVideoFrames,
        audio: element.webkitAudioDecodedByteCount,
      });
    };
    const timer = setTimeout(() => finish("No visible video frames"), (minimumTime + 4) * 1000);
    const observe = (_, frame) => {
      if (frame.mediaTime >= minimumTime) {
        try {
          context.drawImage(element, 0, 0, canvas.width, canvas.height);
          const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
          const signature = pixels.reduce((sum, value, index) => (Math.imul(sum, 31) + value + index) | 0, 0);
          const nonblack = pixels.some((value, index) => index % 4 !== 3 && value >= 30);
          if (nonblack) frames.push({ time: frame.mediaTime, presented: frame.presentedFrames, signature });
        } catch (error) {
          finish(String(error));
          return;
        }
      }
      if (frames.length >= 2 && frames.at(-1).time > frames[0].time &&
          frames.at(-1).presented > frames[0].presented &&
          frames.at(-1).signature !== frames[0].signature) {
        finish();
      } else {
        ticket = element.requestVideoFrameCallback(observe);
      }
    };
    ticket = element.requestVideoFrameCallback(observe);
  }), startAt);
  assert.equal(result.document, "initial", `${label}: page document was replaced`);
  assert.equal(result.error, undefined, `${label}: ${JSON.stringify(result)}`);
  assert.ok(result.displayed.every((side) => side > 0), label);

  // Read pixels from the composited page too. Decoder output alone can miss a hidden video.
  const bounds = await video.boundingBox();
  assert.ok(bounds && bounds.width > 0 && bounds.height > 0, label);
  const ratio = result.displayed[0] / result.displayed[1];
  const width = Math.min(bounds.width, bounds.height * ratio);
  const height = width / ratio;
  const clip = {
    x: Math.ceil(bounds.x + (bounds.width - width * 0.5) / 2),
    y: Math.ceil(bounds.y + (bounds.height - height * 0.46) / 2),
    width: Math.floor(width * 0.5), height: Math.floor(height * 0.46),
  };
  const screenshot = await page.screenshot({ clip });
  const illuminated = await page.evaluate(async (base64) => {
    const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
    const capture = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
    const canvas = document.createElement("canvas");
    canvas.width = 32;
    canvas.height = 18;
    const context = canvas.getContext("2d");
    context.drawImage(capture, 0, 0, canvas.width, canvas.height);
    capture.close();
    const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
    let visible = 0;
    for (let i = 0; i < pixels.length; i += 4) {
      if (Math.max(pixels[i], pixels[i + 1], pixels[i + 2]) >= 30) visible++;
    }
    return visible / (pixels.length / 4);
  }, screenshot.toString("base64"));
  if (CLONETUBE_PLAYER_EVIDENCE) {
    await writeFile(join(CLONETUBE_PLAYER_EVIDENCE, `${label}.png`), screenshot);
  }
  assert.ok(illuminated > 0.03, `${label}: rendered area is black (${illuminated})`);
  const first = result.frames[0];
  const last = result.frames.at(-1);
  console.log(`${label} ${page.url()}`, JSON.stringify({
    presented: [first.presented, last.presented], mediaTime: [first.time, last.time],
    signature: [first.signature, last.signature], decoded: result.decoded, audio: result.audio,
    width: result.displayed[0], height: result.displayed[1], illuminated,
  }));
  return await video.elementHandle();
}

async function checkOldPlayer(previous) {
  const cleaned = await previous.evaluate((element) => !element.isConnected && element.paused &&
    !element.hasAttribute("src"));
  assert.equal(cleaned, true, "previous video was disconnected, paused and released");
  await previous.dispose();
}

try {
  await page.goto(origin);
  await page.evaluate(() => { window.ui61Document = "initial"; });
  const feed = page.locator(".catalog-grid");
  const homeLink = page.locator(".brand");
  const firstTitle = page.getByRole("link", { name: "Гюдльфосс: вода уходит в ущелье", exact: true });
  await useWatchLink(feed.getByRole("link", { name: "Кальмар с базиликом на улицах Бангкока", exact: true }));
  let old = await displayedFrames("home-basil", 6.1);

  await useWatchLink(page.locator(".watch-related").getByRole("link", {
    name: "Гюдльфосс: вода уходит в ущелье", exact: true,
  }));
  await checkOldPlayer(old);
  old = await displayedFrames("recommendation-gullfoss", 6.1);
  await page.locator(".watch-author").click();
  await checkOldPlayer(old);

  await useWatchLink(feed.getByRole("link", { name: "Деттифосс: гул ледниковой реки", exact: true }));
  old = await displayedFrames("channel-dettifoss");
  await page.locator(".watch-author").click();
  await checkOldPlayer(old);
  await page.locator("main").getByRole("link", { name: "Плейлисты", exact: true }).click();
  await page.getByRole("link", { name: /Три голоса Исландии/ }).click();
  await useWatchLink(page.locator(".playlist-play"));
  old = await displayedFrames("playlist-first");
  const current = page.url();
  await page.getByRole("button", { name: "Следующее", exact: true }).click();
  await page.waitForURL((url) => url.href !== current && url.searchParams.has("playlist"));
  await checkOldPlayer(old);
  old = await displayedFrames("playlist-next");
  await homeLink.click();
  await checkOldPlayer(old);
  await useWatchLink(feed.locator(firstTitle));
  old = await displayedFrames("home-return");
  await old.dispose();
} finally {
  await browser.close();
}
