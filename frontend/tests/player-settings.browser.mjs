// Run against the seeded settings stand in an isolated Edge DevTools profile.
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const origin = process.env.CLONETUBE_SETTINGS_ORIGIN;
const devtools = process.env.CLONETUBE_SETTINGS_DEVTOOLS;
const evidence = process.env.CLONETUBE_SETTINGS_PLAYER_EVIDENCE;
assert.ok(origin && devtools, "Set CLONETUBE_SETTINGS_ORIGIN and CLONETUBE_SETTINGS_DEVTOOLS");
const version = await (await fetch(devtools + "/json/version")).json();
assert.match(version.Browser, /^Edg\//);
const endpoint = new URL(version.webSocketDebuggerUrl);
endpoint.host = new URL(devtools).host;
const socket = new WebSocket(endpoint);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", reject, { once: true });
});

let sequence = 0;
const pending = new Map();
socket.addEventListener("message", ({ data }) => {
  const message = JSON.parse(data);
  pending.get(message.id)?.(message);
});
function command(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`DevTools timeout: ${method}`));
    }, 15_000);
    pending.set(id, ({ result, error }) => {
      clearTimeout(timer);
      pending.delete(id);
      if (error) reject(new Error(`${method}: ${error.message}`));
      else resolve(result);
    });
    socket.send(JSON.stringify({ id, method, params, sessionId }));
  });
}

const contexts = [];
async function newPage(preferences, rejectInitialPlay = false) {
  const { browserContextId } = await command("Target.createBrowserContext");
  contexts.push(browserContextId);
  const { targetId } = await command("Target.createTarget", { url: "about:blank", browserContextId });
  const { sessionId } = await command("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params) => command(method, params, sessionId);
  await send("Page.enable");
  await send("Emulation.setFocusEmulationEnabled", { enabled: true });
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `
    const preferenceKey = "clonetube:preferences:guest";
    if (location.origin === ${JSON.stringify(origin)} && !localStorage.getItem(preferenceKey)) {
      localStorage.setItem(preferenceKey, JSON.stringify({ version: 1, preferences: ${JSON.stringify(preferences)} }));
    }
    window.playAttempts = 0;
    window.allowTestPlayback = ${!rejectInitialPlay};
    const nativePlay = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function (...args) {
      window.playAttempts++;
      if (!window.allowTestPlayback) return Promise.reject(new DOMException("Autoplay denied", "NotAllowedError"));
      return nativePlay.apply(this, args);
    };
  ` });
  async function run(expression, userGesture = false) {
    const result = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true, userGesture });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text);
    return result.result.value;
  }
  async function wait(expression, label, timeout = 15_000) {
    const end = Date.now() + timeout;
    do {
      try {
        const result = await run(expression);
        if (result) return result;
      } catch (error) {
        if (!/context.*destroyed|cannot find context/i.test(error.message)) throw error;
      }
      await delay(100);
    } while (Date.now() < end);
    throw new Error(`Timeout: ${label}`);
  }
  async function go(path) {
    await send("Page.navigate", { url: origin + path });
    await wait(`location.href === ${JSON.stringify(origin + path)} && document.readyState === "complete"`, path);
  }
  async function press(key) {
    const windowsVirtualKeyCode = { Enter: 13, Escape: 27 }[key];
    const event = { key, code: key, windowsVirtualKeyCode };
    const text = key === "Enter" ? "\r" : undefined;
    await send("Input.dispatchKeyEvent", { ...event, type: "keyDown", text });
    await send("Input.dispatchKeyEvent", { ...event, type: "keyUp" });
  }
  async function screenshot(name) {
    if (!evidence) return;
    await mkdir(evidence, { recursive: true });
    const { data } = await send("Page.captureScreenshot", { format: "png" });
    await writeFile(join(evidence, name + ".png"), Buffer.from(data, "base64"));
  }
  function viewport(width, height) {
    return send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 500 });
  }
  return { run, wait, go, press, screenshot, viewport };
}

const video = 'document.querySelector(".hls-player video")';
const cancel = 'document.querySelector(".hls-player__advance-cancel")';
const start = 'document.querySelector(".hls-player__start")';
const playerMenu = 'document.querySelector(".hls-player__settings-trigger")';
const autoMenuItem = 'document.querySelector(".hls-player__autoplay-next")';
const autoSetting = `document.querySelector('input[name="autoplay_next"]')`;
const savedAutoplay = 'JSON.parse(localStorage.getItem("clonetube:preferences:guest")).preferences.autoplay_next';
const settled = () => delay(3400);

