// Run on an isolated installation seeded by social.api.py --seed-browser-state.
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { once, EventEmitter } from "node:events";
import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { setTimeout as delay } from "node:timers/promises";

const [statePath, screenshots] = process.argv.slice(2);
assert(statePath, "Pass the temporary browser-state.json and an optional existing screenshots directory");
const { origin, credentials, id, title, pending } = JSON.parse(await readFile(statePath, "utf8"));
const address = new URL(origin);
assert(["localhost", "127.0.0.1"].includes(address.hostname) && address.port !== "8080", origin);

async function connect() {
  const { CLONETUBE_BROWSER_CDP: endpoint, CLONETUBE_BROWSER_CDP_RELAY: relay } = process.env;
  assert(endpoint || relay, "Set the browser-scope CDP WebSocket URL or a WSL PowerShell CDP relay path");
  const events = new EventEmitter();
  const calls = new Map();
  let index = 0;
  function receive(line) {
    const message = JSON.parse(line);
    if (!message.id) return events.emit(message.method, message.params, message.sessionId);
    const call = calls.get(message.id);
    if (!call) return;
    calls.delete(message.id);
    if (message.error) call.reject(new Error(`${call.method}: ${message.error.message}`));
    else call.resolve(message.result);
  }
  let send, close;
  if (relay) {
    const windowsPath = execFileSync("wslpath", ["-w", relay], { encoding: "utf8" }).trim();
    const process = spawn(process.env.CLONETUBE_POWERSHELL ?? "powershell.exe", [
      "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", windowsPath,
    ], { stdio: ["pipe", "pipe", "inherit"] });
    const lines = createInterface({ input: process.stdout });
    const [ready] = await once(lines, "line");
    assert.equal(ready, "CONNECTED");
    lines.on("line", receive);
    send = (message) => process.stdin.write(`${message}\n`);
    close = () => process.stdin.end();
  } else {
    const socket = new WebSocket(endpoint);
    await once(socket, "open");
    socket.addEventListener("message", ({ data }) => receive(data));
    send = (message) => socket.send(message);
    close = () => socket.close();
  }
  function command(method, params = {}, sessionId) {
    const id = ++index;
    return new Promise((resolve, reject) => {
      const timeout = setTimeout(() => {
        calls.delete(id);
        reject(new Error(`CDP timeout for ${method}`));
      }, 15000);
      calls.set(id, { method,
        resolve: (value) => { clearTimeout(timeout); resolve(value); },
        reject: (error) => { clearTimeout(timeout); reject(error); },
      });
      send(JSON.stringify({ id, method, params, sessionId }));
    });
  }
  return { command, events, close };
}

