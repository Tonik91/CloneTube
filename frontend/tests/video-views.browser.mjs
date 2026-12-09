// Run on a dedicated demo stand with Chromium DevTools available on loopback.
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const origin = process.env.CLONETUBE_VIEWS_ORIGIN;
const devtools = process.env.CLONETUBE_VIEWS_DEVTOOLS;
const evidence = process.env.CLONETUBE_VIEWS_EVIDENCE;
assert.ok(origin && devtools, "Set CLONETUBE_VIEWS_ORIGIN and CLONETUBE_VIEWS_DEVTOOLS");
const browser = await (await fetch(devtools + "/json/version")).json();
const socket = new WebSocket(browser.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", reject, { once: true });
});

let nextId = 0;
const pending = new Map();
const listeners = new Set();
socket.addEventListener("message", ({ data }) => {
  const message = JSON.parse(data);
  if (!message.id) {
    for (const listener of listeners) listener(message);
    return;
  }
  const callback = pending.get(message.id);
  pending.delete(message.id);
  callback?.(message);
});

function command(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    const id = ++nextId;
    const timeout = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`DevTools timeout: ${method}`));
    }, 20_000);
    pending.set(id, ({ result, error }) => {
      clearTimeout(timeout);
      if (error) reject(new Error(`${method}: ${error.message}`));
      else resolve(result);
    });
    socket.send(JSON.stringify({ id, method, params, sessionId }));
  });
}

async function until(check, label, timeout = 15_000) {
  const end = Date.now() + timeout;
  do {
    const observed = await check();
    if (observed) return observed;
    await delay(150);
  } while (Date.now() < end);
  throw new Error(`Timeout: ${label}`);
}

async function api(path) {
  const response = await fetch(origin + "/api/v1" + path);
  assert.equal(response.status, 200, path);
  return response.json();
}

const contexts = [];
async function newContext() {
  const { browserContextId } = await command("Target.createBrowserContext");
  contexts.push(browserContextId);
  return browserContextId;
}

async function page(context, { noLocks = false, loseWrite = false } = {}) {
  const { targetId } = await command("Target.createTarget", { url: "about:blank", browserContextId: context });
  const { sessionId } = await command("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params) => command(method, params, sessionId);
  await send("Page.enable");
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `
    window.testViewResults = [];
    window.testWaiting = 0;
    window.testSerial = Math.random();
    document.addEventListener("waiting", () => window.testWaiting++, true);
    if (${noLocks}) Object.defineProperty(navigator, "locks", { value: undefined });
    const nativePlay = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function (...args) {
      if (!window.testAllowPlayback) return Promise.reject(new DOMException("Test starts playback explicitly", "NotAllowedError"));
      return nativePlay.apply(this, args);
    };
    const nativeFetch = window.fetch;
    window.fetch = async (...args) => {
      if (String(args[0]).endsWith("/auth/csrf") && window.testHoldCsrf) {
        window.testCsrfWaiting = true;
        await new Promise(resolve => { window.testReleaseCsrf = resolve; });
      }
      const result = await nativeFetch(...args);
      if (args[1]?.method === "POST" && String(args[0]).endsWith("/views")) {
        const body = await result.clone().json();
        window.testViewResults.push({ status: result.status, ...body });
        if (${loseWrite} && body.counted) {
          throw new TypeError("Test drops the successful registration response");
        }
      }
      return result;
    };
  ` });

  const run = async (expression) => {
    const result = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true, userGesture: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text);
    return result.result.value;
  };
  const wait = (expression, label, timeout) => until(() => run(expression).catch(() => false), label, timeout);
  async function go(path) {
    await send("Page.navigate", { url: origin + path });
    await wait(`location.href === ${JSON.stringify(origin + path)} && document.readyState === "complete"`, path);
  }
  async function screenshot(name) {
    if (!evidence) return;
    const { data } = await send("Page.captureScreenshot", { format: "png" });
    await writeFile(join(evidence, name + ".png"), Buffer.from(data, "base64"));
  }
  return { run, wait, go, screenshot, send, sessionId };
}

const video = 'document.querySelector(".hls-player video")';
const watchViews = 'document.querySelector(".watch-description .video-views")';
const serializeCount = (value) => String(value);
function waitCount(tab, count) {
  return tab.wait(`${watchViews}?.textContent.replace(/\\D/g, "") === "${serializeCount(count)}"`, "watch count");
}
async function start(tab) {
  await tab.wait(`Boolean(${video})`, "mounted player");
  await tab.run(`window.testAllowPlayback = true; ${video}.muted = true; void ${video}.play().catch(() => {}); true`);
}
async function click(tab, selector) {
  const node = "document.querySelector(" + JSON.stringify(selector) + ")";
  await tab.wait(`Boolean(${node})`, selector);
  await tab.run(`${node}.click()`);
}
const watchPath = (record) => "/watch/" + record.id;
const readCount = async (record) => BigInt((await api(`/videos/${record.id}`)).views_count);