async function openPlayerMenu(tab) {
  await tab.wait(`Boolean(${playerMenu})`, "player menu trigger");
  await tab.run(`if (${playerMenu}.getAttribute("aria-expanded") === "false") ${playerMenu}.click()`, true);
  await tab.wait(`Boolean(${autoMenuItem})`, "autoplay-next menu item");
}

async function changeAutoplayNext(tab, enabled) {
  await openPlayerMenu(tab);
  await tab.run(`${autoMenuItem}.focus()`);
  await tab.press("Enter");
  await tab.wait(`${autoMenuItem}.getAttribute("aria-checked") === ${JSON.stringify(String(enabled))}`, "menu toggle state");
  assert.equal(await tab.run(savedAutoplay), enabled);
}
const watchPath = (id) => `/watch/${id}`;
const related = 'Array.from(document.querySelectorAll(".related-list .catalog-link"), (link) => link.pathname)';
const mediaReady = (tab) => tab.wait(`${video}?.readyState >= 2`, "decoded HLS data");
async function endVideo(tab) {
  await mediaReady(tab);
  await tab.run(`(async () => {
    const media = ${video};
    media.currentTime = media.duration - 0.45;
    await media.play();
  })()`, true);
  await tab.wait(`${video}?.ended`, "native video ended");
}
async function api(path) {
  const response = await fetch(origin + "/api/v1" + path);
  assert.equal(response.status, 200, path);
  return response.json();
}
async function verifyQuality(tab, variant) {
  await tab.wait(`${video}?.videoWidth === ${variant.width} && ${video}?.videoHeight === ${variant.height}`,
    `decoded ${variant.width}×${variant.height}`);
}

async function checkAdvanceOverlay() {
  const { items } = await api("/videos?q=" + encodeURIComponent("Деттифосс"));
  assert.ok(items[0], "Seed the demo catalogue");
  const original = watchPath(items[0].id);
  for (const [width, height] of [[320, 760], [1440, 900]]) {
    for (const theme of ["light", "dark"]) {
      const tab = await newPage({ theme, autoplay: false, autoplay_next: true });
      await tab.viewport(width, height);
      await tab.go(original);
      await tab.wait(`document.documentElement.dataset.theme === ${JSON.stringify(theme)}`, `${theme} theme`);
      await mediaReady(tab);
      await tab.wait(`${related}[0]`, "first related video");
      await endVideo(tab);
      await tab.wait(`Boolean(${cancel})`, "visible countdown");
      const layout = await tab.run(`(() => {
        const button = ${cancel};
        const overlay = button.parentElement;
        const frame = overlay.parentElement;
        const title = overlay.querySelector("strong");
        const progress = overlay.querySelector(".hls-player__advance-progress");
        const controls = frame.querySelector(".hls-player__controls");
        const seek = controls.querySelector(".hls-player__seek");
        const edges = (element) => element.getBoundingClientRect();
        const [backdrop, player, timer, replay] = [overlay, frame, progress, seek].map(edges);
        return {
          fullFrame: ["top", "left", "right", "bottom"].every(edge => Math.abs(backdrop[edge] - player[edge]) < 1),
          dimmed: getComputedStyle(overlay).backgroundColor !== "rgba(0, 0, 0, 0)",
          sharedBackdrop: getComputedStyle(controls).backgroundImage === "none",
          separateTimer: timer.top >= edges(title).bottom && timer.bottom <= replay.top && timer.width > 0,
          title: Boolean(title.textContent.trim()),
          cancel: button.getAttribute("aria-label") === "Отменить автопереход" && edges(button).width >= 44,
          duration: getComputedStyle(progress, "::before").animationDuration,
        };
      })()`);
      assert.deepEqual(layout, {
        fullFrame: true, dimmed: true, sharedBackdrop: true, separateTimer: true, title: true, cancel: true, duration: "3s",
      }, `${width} CSS px, ${theme}`);
      await tab.screenshot(`autoplay-overlay-${width}-${theme}`);
      await tab.run(`${cancel}.focus()`);
      await tab.press("Enter");
      await tab.wait(`!${cancel}`, "keyboard cancellation");
      assert.equal(await tab.run("location.pathname"), original);
    }
  }
  console.log("PASS full-frame dimming, shared control background and readable countdown/cancel at 320/1440 CSS px in both themes");
}