const cdp = await connect();
const contexts = [];
const errors = [];
async function newPage() {
  const { browserContextId } = await cdp.command("Target.createBrowserContext");
  contexts.push(browserContextId);
  const { targetId } = await cdp.command("Target.createTarget", { url: "about:blank", browserContextId });
  const { sessionId } = await cdp.command("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params) => cdp.command(method, params, sessionId);
  await Promise.all([send("Page.enable"), send("Runtime.enable"), send("Network.enable")]);
  const requests = new Map();
  const responses = [];
  let navigations = 0;
  cdp.events.on("Network.requestWillBeSent", ({ requestId, request }, session) => {
    if (session === sessionId) requests.set(requestId, request);
  });
  cdp.events.on("Network.responseReceived", ({ requestId, response }, session) => {
    if (session !== sessionId) return;
    const request = requests.get(requestId);
    responses.push({ path: new URL(response.url).pathname, method: request?.method, status: response.status });
    requests.delete(requestId);
  });
  cdp.events.on("Page.frameNavigated", ({ frame }, session) => {
    if (session === sessionId && !frame.parentId) navigations++;
  });
  cdp.events.on("Runtime.exceptionThrown", ({ exceptionDetails }, session) => {
    if (session === sessionId) errors.push(exceptionDetails.exception?.description ?? exceptionDetails.text);
  });
  async function evaluate(operation, ...inputs) {
    const { result, exceptionDetails } = await send("Runtime.evaluate", {
      expression: `(${operation})(...${JSON.stringify(inputs)})`, returnByValue: true, awaitPromise: true,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
    return result.value;
  }
  async function wait(operation, ...inputs) {
    for (const stop = Date.now() + 12000; Date.now() < stop; await delay(75)) {
      const value = await evaluate(operation, ...inputs);
      if (value) return value;
    }
    throw new Error(`Expected browser content in ${operation.name || operation.toString()}`);
  }
  async function click(selector, text = null) {
    await send("Page.bringToFront");
    const point = await wait((selector, text) => {
      const target = [...document.querySelectorAll(selector)].find((element) =>
        (!text || element.textContent.trim() === text) && !element.disabled && element.getClientRects().length);
      if (!target) return;
      target.scrollIntoView({ block: "center" });
      const rect = target.getBoundingClientRect();
      return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
    }, selector, text).catch((error) => { throw new Error(`Cannot click ${selector}${text ? ` (${text})` : ""}`, { cause: error }); });
    await send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", clickCount: 1, ...point });
    await send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", clickCount: 1, ...point });
  }
  async function fill(selector, text) {
    await send("Page.bringToFront");
    await wait((selector) => {
      const input = document.querySelector(selector);
      if (!input || input.disabled) return false;
      input.focus();
      input.select();
      return true;
    }, selector);
    await send("Input.insertText", { text });
  }
  async function action(path, method, status, interact) {
    const start = responses.length;
    await interact();
    for (const stop = Date.now() + 12000; Date.now() < stop; await delay(50)) {
      const found = responses.slice(start).find((r) => r.path === "/api/v1" + path && r.method === method);
      if (!found) continue;
      assert.equal(found.status, status, `${method} ${path}`);
      return found;
    }
    throw new Error(`No browser response for ${method} ${path}`);
  }
  async function navigate(path) {
    await send("Page.navigate", { url: origin + path });
    await wait((path) => location.pathname === path && document.readyState !== "loading", path);
  }
  async function screenshot(name) {
    if (!screenshots) return;
    await send("Page.bringToFront");
    const { data } = await send("Page.captureScreenshot", { format: "png" });
    await writeFile(join(screenshots, name), Buffer.from(data, "base64"));
  }
  return { send, evaluate, wait, click, fill, action, navigate, screenshot, responses, navigations: () => navigations };
}

async function login(page, credential) {
  await page.navigate("/login");
  await page.fill('input[name="identifier"]', credential.username);
  await page.fill('input[name="password"]', credential.password);
  await page.action("/auth/login", "POST", 200, () => page.click('form button[type="submit"]', "Войти"));
  await page.wait((username) => !!document.querySelector(`[aria-label="Профиль @${username}"]`), credential.username);
}

const studioPath = `/me/videos/${id}`;
const watchPath = `/watch/${id}`;
const row = `tr:has(a.studio-title[href="${watchPath}"])`;
const menu = `${row} .studio-menu summary`;
const isOpen = (selector) => !!document.querySelector(selector)?.open;
const containsText = (selector, content) => [...document.querySelectorAll(selector)].some((element) =>
  element.textContent.includes(content) && element.getClientRects().length);

try {
  const owner = await newPage();
  const viewer = await newPage();
  for (const page of [owner, viewer]) {
    await page.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    await page.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "light" }] });
  }
  await login(owner, credentials.owner);
  await login(viewer, credentials.viewer);
  await owner.click('nav a[href="/studio"]');
  await owner.wait((selector) => !!document.querySelector(selector), row);
  const initial = await owner.evaluate((selector, watchPath, pending) => {
    const table = document.querySelector('table[aria-label="Мои видео"]');
    const row = table.querySelector(selector);
    const waiting = [...table.rows].find((item) => item.textContent.includes(pending));
    return {
      statsColumns: [...table.querySelectorAll("thead th")].filter((th) => th.textContent === "Лайки (%)").length,
      links: [...row.querySelectorAll("a")].map((link) => link.getAttribute("href")),
      separateWatch: [...row.querySelectorAll("button")].some((button) => button.textContent.trim() === "Смотреть"),
      pendingLinks: waiting.querySelectorAll("a").length,
      noReactions: waiting.querySelector('[aria-label="Реакций пока нет"]').textContent,
      ratio: row.querySelector("meter").value,
      exact: row.querySelector(".studio-reactions summary").title,
    };
  }, row, watchPath, pending);
  assert.deepEqual(initial, { statsColumns: 1, links: [watchPath, watchPath], separateWatch: false,
    pendingLinks: 0, noReactions: "—", ratio: 50, exact: "Лайки: 1, дизлайки: 1" });
  await owner.click(`${row} .studio-reactions summary`);
  await owner.wait(containsText, `${row} .studio-reactions[open] small`, initial.exact);
  await owner.screenshot("studio-reactions-light.png");

  await owner.click(menu);
  await owner.wait(isOpen, `${row} .studio-menu`);
  assert.equal(await owner.evaluate((selector) => document.querySelector(selector).textContent.includes("Приватный доступ"), row), false);
  await owner.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await owner.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await owner.wait((selector) => !document.querySelector(selector)?.open, `${row} .studio-menu`);
  await owner.click(menu);
  await owner.click("h1", "Мои видео");
  await owner.wait((selector) => !document.querySelector(selector)?.open, `${row} .studio-menu`);
  await owner.click(menu);
  await owner.click(`${row} .studio-menu button`, "Редактировать");
  const edited = `Новое название ${id.slice(0, 8)}`;
  await owner.fill('dialog[open] input[name="title"]', edited);
  await owner.fill('dialog[open] textarea[name="description"]', "Описание из браузера");
  await owner.action(studioPath, "PATCH", 200, () => owner.click("dialog[open] button", "Сохранить"));
  await owner.wait(containsText, `${row} .studio-title`, edited);
  await owner.wait(containsText, `${row} .studio-description`, "Описание из браузера");

  for (const visibility of ["PRIVATE", "PUBLIC", "PRIVATE"]) {
    await owner.evaluate((selector, value) => {
      const control = document.querySelector(selector);
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set.call(control, value);
      control.dispatchEvent(new Event("change", { bubbles: true }));
    }, `${row} select`, visibility);
    await owner.wait(containsText, "dialog[open] h2", "Изменить видимость");
    await owner.action(studioPath, "PATCH", 200, () => owner.click("dialog[open] button", "Сохранить"));
    await owner.wait((selector, value) => document.querySelector(selector)?.value === value, `${row} select`, visibility);
    await owner.wait(() => !document.querySelector("dialog[open]"));
  }
  await owner.click(menu);
  await owner.click(`${row} .studio-menu button`, "Приватный доступ");
  const username = credentials.viewer.username;
  const grantInput = 'dialog[open] input[name="username"]';
  const missing = `missing_${id.slice(0, 8)}`;
  await owner.fill(grantInput, missing);
  await owner.action(`${studioPath}/grants/${missing}`, "PUT", 404,
    () => owner.click("dialog[open] button", "Предоставить доступ"));
  await owner.wait((selector) => !!document.querySelector(selector), 'dialog[open] [role="alert"]');
  for (const input of [username, username.toUpperCase(), `@${username}`, `  ${username}  `]) {
    await owner.fill(grantInput, input);
    await owner.action(`${studioPath}/grants/${username}`, "PUT", 204,
      () => owner.click("dialog[open] button", "Предоставить доступ"));
    await owner.wait((selector) => document.querySelector(selector)?.value === "" &&
      !document.querySelector("dialog[open] .grant-form button")?.disabled, grantInput);
  }
  const revoke = `dialog[open] button[aria-label="Отозвать доступ @${username}"]`;
  await owner.wait(containsText, 'dialog[open] [role="status"]', `Доступ предоставлен @${username}.`);
  await owner.wait((selector) => !!document.querySelector(selector), revoke);
  await owner.screenshot("studio-private-access.png");

  await viewer.click('.sidebar a[href="/studio"]');
  await viewer.wait(() => !!document.querySelector('.studio-tabs a[href="/studio"][aria-current="page"]') &&
    !document.querySelector('.sidebar a[href="/shared-videos"]'));
  await viewer.click('.studio-tabs a[href="/shared-videos"]');
  await viewer.wait(() => !!document.querySelector('.studio-tabs a[href="/shared-videos"][aria-current="page"]'));
  await viewer.evaluate(() => history.back());
  await viewer.wait(() => location.pathname === "/studio" &&
    !!document.querySelector('.studio-tabs a[href="/studio"][aria-current="page"]'));
  await viewer.evaluate(() => history.forward());
  await viewer.wait(() => location.pathname === "/shared-videos" &&
    !!document.querySelector('.studio-tabs a[href="/shared-videos"][aria-current="page"]'));
  const beforeReload = viewer.navigations();
  await viewer.send("Page.reload");
  for (const end = Date.now() + 12000; viewer.navigations() === beforeReload && Date.now() < end;) await delay(50);
  assert(viewer.navigations() > beforeReload, "Reload must load the shared tab's direct URL");
  await viewer.wait(containsText, "main h1", "Доступные мне");
  await viewer.wait(containsText, `main a[href="${watchPath}"]`, edited);
  await viewer.screenshot("shared-videos.png");
  await viewer.click(`main a[href="${watchPath}"]`, edited);
  await viewer.wait((watchPath) => location.pathname === watchPath && !!document.querySelector("video"), watchPath);
  const start = 'button[aria-label="Воспроизвести видео"]';
  for (const end = Date.now() + 5000; Date.now() < end; await delay(100)) {
    if (await viewer.evaluate(() => (document.querySelector("video")?.currentTime ?? 0) > 0.2)) break;
    if (await viewer.evaluate((selector) => !!document.querySelector(selector), start)) {
      await viewer.click(start);
      break;
    }
  }
  await viewer.wait(() => document.querySelector("video")?.currentTime > 0.2);
  const streams = viewer.responses.filter((res) => res.path.startsWith(`/api/v1/videos/${id}/hls/`));
  assert(streams.some((response) => response.path.endsWith(".ts") && response.status === 200));
  console.log("Edge: metadata, visibility, statistics, menus, grants, shared catalog and playback passed");
  await owner.action(`${studioPath}/grants/${username}`, "DELETE", 204, () => owner.click(revoke));
  await owner.wait(containsText, 'dialog[open] [role="status"]', `Доступ @${username} отозван.`);
  await viewer.send("Page.reload");
  await viewer.wait(containsText, "h1,h2", "Видео недоступно");
  await viewer.navigate("/shared-videos");
  await viewer.wait(containsText, "h1,h2", "С вами пока не поделились видео");
  await owner.click('dialog[open] button[aria-label="Закрыть"]');

  await owner.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
  for (const theme of ["light", "dark"]) {
    await owner.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: theme }] });
    const visual = await owner.evaluate((selector) => {
      const colors = getComputedStyle(document.body);
      const brightness = (color) => color.match(/\d+/g).slice(0, 3).map(Number).reduce((a, b) => a + b);
      return { viewport: window.innerWidth, fits: document.documentElement.scrollWidth === document.documentElement.clientWidth,
        dark: brightness(colors.backgroundColor) < brightness(colors.color),
        dropdown: !!document.querySelector(selector)?.getClientRects().length };
    }, `${row} select`);
    assert.deepEqual(visual, { viewport: 360, fits: true, dark: theme === "dark", dropdown: true });
    await owner.screenshot(`studio-mobile-${theme}.png`);
  }
  await owner.click(menu);
  await owner.click(`${row} .studio-menu button`, "Удалить видео");
  await owner.wait(containsText, "dialog[open] p", `«${edited}»? Это действие необратимо.`);
  await owner.screenshot("studio-delete-confirmation.png");
  await owner.click("dialog[open] button", "Отмена");
  await owner.wait(() => !document.querySelector("dialog[open]"));
  assert.equal(owner.responses.filter((r) => r.method === "DELETE" && r.path === `/api/v1${studioPath}`).length, 0);
  await owner.click(menu);
  await owner.click(`${row} .studio-menu button`, "Удалить видео");
  const before = owner.navigations();
  await owner.action(studioPath, "DELETE", 204, () => owner.click("dialog[open] button", "Удалить навсегда"));
  await owner.wait((selector) => !document.querySelector(selector), row);
  assert.equal(owner.navigations(), before);
  assert.deepEqual(errors, []);
  console.log("Edge: edit, PUBLIC/PRIVATE, grant/revoke, real HLS playback, statistics, mobile light/dark, delete cancel and confirm passed");
} finally {
  for (const browserContextId of contexts) await cdp.command("Target.disposeBrowserContext", { browserContextId });
  cdp.close();
}