async function checkPlayer(main) {
  const mainStart = await readCount(main);
  const tab = await page(await newContext(), { loseWrite: true });
  await tab.go("/");
  await tab.wait('document.querySelector(".catalog-item .video-views")?.textContent.includes("просмотр")', "feed count");
  await tab.screenshot("feed");
  await tab.go("/search?q=" + encodeURIComponent("Деттифосс"));
  await tab.wait(`document.querySelector(".catalog-item .video-views")?.textContent.replace(/\\D/g, "") === "${mainStart}"`, "search count");

  // Delay a real HLS segment while the element is trying to play.
  await tab.send("Fetch.enable", { patterns: [{ urlPattern: origin + "/api/v1/videos/" + main.id + "/hls/*.ts" }] });
  let firstSegment;
  const segmentListener = ({ method, params, sessionId }) => {
    if (sessionId !== tab.sessionId || method !== "Fetch.requestPaused") return;
    if (!firstSegment) firstSegment = params.requestId;
    else void tab.send("Fetch.continueRequest", { requestId: params.requestId }).catch(() => {});
  };
  listeners.add(segmentListener);
  await click(tab, `.catalog-item a[href="${watchPath(main)}"]`);
  await start(tab);
  await until(() => firstSegment, "intercepted HLS segment");
  await tab.wait("window.testWaiting > 0", "native waiting event");
  await delay(1200);
  assert.equal(await readCount(main), mainStart);
  await tab.send("Fetch.continueRequest", { requestId: firstSegment });
  await tab.send("Fetch.disable");
  listeners.delete(segmentListener);

  await tab.wait(`${video}?.currentTime > 1.25 && ${video}.getVideoPlaybackQuality().totalVideoFrames > 0`, "decoded video");
  await tab.run(`${video}.pause(); ${video}.currentTime = 11;`);
  await tab.wait(`${video}?.currentTime >= 11 && !${video}.seeking`, "paused seek");
  await delay(1250);
  assert.equal(await readCount(main), mainStart);
  assert.equal((await tab.run("window.testViewResults")).length, 0);
  await tab.run(`${video}.currentTime = 1.25`);
  await tab.wait(`!${video}.seeking && ${video}.currentTime < 2`, "seek back");

  await click(tab, ".hls-player__settings-trigger");
  await click(tab, '[data-submenu="quality"]');
  await click(tab, '[data-player-settings] [role="menuitemradio"]:last-of-type');
  await tab.wait('document.querySelector(\'[data-submenu="quality"] small\')?.textContent.includes("×")', "manual quality");
  await click(tab, '[data-submenu="speed"]');
  await tab.wait('Array.from(document.querySelectorAll(\'[role="menuitemradio"]\')).some(item => item.textContent.trim() === "1.5×")', "speed menu");
  await tab.run('Array.from(document.querySelectorAll(\'[role="menuitemradio"]\')).find(item => item.textContent.trim() === "1.5×").click()');
  assert.equal(await tab.run(`${video}.playbackRate`), 1.5);
  await start(tab);
  await waitCount(tab, mainStart + 1n);
  const confirmed = (await tab.run("window.testViewResults")).filter(({ status }) => status === 200);
  assert.deepEqual(confirmed.map(({ counted }) => counted), [true, false]);
  assert.equal(await readCount(main), mainStart + 1n);
  await tab.screenshot("watch");
  console.log("Пауза, буферизация, перемотка, качество, скорость, звук выключен и повтор после потери ответа — пройдены.");

}

async function checkNavigation(main, later) {
  const laterStart = await readCount(later);
  const tab = await page(await newContext());
  // Six seconds on the next 15-second clip are below its threshold.
  // Three seconds played on the preceding clip must not carry over.
  await tab.go(watchPath(later));
  await start(tab);
  await tab.wait(`${video}?.currentTime > 3`, "partial playback before SPA transition");
  await tab.run(`${video}.pause()`);
  const partialDocument = await tab.run("window.testSerial");
  await click(tab, ".watch-channel .watch-author");
  await click(tab, `.catalog-item a[href="${watchPath(main)}"]`);
  await tab.wait(`${video}?.getAttribute("aria-label") === ${JSON.stringify(main.title)}`, "replacement player");
  await start(tab);
  await tab.wait(`${video}?.currentTime > 6`, "partial playback after SPA transition");
  await tab.run(`${video}.pause()`);
  assert.equal(await tab.run("window.testSerial"), partialDocument);
  assert.deepEqual(await tab.run("window.testViewResults"), []);
  assert.equal(await readCount(later), laterStart);

  // Verify a qualified request completes across a same-document navigation.
  await tab.go(watchPath(later));
  await tab.run("window.testHoldCsrf = true");
  await start(tab);
  await tab.wait("window.testCsrfWaiting", "qualified request before navigation");
  const documentId = await tab.run("window.testSerial");
  await click(tab, ".watch-channel .watch-author");
  await tab.wait('!location.pathname.startsWith("/watch/")', "SPA channel transition");
  assert.equal(await tab.run("window.testSerial"), documentId);
  await tab.run("window.testReleaseCsrf(); window.testHoldCsrf = false");
  await until(async () => await readCount(later) === laterStart + 1n, "qualified view survives navigation");
  await tab.wait('document.querySelector(".catalog-item .video-views")?.textContent.includes("просмотр")', "channel count");

  console.log("Переход между роликами сбрасывает время. Начатая регистрация завершается после SPA-перехода.");
}