async function checkPlayerSettings() {
  const { items } = await api("/videos?q=" + encodeURIComponent("Деттифосс"));
  assert.ok(items[0], "Seed the demo catalogue");
  const { id, variants, channel_username: publisher } = await api("/videos/" + items[0].id);
  assert.ok(variants.length >= 2);
  const sizes = variants.toSorted((a, b) => a.width * a.height - b.width * b.height);
  const original = watchPath(id);

  const noAutoplay = await newPage({
    autoplay: false, playback_rate: 1.75, quality: "best", volume: 0.23,
    remember_volume: false, last_volume: 0.8, last_muted: true,
  });
  await noAutoplay.go(original);
  await mediaReady(noAutoplay);
  await verifyQuality(noAutoplay, sizes.at(-1));
  assert.deepEqual(await noAutoplay.run(`[
    playAttempts, ${video}.paused, ${video}.playbackRate, ${video}.volume, ${video}.muted
  ]`), [0, true, 1.75, 0.23, false]);
  await noAutoplay.run(`${video}.volume = 0.34`);
  await openPlayerMenu(noAutoplay);
  assert.equal(await noAutoplay.run(`${autoMenuItem}.getAttribute("aria-checked")`), "true");
  await noAutoplay.screenshot("autoplay-next-menu");
  const speedMenu = `document.querySelector('[data-submenu="speed"]')`;
  await noAutoplay.wait(`Boolean(${speedMenu})`, "player settings menu");
  await noAutoplay.run(`${speedMenu}.click()`, true);
  const halfSpeed = `Array.from(document.querySelectorAll('[role="menuitemradio"]')).find((entry) => entry.textContent === "0.5×")`;
  await noAutoplay.wait(`Boolean(${halfSpeed})`, "manual half speed");
  await noAutoplay.run(`${halfSpeed}.click()`, true);
  assert.equal(await noAutoplay.run(`${video}.playbackRate`), 0.5);
  await noAutoplay.press("Escape");
  const expectedNext = await noAutoplay.wait(`${related}[0]`, "first related video");
  await endVideo(noAutoplay);
  await noAutoplay.wait(`Boolean(${cancel})`, "cancelable recommendation");
  assert.deepEqual(await noAutoplay.run(`(() => {
    const button = ${cancel};
    const overlay = button.parentElement;
    const progress = overlay.querySelector(".hls-player__advance-progress");
    const buttonBounds = button.getBoundingClientRect();
    const overlayBounds = overlay.getBoundingClientRect();
    return {
      accessibleName: button.getAttribute("aria-label"),
      cross: Boolean(button.querySelector("svg")),
      nextTitle: Boolean(overlay.querySelector("strong")?.textContent.trim()),
      duration: getComputedStyle(progress, "::before").animationDuration,
      corner: buttonBounds.width >= 44 && buttonBounds.height >= 44 &&
        overlayBounds.right - buttonBounds.right <= 12 && buttonBounds.top - overlayBounds.top <= 12,
    };
  })()`), { accessibleName: "Отменить автопереход", cross: true, nextTitle: true, duration: "3s", corner: true });
  await noAutoplay.screenshot("autoplay-next-countdown");
  assert.equal(await noAutoplay.run(`${cancel}.focus(); document.activeElement === ${cancel}`), true);
  await noAutoplay.press("Enter");
  await noAutoplay.wait('document.activeElement?.classList.contains("hls-player")', "Enter cancels and restores focus");
  await noAutoplay.run(`${video}.dispatchEvent(new Event("ended"))`);
  await settled();
  assert.equal(await noAutoplay.run("location.pathname"), original);
  assert.equal(await noAutoplay.run(`Boolean(${cancel})`), false);
  await openPlayerMenu(noAutoplay);
  assert.equal(await noAutoplay.run(`${autoMenuItem}.getAttribute("aria-checked")`), "true");
  await noAutoplay.press("Escape");
  await noAutoplay.run('document.querySelector(".skip-to-content").click()', true);
  await noAutoplay.wait('location.hash === "#content"', "skip to the main content");
  await endVideo(noAutoplay);
  await noAutoplay.wait(`location.pathname === ${JSON.stringify(expectedNext)}`, "automatic recommendation navigation");
  await mediaReady(noAutoplay);
  assert.deepEqual(await noAutoplay.run(`[${video}.paused, ${video}.playbackRate, ${video}.volume]`), [true, 1.75, 0.23]);
  const following = await noAutoplay.wait(`${related}.find((path) => path !== ${JSON.stringify(original)})`,
    "an unvisited recommendation");
  await endVideo(noAutoplay);
  await noAutoplay.wait(`location.pathname === ${JSON.stringify(following)}`, "automatic recommendation without a repeated video");
  console.log("PASS autoplay off, highest HLS variant, current speed, default volume, recommendation, cancellation and no repeat");

  const menu = await newPage({ autoplay: false, autoplay_next: false });
  await menu.go(original);
  await openPlayerMenu(menu);
  assert.equal(await menu.run(`${autoMenuItem}.getAttribute("aria-checked")`), "false");
  await changeAutoplayNext(menu, true);
  await menu.run('window.watchDocument = true; document.querySelector(".header-settings").click()', true);
  await menu.wait(`location.pathname === "/settings" && window.watchDocument && ${autoSetting}?.checked`,
    "settings reflect the player toggle within the same document");
  await menu.run(`${autoSetting}.click()`, true);
  await menu.wait(`${savedAutoplay} === false`, "settings persist explicit opt-out");
  await menu.run("history.back()");
  await menu.wait(`location.pathname === ${JSON.stringify(original)} && window.watchDocument`,
    "return to the player within the same document");
  await openPlayerMenu(menu);
  assert.equal(await menu.run(`${autoMenuItem}.getAttribute("aria-checked")`), "false");
  await menu.go(original);
  await openPlayerMenu(menu);
  assert.equal(await menu.run(`${autoMenuItem}.getAttribute("aria-checked")`), "false");
  await menu.press("Escape");
  const menuCandidate = await menu.wait(`${related}[0]`, "next video available with opt-out");
  await endVideo(menu);
  assert.equal(await menu.run(`Boolean(${cancel})`), false);
  await changeAutoplayNext(menu, true);
  await menu.press("Escape");
  assert.equal(await menu.run(`Boolean(${cancel})`), false, "an already-ended video cannot arm on enable");

  await endVideo(menu);
  await menu.wait(`Boolean(${cancel})`, "replay arms when enabled");
  await changeAutoplayNext(menu, false);
  await menu.wait(`!${cancel}`, "disabling cancels a visible countdown");
  await changeAutoplayNext(menu, true);
  await menu.press("Escape");
  await settled();
  assert.equal(await menu.run("location.pathname"), original);
  assert.equal(await menu.run(`Boolean(${cancel})`), false, "re-enable cannot revive a disabled countdown");

  const candidatePath = "/api/v1/videos/" + menuCandidate.split("/").at(-1);
  await menu.run(`(() => {
    const request = window.fetch;
    document.addEventListener("ended", () => { window.videoEndedAt = performance.now(); }, true);
    window.fetch = (...args) => {
      if (String(args[0]) !== ${JSON.stringify(candidatePath)}) return request(...args);
      window.nextRequestAt = performance.now();
      return new Promise((_resolve, reject) => {
        const signal = args[1].signal;
        signal.addEventListener("abort", () => {
          window.nextRequestAborted = true;
          reject(signal.reason);
        }, { once: true });
      });
    };
  })()`);
  await endVideo(menu);
  await menu.wait("Boolean(window.nextRequestAt)", "three-second candidate check");
  const elapsed = await menu.run("window.nextRequestAt - window.videoEndedAt");
  assert.ok(elapsed >= 2900 && elapsed < 4800, `expected a three-second timeout, got ${elapsed} ms`);
  await menu.press("Escape");
  await menu.wait(`window.nextRequestAborted && !${cancel}`, "Escape cancels an in-flight candidate check");
  await openPlayerMenu(menu);
  assert.equal(await menu.run(`${autoMenuItem}.getAttribute("aria-checked")`), "true");
  await menu.press("Escape");

  await menu.run("window.nextRequestAt = 0");
  await endVideo(menu);
  await menu.wait(`Boolean(${cancel})`, "countdown before replay");
  await menu.run(`(async () => { ${video}.currentTime = 1; await ${video}.play(); })()`, true);
  await menu.wait(`!${cancel}`, "replay cancels countdown");
  await menu.run(`${video}.pause()`);
  await settled();
  assert.equal(await menu.run("window.nextRequestAt"), 0);
  assert.equal(await menu.run("location.pathname"), original);

  await endVideo(menu);
  await menu.wait(`Boolean(${cancel})`, "countdown before SPA navigation");
  await menu.run('document.querySelector(".watch-author").click()', true);
  await menu.wait(`location.pathname.startsWith("/channel/") && !${video}`, "player unmounts after navigation");
  await settled();
  assert.equal(await menu.run("window.nextRequestAt"), 0);
  assert.equal(await menu.run('location.pathname.startsWith("/channel/")'), true);
  console.log("PASS persisted opt-out, menu and settings synchronization, three-second timer, toggle, Escape, replay and unmount cleanup");

  const stale = await newPage({ autoplay: false, autoplay_next: true });
  await stale.go(original);
  const staleCandidate = await stale.wait(`${related}[0]`, "recommendation to revalidate");
  await stale.run(`(() => {
    const request = window.fetch;
    window.fetch = (...args) => {
      if (String(args[0]) === ${JSON.stringify("/api/v1/videos/" + staleCandidate.split("/").at(-1))}) {
        window.candidateUnavailable = true;
        return Promise.resolve(new Response(null, { status: 404 }));
      }
      return request(...args);
    };
  })()`);
  await endVideo(stale);
  await stale.wait(`window.candidateUnavailable && !${cancel}`, "unavailable recommendation stays closed");
  assert.equal(await stale.run("location.pathname"), original);
  console.log("PASS unavailable recommendation is revalidated and does not change the route");

  const limited = await newPage({ autoplay: true, quality: "data-saver", last_volume: 0.71 }, true);
  await limited.go(original);
  await limited.wait(`Boolean(${start}) && playAttempts === 1`, "play() refusal fallback");
  assert.deepEqual(await limited.run(`[${video}.muted, ${video}.volume, ${video}.paused]`), [false, 0.71, true]);
  await limited.run(`window.allowTestPlayback = true; ${start}.click()`, true);
  await limited.wait(`${video}?.currentTime > 0.12`, "play through the fallback button");
  await verifyQuality(limited, sizes[0]);
  await limited.run(`${video}.volume = 0.34`, true);
  await limited.wait('JSON.parse(localStorage.getItem("clonetube:preferences:guest")).preferences.last_volume === 0.34',
    "remembered user volume");
  await limited.go(original);
  await mediaReady(limited);
  assert.equal(await limited.run(`${video}.volume`), 0.34);
  console.log("PASS autoplay rejection with sound, user-initiated play, data-saving HLS and remembered volume after reload");

  const publicLists = await api(`/channels/${publisher}/playlists`);
  const playlist = publicLists.items.find(({ title }) => title === "Три голоса Исландии");
  assert.ok(playlist, "Seed the Iceland demo playlist");
  const playlistItems = (await api(`/playlists/${playlist.id}/items`)).items;
  assert.ok(playlistItems.length >= 3);
  const queuePath = (index) => `${watchPath(playlistItems[index].id)}?playlist=${playlist.id}`;
  const queue = await newPage({ autoplay: false, autoplay_next: true });
  await queue.go(queuePath(0));
  await queue.wait('document.querySelector(".playlist-playback-position")?.textContent.startsWith("1 из ")', "ordered queue");
  await endVideo(queue);
  await queue.wait(`location.pathname + location.search === ${JSON.stringify(queuePath(1))}`, "next item in playlist order");
  const last = playlistItems.length - 1;
  await queue.go(queuePath(last));
  await queue.wait(`document.querySelector(".playlist-playback-position")?.textContent.startsWith("${last + 1} из ")`,
    "last playlist item");
  await endVideo(queue);
  await settled();
  assert.equal(await queue.run(`Boolean(${cancel})`), false);
  assert.equal(await queue.run("location.pathname + location.search"), queuePath(last));
  await queue.go(queuePath(0));
  await queue.wait('document.querySelector(".playlist-playback-position")?.textContent.startsWith("1 из ")', "ordered queue before change");
  const queueItemsPath = `/api/v1/playlists/${playlist.id}/items`;
  await queue.run(`(() => {
    const request = window.fetch;
    window.fetch = async (...args) => {
      const response = await request(...args);
      if (new URL(args[0], location.href).pathname !== ${JSON.stringify(queueItemsPath)} || !response.ok) return response;
      const body = await response.json();
      await new Promise(resolve => { window.releaseReorderedQueue = resolve; });
      [body.items[1], body.items[2]] = [body.items[2], body.items[1]];
      return Response.json(body);
    };
  })()`);
  await endVideo(queue);
  const nextTitle = 'document.querySelector(".hls-player__advance strong")?.textContent';
  await queue.wait(`${nextTitle} === ${JSON.stringify(playlistItems[1].title)}`, "original next item is shown");
  await queue.wait("Boolean(window.releaseReorderedQueue)", "second queue read is delayed");
  await queue.run("window.releaseReorderedQueue()");
  await queue.wait(`!${cancel}`, "stale playlist countdown clears after revalidation");
  await settled();
  assert.equal(await queue.run("location.pathname + location.search"), queuePath(0),
    "a reordered playlist must not open an item different from the one announced");
  console.log("PASS playlist ordering, its last item, and revalidation after the announced item moves");
}

try {
  if (process.env.CLONETUBE_SETTINGS_CASE === "overlay") await checkAdvanceOverlay();
  else await checkPlayerSettings();
} finally {
  await Promise.all(contexts.map((browserContextId) => command("Target.disposeBrowserContext", { browserContextId })));
  socket.close();
}
