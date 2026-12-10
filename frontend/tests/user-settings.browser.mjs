// Run with Node 26 and DevTools from a dedicated Microsoft Edge profile.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const {
  CLONETUBE_SETTINGS_ORIGIN: origin,
  CLONETUBE_SETTINGS_DEVTOOLS: devtools,
  CLONETUBE_SETTINGS_VIDEO: videoId,
  CLONETUBE_SETTINGS_EVIDENCE: evidence,
} = process.env;
assert.ok(origin && devtools && videoId, "Set the isolated origin, DevTools URL and public video ID");
const version = await (await fetch(devtools + "/json/version")).json();
assert.match(version.Browser, /^Edg\//);
const websocket = new URL(version.webSocketDebuggerUrl);
websocket.host = new URL(devtools).host;
const socket = new WebSocket(websocket);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", reject, { once: true });
});

let next = 0;
const pending = new Map();
const contexts = [];
socket.addEventListener("message", ({ data }) => {
  const message = JSON.parse(data);
  pending.get(message.id)?.(message);
  if (message.method === "Page.javascriptDialogOpening") {
    void send("Page.handleJavaScriptDialog", { accept: false }, message.sessionId).catch(() => {});
  }
});

function send(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    const id = ++next;
    const timeout = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`DevTools timeout: ${method}`));
    }, 20_000);
    pending.set(id, ({ result, error }) => {
      clearTimeout(timeout);
      pending.delete(id);
      if (error) reject(new Error(`${method}: ${error.message}`));
      else resolve(result);
    });
    socket.send(JSON.stringify({ id, method, params, sessionId }));
  });
}

const guestKey = "clonetube:preferences:guest";
const watchPath = "/watch/" + videoId;
const accountPath = "/api/v1/me/preferences";
const radioFields = ["theme", "density"];
function control(name, value) {
  if (name === "remember_volume") return `document.querySelector('input[name="remember_volume"]')`;
  const selector = `[name="${name}"]` + (value === undefined ? "" : `[value="${value}"]`);
  return `document.querySelector(${JSON.stringify(selector)})`;
}
function controlValue(name, property = "value") {
  if (radioFields.includes(name)) return `document.querySelector('[name="${name}"]:checked')?.value`;
  if (name === "comment_mode") {
    return `(${control(name)} ? ${control(name)}.checked ? "tree" : "flat" : undefined)`;
  }
  return `${control(name)}?.${property}`;
}
const button = (text, selector = "button") =>
  `[...document.querySelectorAll(${JSON.stringify(selector)})].find(node => (node.getAttribute("aria-label") ?? node.textContent).trim() === ${JSON.stringify(text)})`;
const link = (href, selector = "a") =>
  `[...document.querySelectorAll(${JSON.stringify(selector)})].find(node => node.getAttribute("href") === ${JSON.stringify(href)})`;