async function checkTabs(short) {
  const shortStart = await readCount(short);
  const parallel = await newContext();
  const left = await page(parallel, { noLocks: true });
  const right = await page(parallel, { noLocks: true });
  await Promise.all([left.go(watchPath(short)), right.go(watchPath(short))]);
  // Background media may be suspended by the browser. Play each tab up to the
  // qualification point in the foreground, then release both real requests.
  const approach = Math.min(30, short.duration_ms / 2000) - 1.7;
  for (const candidate of [left, right]) {
    await candidate.send("Page.bringToFront");
    await start(candidate);
    await candidate.wait(`${video}?.currentTime > ${approach}`, "partially played tab");
    await candidate.run(`${video}.pause(); window.testHoldCsrf = true`);
  }
  for (const candidate of [left, right]) {
    await candidate.send("Page.bringToFront");
    await start(candidate);
    await candidate.wait("window.testCsrfWaiting", "qualified tab");
  }
  await Promise.all([left, right].map((candidate) =>
    candidate.run("window.testHoldCsrf = false; window.testReleaseCsrf()")
  ));
  await Promise.all([waitCount(left, shortStart + 1n), waitCount(right, shortStart + 1n)]);
  const results = [...await left.run("window.testViewResults"), ...await right.run("window.testViewResults")];
  assert.deepEqual(results.filter(({ status }) => status === 200).map(({ counted }) => counted).sort(), [false, true]);
  assert.equal(await readCount(short), shortStart + 1n);
  await left.send("Page.addScriptToEvaluateOnNewDocument", {
    source: 'Object.defineProperty(window, "indexedDB", { get() { throw new Error("IndexedDB unavailable"); } })',
  });
  await left.send("Page.bringToFront");
  await left.go(watchPath(short));
  await start(left);
  await left.wait("window.testViewResults.some(result => result.status === 200 && result.counted === false)", "duplicate after reload");
  assert.equal(await readCount(short), shortStart + 1n);

  console.log("Две вкладки без Web Locks и перезагрузка с существующей cookie — пройдены.");
}

async function checkLists(main) {
  const tab = await page(await newContext());
  const knownPlaylists = await api(`/channels/${main.channel_username}/playlists`);
  const playlist = knownPlaylists.items[0];
  assert.ok(playlist);
  await tab.go(`/playlists/${playlist.id}?${new URLSearchParams({ channel: main.channel_username })}`);
  await tab.wait('document.querySelector(".playlist-item-caption .video-views")?.textContent.includes("просмотр")', "playlist count");
  await click(tab, ".playlist-item-title");
  await tab.wait('document.querySelector(".playlist-playback-caption .video-views")?.textContent.includes("просмотр")', "playlist queue count");
  await tab.wait('document.querySelector(".related-list .video-views")?.textContent.includes("просмотр")', "recommendations count");
  await tab.screenshot("playlist-queue");
  console.log("Счётчики элементов плейлиста, очереди и рекомендаций отображаются.");
}

try {
  if (evidence) await mkdir(evidence, { recursive: true });
  const scenario = process.env.CLONETUBE_VIEWS_CASE ?? "all";
  assert.ok(["all", "player", "navigation", "tabs", "lists"].includes(scenario), scenario);
  console.log(`${browser.Browser} · ${scenario}`);
  const { items } = await api("/videos?limit=100");
  assert.equal(items.length, 33);
  const main = items.find(({ title }) => title.startsWith("Деттифосс"));
  const short = items.find(({ title }) => title.startsWith("One roll of a d8"));
  const later = items.find(({ title }) => title.startsWith("Гланни"));
  assert.ok(main && short && later);
  if (scenario === "all" || scenario === "player") await checkPlayer(main);
  if (scenario === "all" || scenario === "navigation") await checkNavigation(main, later);
  if (scenario === "all" || scenario === "tabs") await checkTabs(short);
  if (scenario === "all" || scenario === "lists") await checkLists(main);
} finally {
  for (const browserContextId of contexts) await command("Target.disposeBrowserContext", { browserContextId }).catch(() => {});
  socket.close();
}