async function page({ seed = {}, blockedStorage = false, hangSession = false } = {}) {
  const { browserContextId } = await send("Target.createBrowserContext");
  contexts.push(browserContextId);
  const { targetId } = await send("Target.createTarget", { url: "about:blank", browserContextId });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  const command = (method, params) => send(method, params, sessionId);
  await command("Page.enable");
  await command("Page.addScriptToEvaluateOnNewDocument", { source: `
    if (location.origin === ${JSON.stringify(origin)}) {
      if (${blockedStorage}) {
        Object.defineProperty(window, "localStorage", {
          get: () => { throw new DOMException("Test blocks storage", "SecurityError"); },
        });
      } else if (!sessionStorage.settingsSeeded) {
        for (const [key, value] of Object.entries(${JSON.stringify(seed)})) localStorage.setItem(key, value);
        sessionStorage.settingsSeeded = "yes";
      }
    }
    window.preferenceRequests = [];
    const nativeFetch = window.fetch;
    window.fetch = async (url, options) => {
      if (${hangSession} && String(url) === "/api/v1/me") {
        return new Promise((resolve, reject) => {
          options.signal.addEventListener("abort", () => {
            window.sessionRequestAborted = true;
            reject(options.signal.reason);
          }, { once: true });
        });
      }
      if (window.holdChannelPatch && String(url) === "/api/v1/me/channel" && options?.method === "PATCH") {
        window.channelPatchPending = true;
        return new Promise((resolve, reject) => {
          options.signal.addEventListener("abort", () => {
            window.channelPatchAborted = true;
            reject(options.signal.reason);
          }, { once: true });
        });
      }
      if (String(url).endsWith(${JSON.stringify(accountPath)})) {
        if (window.holdPreferences && options?.method === "PUT") {
          await new Promise(resolve => { window.releasePreferences = resolve; });
        }
        preferenceRequests.push({ method: options?.method ?? "GET", body: options?.body ?? null });
        sessionStorage.preferenceRequestCount = String(Number(sessionStorage.preferenceRequestCount ?? 0) + 1);
        if (window.failPreferences) throw new TypeError("Test drops preference request");
      }
      return nativeFetch(url, options);
    };
    window.changeSetting = (node, value) => {
      if (node.type === "checkbox") {
        if (node.checked !== value) node.click();
        return;
      }
      const type = node.tagName === "SELECT" ? HTMLSelectElement : HTMLInputElement;
      Object.getOwnPropertyDescriptor(type.prototype, "value").set.call(node, value);
      node.dispatchEvent(new Event(node.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
    };
  ` });

  const run = async (expression) => {
    const result = await command("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true, userGesture: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text);
    return result.result.value;
  };
  async function wait(expression, label, timeout = 15_000) {
    const expires = Date.now() + timeout;
    while (Date.now() < expires) {
      const current = await run(expression).catch(() => false);
      if (current) return current;
      await delay(100);
    }
    throw new Error(`Timeout: ${label}`);
  }
  async function go(path) {
    await command("Page.navigate", { url: origin + path });
    await wait(`location.href === ${JSON.stringify(origin + path)} && document.readyState === "complete"`, path);
  }
  async function click(expression, label = expression) {
    await wait(`Boolean((${expression}) && !(${expression}).matches(':disabled,[aria-disabled="true"]'))`, label);
    await run(`(${expression}).focus({ preventScroll: true }); (${expression}).click(); true`);
  }
  async function change(name, value) {
    if (radioFields.includes(name)) {
      await click(control(name, value), name);
      return;
    }
    await wait(`Boolean(${control(name)}) && !${control(name)}.matches(":disabled")`, name);
    const inputValue = name === "comment_mode" ? value === "tree" : value;
    await run(`changeSetting(${control(name)}, ${JSON.stringify(inputValue)})`);
  }
  function value(name, property) {
    return run(controlValue(name, property));
  }
  async function key(key) {
    const windowsVirtualKeyCode = { Escape: 27, ArrowRight: 39 }[key];
    await command("Input.dispatchKeyEvent", { type: "keyDown", key, code: key, windowsVirtualKeyCode });
    await command("Input.dispatchKeyEvent", { type: "keyUp", key, code: key, windowsVirtualKeyCode });
  }
  async function settings() {
    await wait('location.pathname === "/settings" && document.querySelector("main h1")?.textContent === "Настройки"', "страница настроек");
  }
  async function screenshot(name) {
    if (!evidence) return;
    await mkdir(evidence, { recursive: true, mode: 0o700 });
    const { data } = await command("Page.captureScreenshot", { format: "png" });
    await writeFile(join(evidence, name + ".png"), Buffer.from(data, "base64"), { mode: 0o600 });
  }
  return { command, run, wait, go, click, change, value, key, settings, screenshot };
}

function metrics(tab, width) {
  return tab.command("Emulation.setDeviceMetricsOverride", {
    width, height: 900, deviceScaleFactor: 1, mobile: width < 500,
  });
}
function scheme(tab, value) {
  return tab.command("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value }] });
}
function actualTheme(tab) {
  return tab.run("getComputedStyle(document.documentElement).colorScheme");
}
function profileLink(tab, username) {
  return tab.click(`document.querySelector(${JSON.stringify(`summary[aria-label="Профиль @${username}"]`)})`, "меню профиля");
}
async function auth(tab, mode, account) {
  await tab.click(link(`/${mode}?next=%2Fsettings`, "main a"), mode);
  if (mode === "register") {
    await tab.change("username", account.username);
    await tab.change("email", `${account.username}@example.test`);
  } else {
    await tab.change("identifier", account.username);
  }
  await tab.change("password", account.password);
  await tab.click('document.querySelector("main button[type=submit]")', "отправка формы");
  await tab.settings();
  await tab.wait(`Boolean(document.querySelector(${JSON.stringify(`summary[aria-label="Профиль @${account.username}"]`)}))`, "вход");
}
async function logout(tab, account) {
  await profileLink(tab, account.username);
  await tab.click(button("Выйти", ".profile-popover button"), "выход");
  await tab.wait('Boolean(document.querySelector(".sign-in"))', "гостевая сессия");
}
async function browserApi(tab, path, method = "GET", body, requestHeaders = {}) {
  return tab.run(`(async () => {
    const headers = ${JSON.stringify(requestHeaders)};
    if (${JSON.stringify(method)} !== "GET") {
      window.testMutationCsrf ??= (await (await fetch("/api/v1/auth/csrf")).json()).csrf_token;
      headers["X-CSRF-Token"] = window.testMutationCsrf;
      headers["Content-Type"] = "application/json";
    }
    const result = await fetch(${JSON.stringify("/api/v1" + path)}, {
      method: ${JSON.stringify(method)}, headers, body: ${JSON.stringify(JSON.stringify(body))},
    });
    if (!result.ok) throw new Error("Unexpected API status: " + result.status);
    return result.status === 204 ? null : await result.json();
  })()`);
}
const account = () => ({ username: `settings_${randomUUID().replaceAll("-", "").slice(0, 12)}`, password: randomUUID() });
const saved = { theme: "dark", comment_mode: "tree", autoplay: false, autoplay_next: false, playback_rate: 1.5 };
const defaultAccount = { theme: "system", comment_mode: "flat", autoplay: true, autoplay_next: true, playback_rate: 1 };
const saveLabel = "Сохранить в аккаунте";
const restoreLabel = "Восстановить из аккаунта";
const resetDeviceLabel = "Сбросить настройки устройства";
const resetAccountLabel = "Сбросить настройки аккаунта";
const settingsHeader = 'header a[href="/settings"][aria-label="Настройки"]';

const feedback = (message) => `[...document.querySelectorAll(".settings-page .feedback")].some(node =>
  node.textContent.trim().includes(${JSON.stringify(message)}))`;
const pressMode = (mode) => `${button(mode, ".comment-modes button")}?.getAttribute("aria-pressed") === "true"`;
function currentToast(tab, message) {
  return tab.wait(`document.querySelector(".settings-toast[role=status]")?.textContent.includes(${JSON.stringify(message)})`, "уведомление: " + message);
}
async function openSettings(tab) {
  await tab.wait(`document.querySelectorAll(${JSON.stringify(settingsHeader)}).length === 1`, "одна ссылка настроек в шапке");
  assert.equal(await tab.run(`document.querySelectorAll(${JSON.stringify('header [href="/settings"]')}).length`), 1,
    "Header and profile menu cannot duplicate the settings entry");
  assert.equal(await tab.run('Boolean(document.querySelector("header .theme-menu"))'), false,
    "The settings link replaces the separate theme menu");
  await tab.click(`document.querySelector(${JSON.stringify(settingsHeader)})`, "прямой переход из шапки");
  await tab.settings();
}
async function checkNarrowHeader(tab) {
  await metrics(tab, 320);
  assert.equal(await tab.run(`(() => {
    const link = document.querySelector(${JSON.stringify(settingsHeader)});
    const { left, right, top, bottom } = link.getBoundingClientRect();
    const target = document.elementFromPoint((left + right) / 2, (top + bottom) / 2);
    return document.documentElement.scrollWidth === document.documentElement.clientWidth &&
      left >= 0 && right <= document.documentElement.clientWidth && link.contains(target);
  })()`), true, "Settings remains reachable in the 320 CSS px header");
}
async function confirmAction(tab, label, confirm, { cancel = false } = {}) {
  const trigger = button(label);
  await tab.click(trigger, label);
  await tab.wait('Boolean(document.querySelector("dialog[open]"))', label + ": открытый диалог");
  assert.equal(await tab.run('document.querySelector("dialog[open]").contains(document.activeElement)'), true);
  assert.equal(await tab.run('document.activeElement?.textContent'), "Отмена");
  assert.equal(await tab.run('document.querySelector("dialog[open] h2")?.textContent'), label + "?");
  if (cancel) await tab.key("Escape");
  else await tab.click(button(confirm, "dialog[open] button"), confirm);
  await tab.wait('!document.querySelector("dialog[open]")', label + ": закрытый диалог");
  await tab.wait(`document.activeElement === ${trigger}`, "возврат фокуса");
}
const accountSnapshot = (tab, id) => browserApi(tab, "/me/preferences", "GET", undefined, { "X-Preferences-Account": id });

async function setAndCheck(tab, preferences) {
  for (const [field, expected] of Object.entries(preferences)) {
    await tab.change(field, expected);
    assert.equal(await tab.value(field, typeof expected === "boolean" ? "checked" : "value"), expected, field);
  }
}

async function checkValues(tab, preferences) {
  for (const [field, expected] of Object.entries(preferences)) {
    await tab.wait(`${controlValue(field, typeof expected === "boolean" ? "checked" : "value")} === ${JSON.stringify(expected)}`, field);
  }
}

const defaultValues = {
  ...defaultAccount, density: "standard", quality: "auto", playback_rate: "1", remember_volume: true,
};
const savedValues = { ...saved, playback_rate: "1.5" };

async function checkMiniatures(tab) {
  const miniatures = (field, option) => `${control(field, option)}.closest("label")`;
  assert.deepEqual(await tab.run(`[...(${miniatures("theme", "system")}).querySelectorAll(".settings-mini-screen")]
    .map(node => [node.dataset.tone, getComputedStyle(node).backgroundColor, getComputedStyle(node).clipPath])`).then(panels => {
    assert.notEqual(panels[0][1], panels[1][1], "System preview renders two different surface colors");
    assert.notEqual(panels[1][2], "none", "One half of the system miniature is clipped");
    return panels.map(([tone]) => tone);
  }), ["light", "dark"]);
  assert.deepEqual(await tab.run(`["standard", "compact"].map(value =>
    document.querySelector('input[name=density][value=' + value + ']').closest("label")
      .querySelectorAll(".settings-mini-card").length)`), [4, 8]);
}

async function checkGuest() {
  const tab = await page();
  await metrics(tab, 1920);
  await scheme(tab, "light");
  await tab.go("/");
  await tab.wait('Boolean(document.querySelector(".catalog-grid .catalog-item"))', "каталог с видео");
  const columns = () => tab.run('getComputedStyle(document.querySelector(".catalog-grid")).gridTemplateColumns.split(" ").length');
  const standardColumns = await columns();
  assert.ok(standardColumns >= 3);
  await openSettings(tab);
  await checkValues(tab, defaultValues);
  assert.equal(await tab.run(`document.querySelectorAll('input[type="radio"][name="theme"]').length`), 3);
  assert.equal(await tab.run(`document.querySelectorAll('input[type="radio"][name="density"]').length`), 2);
  await checkMiniatures(tab);
  assert.match(await tab.run(`${control("comment_mode")}.labels[0].textContent`), /Древовидные обсуждения/);
  assert.match(await tab.run(`${control("remember_volume")}.labels[0].textContent`), /^Запоминать$/);

  assert.equal(await tab.run(`Boolean(${button(resetDeviceLabel)}) && !(${button(resetAccountLabel)})`), true);
  assert.equal(await tab.run('document.querySelector(".settings-page").textContent.includes("CloneTube запомнит ваши настройки на этом устройстве")'), true);
  assert.equal(await tab.run('document.querySelector(".settings-page").textContent.includes("CloneTube использует данные о взаимодействии с видео для работы счётчиков просмотров и сохраняет ваши предпочтения для удобства использования сервиса")'), true);

  assert.equal(await actualTheme(tab), "light");
  await scheme(tab, "dark");
  assert.equal(await actualTheme(tab), "dark");
  await setAndCheck(tab, { theme: "light" });
  assert.equal(await actualTheme(tab), "light");
  await tab.run(`${control("theme", "light")}.focus()`);
  await tab.key("ArrowRight");
  await checkValues(tab, { theme: "dark" });
  assert.equal(await actualTheme(tab), "dark");
  await tab.screenshot("settings-wide-dark");
  await metrics(tab, 3440);
  assert.equal(await tab.run("document.documentElement.scrollWidth === document.documentElement.clientWidth"), true, "No ultrawide horizontal overflow");
  const contentWidth = await tab.run('document.querySelector(".settings-page").getBoundingClientRect().width');
  assert.ok(contentWidth < 1500, "Settings controls stay in a readable column at 3440 CSS px");
  await metrics(tab, 1920);

  const preview = 'document.querySelector(".settings-discussion")';
  await tab.wait(`${preview}?.getBoundingClientRect().height > 0`, "превью обсуждения");
  const guides = () => tab.run(`${preview}.querySelectorAll(".comment-rail").length`);
  assert.equal(await guides(), 0);
  await setAndCheck(tab, { density: "compact", comment_mode: "tree", remember_volume: false, volume: "37" });
  assert.ok(await guides() > 0, "Tree discussion preview draws the thread guides");
  await tab.click(button("Свернуть ветку", ".settings-discussion button"));
  assert.ok(await tab.run(`${preview}.querySelectorAll("li[hidden]").length`) > 0);
  await tab.click(button("Раскрыть ветку", ".settings-discussion button"));
  assert.equal(await tab.run(`${preview}.querySelectorAll("li[hidden]").length`), 0);
  await tab.run(`${preview}.scrollIntoView({ block: "center" })`);
  await tab.screenshot("settings-wide-tree-dark");
  await setAndCheck(tab, { remember_volume: true });
  assert.equal(await tab.run(`Boolean(${control("volume")})`), false, "Saved volume hides the default slider");
  await setAndCheck(tab, { remember_volume: false });
  await checkValues(tab, { volume: "37" });
  assert.equal(await tab.run('document.querySelector("dialog[open]") === null && !document.querySelector(".settings-toast")?.textContent.trim()'), true);

  await tab.go("/");
  await tab.wait('Boolean(document.querySelector(".catalog-grid .catalog-item"))', "компактный каталог");
  assert.ok(await columns() > standardColumns, "Compact layout must show more columns at 1920 CSS px");
  await tab.go(watchPath);
  await tab.wait(pressMode("Дерево"), "дерево в обсуждении");
  await tab.click(button("Обычный", ".comment-modes button"));
  await tab.wait(pressMode("Обычный"), "обычный режим в обсуждении");
  await openSettings(tab);
  await checkValues(tab, { comment_mode: "flat", density: "compact", volume: "37", theme: "dark" });
  await metrics(tab, 360);
  assert.equal(await tab.run("document.documentElement.scrollWidth === document.documentElement.clientWidth"), true, "No mobile horizontal overflow");
  assert.equal(await tab.run('document.querySelector("main h1").getBoundingClientRect().left >= 0'), true);
  await tab.screenshot("settings-mobile-dark");
  await setAndCheck(tab, { theme: "light" });
  await tab.screenshot("settings-mobile-light");
  await checkNarrowHeader(tab);
  await tab.go("/settings");
  await tab.settings();
  await checkValues(tab, { density: "compact", volume: "37", theme: "light", comment_mode: "flat" });
  await confirmAction(tab, resetDeviceLabel, "Сбросить", { cancel: true });
  await checkValues(tab, { theme: "light", density: "compact", volume: "37" });
  assert.equal(await tab.run("Number(sessionStorage.preferenceRequestCount ?? 0)"), 0, "Guest must not call the preferences API");
  console.log("Гость: одна ссылка настроек, radio и клавиатура, три темы, обычная и компактная лента, два режима обсуждений, скрытие ползунка, reload, Escape и ширины 320/360/1920/3440 пройдены.");
}

async function checkStorage() {
  const legacy = await page({ seed: {
    "clonetube-theme": "dark",
    "clonetube:comment-mode": "tree",
    "clonetube:player-audio": JSON.stringify({ volume: 0.19, muted: true }),
  } });
  await legacy.go("/settings");
  await legacy.settings();
  await checkValues(legacy, { theme: "dark", comment_mode: "tree" });
  const migrated = await legacy.run(`JSON.parse(localStorage.getItem(${JSON.stringify(guestKey)}))`);
  assert.equal(migrated.version, 1);
  assert.equal(migrated.preferences.last_volume, 0.19);
  assert.equal(migrated.preferences.last_muted, true);

  for (const badValue of ["{not json", JSON.stringify({ version: 999, preferences: { theme: "dark" } })]) {
    const bad = await page({ seed: { [guestKey]: badValue } });
    await bad.go("/settings");
    await bad.settings();
    await checkValues(bad, defaultValues);
    await setAndCheck(bad, { theme: "light" });
    await bad.go("/settings");
    await checkValues(bad, { theme: "light" });
  }

  const previous = await page({ seed: {
    [guestKey]: JSON.stringify({ version: 1, preferences: { autoplay_next: false } }),
  } });
  await previous.go("/settings");
  await previous.settings();
  await checkValues(previous, { autoplay_next: false });

  const blocked = await page({ blockedStorage: true });
  await blocked.go("/settings");
  await blocked.settings();
  await checkValues(blocked, defaultValues);
  await blocked.wait(feedback("Хранилище браузера недоступно"), "диагностика localStorage");
  await setAndCheck(blocked, { theme: "light", comment_mode: "tree" });
  assert.equal(await actualTheme(blocked), "light");

  const hanging = await page({ hangSession: true });
  await hanging.go(watchPath);
  await hanging.wait('window.sessionRequestAborted && Boolean(document.querySelector(".hls-player video"))', "watch после прерывания /me");
  await openSettings(hanging);
  await checkValues(hanging, defaultValues);
  console.log("Миграция темы, режима и звука, повреждённое и устаревшее хранилище, запрет хранения, сохранение прежнего явного автоперехода и зависший /me пройдены.");
}

async function checkAccounts() {
  const first = account();
  const second = account();
  const device = await page();
  const otherDevice = await page();
  const freshDevice = await page();
  await device.go("/");
  await openSettings(device);
  const localRegistration = { theme: "light", comment_mode: "tree", autoplay_next: false, playback_rate: "1.25" };
  await setAndCheck(device, { ...localRegistration, remember_volume: false, volume: "37" });
  await auth(device, "register", first);
  await checkValues(device, { ...localRegistration, remember_volume: false, volume: "37" });
  const firstId = (await browserApi(device, "/me")).id;
  assert.deepEqual(await accountSnapshot(device, firstId), { ...defaultAccount, ...localRegistration, playback_rate: 1.25 });
  assert.equal(await device.run('document.querySelector(".settings-page").textContent.includes("Хотите использовать свои предпочтения на других устройствах? Сохраните их в аккаунте")'), true);
  const channel = "/channel/" + first.username;
  await device.click(link(channel + "?edit=1", "main a"), "редактирование профиля канала");
  await device.wait('Boolean(document.querySelector(".channel-editor"))', "открытая форма редактирования");
  await device.click(button("Отмена", ".channel-editor button"), "выход из редактирования");
  await device.wait(`location.pathname === ${JSON.stringify(channel)} && !location.search`, "адрес канала после отмены");
  await device.go(channel);
  await device.wait('Boolean(document.querySelector(".channel-heading h1"))', "канал после перезагрузки");
  assert.equal(await device.run('Boolean(document.querySelector(".channel-editor"))'), false);
  await openSettings(device);
  await device.click(link(channel, "main a"), "ссылка на канал");
  await device.wait(`location.pathname === ${JSON.stringify(channel)} && !location.search`, "переход на канал");
  await openSettings(device);
  await device.click(link(channel + "?edit=1", "main a"), "повторное открытие профиля");
  await device.wait('Boolean(document.querySelector(".channel-editor input"))', "поле отображаемого имени");
  await device.run(`window.holdChannelPatch = true;
    changeSetting(document.querySelector(".channel-editor input"), "Несохраненное имя");`);
  await device.click(button("Сохранить", ".channel-editor button"), "начало сохранения профиля");
  await device.wait("window.channelPatchPending", "задержанный PATCH профиля");
  await openSettings(device);
  await device.wait("window.channelPatchAborted", "отмена PATCH при уходе");
  assert.equal(await device.run("location.pathname"), "/settings");

  await otherDevice.go("/settings");
  await otherDevice.settings();
  await auth(otherDevice, "login", first);
  await checkValues(otherDevice, { ...localRegistration, remember_volume: true });
  assert.equal(await otherDevice.run(`Boolean(${control("volume")})`), false, "Local device settings are not initialized from the account");
  assert.equal(await otherDevice.run('preferenceRequests.some(record => record.method === "GET")'), true,
    "Registration captured allowed guest preferences on the server");
  await setAndCheck(otherDevice, { remember_volume: false, volume: "61", density: "compact", quality: "best" });

  await metrics(device, 360);
  assert.equal(await device.run("document.documentElement.scrollWidth === document.documentElement.clientWidth"), true);
  await device.screenshot("settings-mobile-account");
  await checkNarrowHeader(device);
  await metrics(device, 1920);
  await setAndCheck(device, savedValues);
  await setAndCheck(device, { density: "compact", remember_volume: false, quality: "data-saver", volume: "23" });
  await device.run("window.holdPreferences = true");
  await device.click(button(saveLabel));
  await device.wait(`window.releasePreferences && ${button(saveLabel)}?.getAttribute("aria-disabled") === "true"`, "сохранение в работе");
  await device.run("window.holdPreferences = false; window.releasePreferences()");
  await currentToast(device, "Настройки сохранены в аккаунте.");
  const outgoing = await device.run('JSON.parse(preferenceRequests.findLast(record => record.method === "PUT").body)');
  assert.deepEqual(outgoing, saved, "A synchronized update sends only the five account settings");
  assert.deepEqual(await accountSnapshot(device, firstId), saved);
  await device.wait('!document.querySelector(".settings-toast")?.textContent.trim()', "toast скрывается");
  await otherDevice.go("/settings");
  const otherValues = { ...localRegistration, remember_volume: false, volume: "61", density: "compact", quality: "best" };
  await checkValues(otherDevice, otherValues);
  assert.deepEqual(await otherDevice.run("preferenceRequests"), [], "Established local profile is the source of applied preferences");

  await freshDevice.go("/settings");
  await auth(freshDevice, "login", first);
  await checkValues(freshDevice, { ...savedValues, quality: "auto", density: "standard", remember_volume: true });
  await device.run("window.failPreferences = true");
  await setAndCheck(device, { theme: "system" });
  await device.click(button(saveLabel));
  await device.wait(feedback("Не удалось связаться с сервером"), "ошибка сохранения");
  await confirmAction(device, restoreLabel, "Восстановить");
  await device.wait(feedback("Не удалось связаться с сервером"), "ошибка восстановления");
  await checkValues(device, { theme: "system", volume: "23", density: "compact" });
  await device.run("window.failPreferences = false");
  await confirmAction(device, restoreLabel, "Восстановить");
  await currentToast(device, "Настройки восстановлены из аккаунта.");
  await checkValues(device, { ...savedValues, volume: "23", quality: "data-saver", density: "compact", remember_volume: false });

  const syntheticText = "Проверка сохранности данных №14.4.1 " + randomUUID();
  const playlist = await browserApi(device, "/playlists", "POST", { title: syntheticText, description: "", visibility: "PRIVATE" });
  const commentPath = `/videos/${videoId}/comments`;
  const comment = await browserApi(device, commentPath, "POST", { content: syntheticText });
  async function checkUnrelatedData() {
    assert.equal((await browserApi(device, "/me")).id, firstId, "Reset kept the authenticated account");
    assert.equal((await browserApi(device, "/playlists/" + playlist.id)).title, syntheticText);
    assert.ok((await browserApi(device, commentPath)).items.some((item) => item.id === comment.id && item.content === syntheticText));
  }
  try {
    await confirmAction(device, resetDeviceLabel, "Сбросить");
    await currentToast(device, "Настройки устройства сброшены.");
    await checkValues(device, defaultValues);
    assert.deepEqual(await accountSnapshot(device, firstId), saved, "Local reset must not change the stored account snapshot");
    await checkUnrelatedData();
    await confirmAction(device, restoreLabel, "Восстановить");
    await currentToast(device, "Настройки восстановлены из аккаунта.");
    await checkValues(device, { ...savedValues, quality: "auto", density: "standard", remember_volume: true });

    await confirmAction(device, resetAccountLabel, "Сбросить", { cancel: true });
    assert.deepEqual(await accountSnapshot(device, firstId), saved, "Escape keeps the stored account snapshot");
    await confirmAction(device, resetAccountLabel, "Сбросить");
    await currentToast(device, "Настройки аккаунта сброшены.");
    assert.deepEqual(await accountSnapshot(device, firstId), defaultAccount, "Account reset writes defaults to the real API");
    await checkValues(device, { ...savedValues, quality: "auto", density: "standard", remember_volume: true });
    await device.run("delete window.testMutationCsrf");
    await checkUnrelatedData();
    await otherDevice.go("/settings");
    await checkValues(otherDevice, otherValues);
    await confirmAction(otherDevice, restoreLabel, "Восстановить");
    await currentToast(otherDevice, "Настройки восстановлены из аккаунта.");
    await checkValues(otherDevice, { ...defaultValues, remember_volume: false, volume: "61", density: "compact", quality: "best" });
  } finally {
    await browserApi(device, commentPath + "/" + comment.id, "DELETE");
    await browserApi(device, "/playlists/" + playlist.id, "DELETE");
  }

  const expectedGuest = { ...localRegistration, remember_volume: false, volume: "37" };
  // Three profiles share Nginx's CSRF limit of 30 requests per minute and a burst of 10.
  await delay(4_000);
  await logout(device, first);
  await checkValues(device, expectedGuest);
  await setAndCheck(device, { theme: "system", playback_rate: "0.75" });
  await delay(4_000);
  await auth(device, "register", second);
  await checkValues(device, { theme: "system", playback_rate: "0.75" });
  await setAndCheck(device, { theme: "light", density: "compact" });
  await logout(device, second);
  await checkValues(device, { theme: "system", density: "standard", playback_rate: "0.75" });
  // Registration and login share a budget of five requests per minute per IP.
  await delay(12_000);
  await auth(device, "login", first);
  await checkValues(device, { ...savedValues, density: "standard" });
  await logout(device, first);
  await delay(12_000);
  await auth(device, "login", second);
  await checkValues(device, { theme: "light", density: "compact", playback_rate: "0.75" });
  console.log("Аккаунты: регистрация, новый браузер, явные сохранение и восстановление, независимые сбросы с сохранением данных, toast, Escape, ошибки сети, выход и изоляция пройдены.");
}

async function checkSignedInLayout() {
  const tab = await page();
  await metrics(tab, 360);
  await tab.go("/");
  await openSettings(tab);
  await auth(tab, "register", account());
  await tab.screenshot("settings-mobile-account");
  await checkNarrowHeader(tab);
  console.log("Шапка авторизованного пользователя: ссылка настроек доступна на 320 CSS px.");
}

async function checkMonochrome(tab) {
  const saturated = await tab.run(String.raw`(() => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    const violations = new Set();
    for (const element of document.querySelectorAll(".settings-mini-screen, .settings-mini-screen *")) {
      const styles = getComputedStyle(element);
      const gradientColors = styles.backgroundImage.match(/(?:rgba?\([^)]*\)|color\([^)]*\)|#[\da-f]{3,8})/gi) ?? [];
      const colors = [
        ["background", styles.backgroundColor], ...gradientColors.map(color => ["gradient", color]),
      ];
      for (const side of ["Top", "Right", "Bottom", "Left"]) {
        if (styles["border" + side + "Style"] !== "none" && Number.parseFloat(styles["border" + side + "Width"]) > 0) {
          colors.push(["border", styles["border" + side + "Color"]]);
        }
      }
      if (element instanceof SVGElement) colors.push(["fill", styles.fill], ["stroke", styles.stroke]);
      if ([...element.childNodes].some(node => node.nodeType === Node.TEXT_NODE && node.textContent.trim())) {
        colors.push(["text", styles.color]);
      }
      for (const [part, color] of colors) {
        context.clearRect(0, 0, 1, 1);
        context.fillStyle = "transparent";
        context.fillStyle = color;
        context.fillRect(0, 0, 1, 1);
        const [red, green, blue, alpha] = context.getImageData(0, 0, 1, 1).data;
        if (alpha && Math.max(red, green, blue) - Math.min(red, green, blue) > 2) {
          violations.add(element.localName + " " + part + ": " + color);
        }
      }
    }
    return [...violations];
  })()`);
  assert.deepEqual(saturated, [], "Settings miniatures use grayscale in all painted details");
}

async function checkVolumeRow(tab, expected) {
  await checkValues(tab, { remember_volume: false, volume: expected });
  const result = await tab.run(`(() => {
    const row = document.querySelector(".settings-volume-row");
    if (!row) return null;
    const caption = row.firstElementChild;
    const slider = row.querySelector('input[type="range"]');
    const percent = row.querySelector(".settings-volume-level > span");
    if (!slider || !percent) return null;
    const [label, input, value] = [caption, slider, percent].map(node => node.getBoundingClientRect());
    const center = box => (box.top + box.bottom) / 2;
    const text = document.createRange();
    text.selectNodeContents(caption);
    return {
      accessName: slider.getAttribute("aria-label"),
      percentage: percent.textContent.trim(),
      singleLine: text.getClientRects().length === 1 && Math.abs(center(input) - center(value)) <= 4,
      sequence: input.right <= value.left && (label.right <= input.left || label.bottom <= input.top),
      fits: label.left >= 0 && value.right <= document.documentElement.clientWidth && input.width >= 45,
    };
  })()`);
  assert.deepEqual(result, {
    accessName: "Громкость по умолчанию", percentage: expected + "%", singleLine: true, sequence: true, fits: true,
  });
}

async function checkAccountButtons(tab, width) {
  await tab.wait('Boolean(document.querySelector(".settings-account-actions"))', "группа действий аккаунта");
  await tab.run('document.querySelector(".settings-account-actions").scrollIntoView({ block: "center" })');
  const layout = await tab.run(`(() => {
    const [save, restore] = document.querySelectorAll(".settings-account-actions button");
    if (!save || !restore) return null;
    const primary = getComputedStyle(save);
    const secondary = getComputedStyle(restore);
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    const surface = [document.documentElement, document.body].map(element => getComputedStyle(element).backgroundColor);
    const luminance = (...colors) => {
      context.clearRect(0, 0, 1, 1);
      for (const color of ["white", ...surface, ...colors]) {
        context.fillStyle = color;
        context.fillRect(0, 0, 1, 1);
      }
      const linear = [...context.getImageData(0, 0, 1, 1).data].slice(0, 3).map(value => {
        const channel = value / 255;
        return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
    };
    const fill = luminance(secondary.backgroundColor);
    const outline = luminance(secondary.backgroundColor, secondary.borderTopColor);
    const frameContrast = (Math.max(fill, outline) + 0.05) / (Math.min(fill, outline) + 0.05);
    const [left, right] = [save, restore].map(node => node.getBoundingClientRect());
    const clickable = (button, box) => button.contains(document.elementFromPoint(
      (box.left + box.right) / 2, (box.top + box.bottom) / 2));
    return {
      labels: [save.textContent.trim(), restore.textContent.trim()],
      equal: Math.abs(left.width - right.width) < 1 && Math.abs(left.height - right.height) < 1,
      placement: Math.abs(left.top - right.top) < 1 && left.right <= right.left
        ? "row" : Math.abs(left.left - right.left) < 1 && left.bottom <= right.top ? "column" : "overlap",
      primary: primary.backgroundColor !== "rgba(0, 0, 0, 0)" && primary.backgroundColor !== secondary.backgroundColor,
      outline: secondary.borderTopStyle === "solid" && Number.parseFloat(secondary.borderTopWidth) >= 1
        && frameContrast >= 3,
      clickable: clickable(save, left) && clickable(restore, right),
    };
  })()`);
  assert.deepEqual(layout, {
    labels: [saveLabel, restoreLabel], equal: true, placement: width <= 420 ? "column" : "row",
    primary: true, outline: true, clickable: true,
  });
}

async function checkPolish() {
  const tab = await page();
  await metrics(tab, 1920);
  await tab.go("/");
  await openSettings(tab);
  await checkValues(tab, defaultValues);
  assert.equal(await tab.run('Boolean(document.querySelector(".settings-account-actions"))'), false);
  await checkMiniatures(tab);
  await setAndCheck(tab, { theme: "light" });
  await tab.run(`${control("theme", "light")}.focus()`);
  await tab.key("ArrowRight");
  await checkValues(tab, { theme: "dark" });
  await setAndCheck(tab, { remember_volume: false, volume: "37" });
  for (const [width, theme] of [[1920, "light"], [1920, "dark"], [460, "light"], [460, "dark"], [320, "light"], [320, "dark"]]) {
    await metrics(tab, width);
    await setAndCheck(tab, { theme });
    assert.equal(await actualTheme(tab), theme);
    assert.equal(await tab.run("document.documentElement.scrollWidth === document.documentElement.clientWidth"), true);
    await checkMonochrome(tab);
    await checkVolumeRow(tab, "37");
    if (width === 320) await checkNarrowHeader(tab);
    await tab.run('window.scrollTo(0, 0)');
    await tab.screenshot(`settings-polish-guest-${width}-${theme}`);
  }
  await setAndCheck(tab, { remember_volume: true });
  assert.equal(await tab.run(`Boolean(${control("volume")})`), false);
  await setAndCheck(tab, { remember_volume: false });
  await checkVolumeRow(tab, "37");
  await tab.go("/settings");
  await tab.settings();
  await checkVolumeRow(tab, "37");
  await tab.run('document.querySelector(".settings-volume-row").scrollIntoView({ block: "center" })');
  await tab.screenshot("settings-polish-volume-320");
  console.log("Гость: монохромные миниатюры, системное разделение, 4/8 карточек, клавиатура и строка громкости со значением после переключения и reload пройдены в светлой и тёмной темах.");

  const owner = account();
  await auth(tab, "register", owner);
  await tab.go("/");
  await tab.wait(`Boolean(document.querySelector(${JSON.stringify(`summary[aria-label="Профиль @${owner.username}"]`)}))`, "вход");
  await openSettings(tab);
  for (const [width, theme] of [[1920, "light"], [1920, "dark"], [460, "light"], [460, "dark"], [320, "light"], [320, "dark"]]) {
    await metrics(tab, width);
    await setAndCheck(tab, { theme });
    assert.equal(await tab.run("document.documentElement.scrollWidth === document.documentElement.clientWidth"), true);
    await checkMonochrome(tab);
    await checkVolumeRow(tab, "37");
    if (width === 320) await checkNarrowHeader(tab);
    await checkAccountButtons(tab, width);
    await tab.screenshot(`settings-polish-account-${width}-${theme}`);
  }
  await tab.click(button(saveLabel, ".settings-account-actions button"));
  await currentToast(tab, "Настройки сохранены в аккаунте.");
  await setAndCheck(tab, { theme: "light" });
  await confirmAction(tab, restoreLabel, "Восстановить");
  await currentToast(tab, "Настройки восстановлены из аккаунта.");
  await checkValues(tab, { theme: "dark" });
  await checkVolumeRow(tab, "37");
  console.log("Аккаунт: одна ссылка настроек, доступность на 320 CSS px, одинаковые кнопки сохранения и восстановления, заливка и рамка пройдены в обеих темах.");
}

async function checkClosingLayout() {
  const tab = await page();
  await metrics(tab, 1440);
  await tab.go("/settings");
  await tab.settings();
  const level = `document.querySelector('.settings-volume-level')`;
  await checkValues(tab, { remember_volume: true });
  assert.equal(await tab.run(`Boolean(${level})`), false);
  await setAndCheck(tab, { remember_volume: false, volume: "37" });
  await checkVolumeRow(tab, "37");
  await auth(tab, "register", account());
  for (const [width, theme] of [[1440, "light"], [360, "dark"]]) {
    await metrics(tab, width);
    await setAndCheck(tab, { theme, remember_volume: false });
    await checkVolumeRow(tab, "37");
    await checkAccountButtons(tab, width === 360 ? 320 : width);
    assert.equal(await tab.run(`(() => {
      const starts = [...document.querySelectorAll('section[aria-labelledby="settings-account"], section[aria-labelledby="settings-privacy"], .settings-footer')]
        .map(section => section.querySelector(".settings-actions").getBoundingClientRect().left);
      return Math.max(...starts) - Math.min(...starts) < 1;
    })()`), true, "Account, privacy and footer controls start at the same line");
    await tab.screenshot(`closing-actions-${width}`);
    await tab.run('document.querySelector(".settings-volume-row").scrollIntoView({ block: "center" })');
    await tab.screenshot(`closing-volume-${width}`);
  }
  await setAndCheck(tab, { remember_volume: true });
  assert.equal(await tab.run(`Boolean(${level})`), false);
  await setAndCheck(tab, { remember_volume: false });
  await checkVolumeRow(tab, "37");
  console.log("Громкость, сохранение значения, выравнивание и иерархия кнопок прошли на 360/1440 CSS px.");
}

try {
  console.log(version.Browser);
  const scenario = process.env.CLONETUBE_SETTINGS_CASE;
  if (scenario === "closing") {
    await checkClosingLayout();
  } else if (scenario === "polish") {
    await checkPolish();
  } else {
    await checkGuest();
    if (scenario === "layout") {
      await checkSignedInLayout();
    } else {
      await checkAccounts();
      await checkStorage();
    }
  }
} finally {
  for (const browserContextId of contexts) {
    await send("Target.disposeBrowserContext", { browserContextId }).catch(() => {});
  }
  socket.close();
}
