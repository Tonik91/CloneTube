// Run with Node 24+ and Microsoft Edge DevTools on the dedicated comment stand.
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { randomUUID } from "node:crypto";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const { CLONETUBE_THREADS_ORIGIN: origin, CLONETUBE_THREADS_DEVTOOLS: devtools,
  CLONETUBE_THREADS_VIDEO: video, CLONETUBE_THREADS_EVIDENCE: evidence, CLONETUBE_THREADS_QA_LINK: qaLink } = process.env;
assert.ok(origin && devtools && video, "Set the isolated origin, Edge DevTools URL and demo video UUID");
const prefix = `/videos/${video}/comments`;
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
socket.addEventListener("message", ({ data }) => {
  const message = JSON.parse(data);
  pending.get(message.id)?.(message);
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

const { browserContextId } = await send("Target.createBrowserContext");
let api;
let testRoot;
let testReply;
let pagingRoot;
try {
  const { targetId } = await send("Target.createTarget", { url: "about:blank", browserContextId });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  const command = (method, params) => send(method, params, sessionId);
  await command("Page.enable");
  await command("Page.addScriptToEvaluateOnNewDocument", { source: `
    window.replyGets = [];
    const originalFetch = window.fetch;
    window.fetch = (...args) => {
      if (String(args[0]).includes("/replies?") && !args[1]?.method) replyGets.push(String(args[0]));
      return originalFetch(...args);
    };
    HTMLMediaElement.prototype.play = () => Promise.reject(new DOMException("Test does not start playback", "NotAllowedError"));
    window.threadTestCsrf = null;
    window.threadTestApi = async (path, method, body) => {
      const headers = {};
      if (method !== "GET") {
        threadTestCsrf ??= (await (await fetch("/api/v1/auth/csrf")).json()).csrf_token;
        headers["X-CSRF-Token"] = threadTestCsrf;
      }
      if (body !== undefined) headers["Content-Type"] = "application/json";
      const r = await fetch("/api/v1" + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
      return { status: r.status, body: r.status === 204 ? null : await r.json() };
    };
    window.setCommentText = (selector, value) => {
      const control = document.querySelector(selector);
      control.focus();
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(control, value);
      control.dispatchEvent(new Event("input", { bubbles: true }));
    };
    window.clickCommentButton = (selector, caption) => {
      const button = [...document.querySelectorAll(selector)].find(b => (b.getAttribute("aria-label") ?? b.textContent).trim().startsWith(caption));
      if (!button || button.disabled) throw new Error("Missing button: " + caption);
      button.click();
    };
  ` });

  const run = async (expression) => {
    const result = await command("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true, userGesture: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text);
    return result.result.value;
  };
  async function wait(expression, label) {
    const deadline = Date.now() + 15_000;
    do {
      try {
        const value = await run(expression);
        if (value) return value;
      } catch {
        // Navigation can briefly replace the execution context.
      }
      await delay(100);
    } while (Date.now() < deadline);
    throw new Error(`Timeout: ${label}`);
  }
  api = (path, method = "GET", data) => run(`threadTestApi(${JSON.stringify(path)}, ${JSON.stringify(method)}, ${JSON.stringify(data)})`);
  const click = (selector, name) => run(`clickCommentButton(${JSON.stringify(selector)}, ${JSON.stringify(name)})`);
  const fill = (selector, value) => run(`setCommentText(${JSON.stringify(selector)}, ${JSON.stringify(value)})`);
  const mode = (name) => click(".comment-modes button", name);
  const scope = (id) => `.comment-thread:has(> #comment-${id})`;
  const select = (css) => `document.querySelector(${JSON.stringify(css)})`;
  const tree = (id) => `${scope(id)} .thread-replies > ul`;
  const switchState = (name) => `[...document.querySelectorAll(".comment-modes button")].some(b => b.textContent.includes("${name}") && b.getAttribute("aria-pressed") === "true")`;
  const metrics = (width) => command("Emulation.setDeviceMetricsOverride", {
    width, height: 900, deviceScaleFactor: 1, mobile: width < 500,
  });
  async function screenshot(name) {
    if (!evidence) return;
    await mkdir(evidence, { recursive: true, mode: 0o700 });
    const { data } = await command("Page.captureScreenshot", { format: "png" });
    await writeFile(join(evidence, name), Buffer.from(data, "base64"), { mode: 0o600 });
  }

  await metrics(1920);
  await command("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "light" }] });
  await command("Page.navigate", { url: `${origin}/watch/${video}` });
  await wait(switchState("Обычный"), "default flat mode");
  const demo = (await api(prefix)).body.items.find((item) => item.reply_count >= 8);
  assert.ok(demo, "Expected the seeded deep demo thread");
  await wait(select(`#comment-${demo.id}`) + " !== null", "demo root");
  assert.equal(await run("replyGets.length"), 0);
  assert.equal(await run(select(`${scope(demo.id)} .replies-toggle`) + '.getAttribute("aria-expanded")'), "false");
  assert.match(await run(select(`${scope(demo.id)} .replies-toggle`) + ".textContent"), /\d+ ответ/);
  await click(`${scope(demo.id)} .replies-toggle`, "Показать ответы");
  await wait(select(`${tree(demo.id)} > li[data-depth="5"]`) + " !== null", "deep demo replies");
  const positions = (id) => run(`[...${select(tree(id))}.children].filter(li => !li.hidden).map(li => {
    const row = li.querySelector(".comment-row").getBoundingClientRect();
    return { depth: Number(li.dataset.depth), x: row.left, width: row.width };
  })`);
  const flat = await positions(demo.id);
  assert.equal(new Set(flat.map(({ x }) => x)).size, 1);
  assert.equal(await run("replyGets.length"), 1);
  await run(select("#comments-heading") + ".scrollIntoView()");
  assert.equal(await run("getComputedStyle(document.documentElement).colorScheme"), "light");
  await screenshot("comments-flat-wide.png");

  await mode("Дерево");
  const branching = await positions(demo.id);
  const firstAt = (depth, rows) => rows.find((row) => row.depth === depth);
  assert.ok(firstAt(1, branching).x < firstAt(2, branching).x);
  assert.ok(firstAt(2, branching).x < firstAt(3, branching).x);
  assert.equal(firstAt(3, branching).width, firstAt(5, branching).width);
  const demoReplies = (await api(`${prefix}/${demo.id}/replies`)).body.items;
  const deepReply = demoReplies.find((item) => item.depth === 5 && item.reply_to_author);
  assert.ok(deepReply);
  assert.equal(await run(select(`#comment-${deepReply.id} .comment-addressee`) + ".textContent"), `@${deepReply.reply_to_author}`);
  assert.equal(await run(select(`#comment-${deepReply.id} .comment-parent`) + ".hash"), `#comment-${deepReply.parent_id}`);
  const firstBranch = demoReplies.find((item) => item.reply_count > 0 && demoReplies.some(
    (other) => other.id !== item.id && other.parent_id === item.parent_id && other.reply_count > 0));
  assert.ok(firstBranch, "demo has independent branches");
  const secondBranch = demoReplies.find((item) =>
    item.id !== firstBranch.id && item.parent_id === firstBranch.parent_id && item.reply_count > 0);
  const independentChild = demoReplies.find((item) => item.parent_id === secondBranch.id);
  const branchToggle = `#comment-${firstBranch.id} .branch-toggle`;
  assert.ok(await run(`[...${select(tree(demo.id))}.children].some(
    li => li.dataset.depth > 1 && li.querySelector(".comment-rail-through"))`));
  assert.ok(await run(`[...${select(tree(demo.id))}.querySelectorAll(".comment-rail")].some(
    rail => rail.getBoundingClientRect().height > 70)`), "a rail follows comment height");
  const checkNoOverlap = () => run(`[...${select(tree(demo.id))}.children].filter(li => !li.hidden).every(li => {
    const avatar = li.querySelector(".avatar").getBoundingClientRect();
    return [...li.querySelectorAll(".comment-rail:not(.comment-rail-outgoing)")].every(
      rail => rail.getBoundingClientRect().right <= avatar.left);
  })`);
  assert.equal(await checkNoOverlap(), true);
  await run(select(`#comment-${deepReply.id} .comment-parent`) + ".focus()");
  assert.equal(await run(select(`#comment-${deepReply.parent_id}`) + ".dataset.relationship"), "parent");
  assert.equal(await run(select(`#comment-${deepReply.id}`) + ".dataset.relationship"), "reply");
  await run(select(`#comment-${deepReply.id} .comment-parent`) + ".blur()");
  await run(`${select(`#comment-${deepReply.id}`)}.dispatchEvent(new PointerEvent("pointerover", {bubbles:true,pointerType:"mouse"}))`);
  assert.equal(await run(select(`#comment-${deepReply.parent_id}`) + ".dataset.relationship"), "parent");
  await run(select(`#comment-${demo.id}`) + ".scrollIntoView()");
  await screenshot("tree-desktop-light.png");
  await run(`${select(`#comment-${deepReply.id}`)}.dispatchEvent(new PointerEvent("pointerout", {bubbles:true,pointerType:"mouse"}))`);
  await click(branchToggle, "Свернуть ветку");
  assert.ok((await positions(demo.id)).length < branching.length);
  assert.equal(await run(select(`#comment-${independentChild.id}`) + ".closest('li').hidden"), false);
  await mode("Обычный");
  assert.equal((await positions(demo.id)).length, flat.length);
  await mode("Дерево");
  await click(branchToggle, "Раскрыть ветку");
  assert.equal((await positions(demo.id)).length, branching.length);
  assert.equal(await run("replyGets.length"), 1);

  await command("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }] });
  assert.equal(await run("getComputedStyle(document.documentElement).colorScheme"), "dark");
  assert.equal(await checkNoOverlap(), true);
  await screenshot("tree-desktop-dark.png");
  await metrics(360);
  await run(select("#comments-heading") + ".scrollIntoView()");
  const mobile = await positions(demo.id);
  assert.equal(await checkNoOverlap(), true);
  assert.equal(firstAt(3, mobile).width, firstAt(5, mobile).width);
  assert.ok(await run("document.documentElement.scrollWidth <= innerWidth && getComputedStyle(document.documentElement).colorScheme === 'dark'"));
  assert.ok(await run(`${select(".watch-comments > .sign-in")}.getBoundingClientRect().width > 42`),
    "mobile sign-in keeps its text width");
  assert.ok(await run(`${select(".comments-heading")}.getBoundingClientRect().top + 1 >=
    ${select(".site-header")}.getBoundingClientRect().bottom`), "sticky header leaves the mode switch visible");
  await run(select(`#comment-${deepReply.id} .comment-parent`) + ".click()");
  await wait(`location.hash === "#comment-${deepReply.parent_id}"`, "jump to exact parent");
  assert.ok(await run(`${select(`#comment-${deepReply.parent_id}`)}.getBoundingClientRect().top + 1 >=
    ${select(".site-header")}.getBoundingClientRect().bottom`), "parent remains visible below the mobile header");
  await run(select("#comments-heading") + ".scrollIntoView()");
  await run(select(`#comment-${demo.id}`) + ".scrollIntoView()");
  await screenshot("tree-mobile-dark.png");
  await command("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "light" }] });
  assert.equal(await run("getComputedStyle(document.documentElement).colorScheme"), "light");
  assert.equal(await checkNoOverlap(), true);
  await screenshot("tree-mobile-light.png");
  await command("Page.reload");
  await wait(switchState("Дерево"), "persisted tree mode");
  await wait(`${select(`${scope(demo.id)} .replies-toggle`)}?.getAttribute("aria-expanded") === "false"`,
    "trees collapsed at page load");

  const username = `threads_${randomUUID().replaceAll("-", "").slice(0, 10)}`;
  const password = `Synthetic-${randomUUID()}`;
  assert.equal((await api("/auth/register", "POST", { username, email: `${username}@example.test`, password })).status, 201);
  await delay(150); // The shared auth rate limit spaces consecutive requests.
  assert.equal((await api("/auth/login", "POST", { identifier: username, password })).status, 200);
  await command("Page.reload");
  await wait(select(".comment-compose textarea") + " !== null", "signed-in composer");
  await mode("Обычный");

  const fixture = await api(prefix, "POST", { content: "Страницы ответов №14.3" });
  assert.equal(fixture.status, 201);
  pagingRoot = fixture.body.id;
  const pagingBranch = `${prefix}/${pagingRoot}/replies`;
  const pagedIds = [];
  for (let i = 0; i < 22; i++) {
    const reply = await api(pagingBranch, "POST", { content: `Страница ${i + 1}`, reply_to_id: pagingRoot });
    assert.equal(reply.status, 201);
    pagedIds.push(reply.body.id);
  }
  await command("Page.reload");
  await wait(select(`#comment-${pagingRoot}`) + " !== null", "paginated root");
  await click(`${scope(pagingRoot)} .replies-toggle`, "Показать ответы");
  await wait(select(tree(pagingRoot)) + "?.children.length === 20", "one page only");
  assert.equal(await run("replyGets.length"), 1);
  await mode("Дерево");
  assert.equal(await run("replyGets.length"), 1);
  await click(`${scope(pagingRoot)} .thread-replies button`, "Показать ещё ответы");
  await wait(select(tree(pagingRoot)) + "?.children.length === 22", "second page");
  assert.deepEqual(await run(`[...${select(tree(pagingRoot))}.querySelectorAll(".comment-row")].map(r => r.dataset.commentId)`), pagedIds);
  for (const id of pagedIds) assert.equal((await api(`${prefix}/${id}`, "DELETE")).status, 204);
  assert.equal((await api(`${prefix}/${pagingRoot}`, "DELETE")).status, 204);
  pagingRoot = undefined;
  await command("Page.reload");
  await wait(select(".comment-compose textarea") + " !== null", "composer after pagination");
  await mode("Обычный");
  await fill(".comment-compose textarea", "Проверка UI №14.3 <b>текст</b>");
  await click(".comment-compose button", "Оставить комментарий");
  testRoot = await wait(`[...document.querySelectorAll(".comment-row")].find(r => r.textContent.includes("Проверка UI №14.3"))?.dataset.commentId`, "root created in Edge");
  assert.equal(await run(select(`#comment-${testRoot} .comment-text b`) + " === null"), true);
  async function edit(id, text) {
    await run(select(`#comment-${id} summary`) + ".click()");
    await click(`#comment-${id} .comment-menu button`, "Редактировать");
    await fill(`#comment-${id} textarea`, text);
    await click(`#comment-${id} .form-actions button`, "Сохранить");
    await wait(select(`#comment-${id} .comment-text`) + `?.textContent.endsWith(${JSON.stringify(text)})`, "edited comment");
  }
  await edit(testRoot, "Корень отредактирован из обычного режима");
  await click(`#comment-${testRoot} button`, "Ответить");
  await fill(`${scope(testRoot)} textarea`, "Черновик переживает переключение");
  await mode("Дерево");
  assert.equal(await run(select(`${scope(testRoot)} textarea`) + ".value"), "Черновик переживает переключение");
  await click(`${scope(testRoot)} .reply-form button`, "Отправить ответ");
  testReply = await wait(`[...document.querySelectorAll(".thread-replies .comment-row")].find(r => r.textContent.includes("Черновик переживает"))?.dataset.commentId`, "reply in tree mode");
  await edit(testReply, "Ответ отредактирован из дерева");
  await click(`#comment-${testReply} .comment-reply-action`, "Ответить");
  const nestedInput = `${scope(testRoot)} textarea`;
  await fill(nestedInput, "Вложенный ответ в обычном режиме");
  await mode("Обычный");
  assert.equal(await run(select(nestedInput) + ".value"), "Вложенный ответ в обычном режиме");
  await click(`${scope(testRoot)} .reply-form button`, "Отправить ответ");
  const descendant = await wait(`[...document.querySelectorAll(".thread-replies .comment-row")].find(r => r.textContent.includes("Вложенный ответ"))?.dataset.commentId`, "nested reply in flat mode");
  assert.equal(await run(select(`#comment-${descendant} .comment-addressee`) + ".textContent"), `@${username}`);

  async function remove(id) {
    await run(select(`#comment-${id} summary`) + ".click()");
    await click(`#comment-${id} .comment-menu button`, "Удалить");
  }
  await remove(testRoot);
  await wait(select(`#comment-${testRoot}`) + '?.textContent.includes("Комментарий удалён")', "root tombstone in flat mode");
  assert.equal(await run(select(`#comment-${descendant}`) + " !== null"), true);
  await mode("Дерево");
  assert.equal(await run(select(`#comment-${descendant}`) + ".closest('li').hidden"), false);
  assert.equal(await run(select(`#comment-${descendant}`) + ".closest('li').dataset.parentId"), testReply);
  await remove(descendant);
  await wait(select(`#comment-${descendant}`) + " === null", "removed leaf in tree mode");
  await remove(testReply);
  await wait(select(`#comment-${testRoot}`) + " === null", "pruned empty branch");
  testRoot = undefined;
  if (qaLink) {
    const target = new URL(qaLink);
    assert.equal(target.origin, origin);
    assert.match(target.hash, /^#comment-[\da-f-]{36}$/);
    const id = target.hash.slice("#comment-".length);
    await metrics(1440);
    await command("Page.navigate", { url: target.href });
    await wait(select(target.hash) + '?.textContent.includes("QA-02")', "QA-02 direct link");
    await wait(`${select(target.hash)}.getBoundingClientRect().top + 1 >=
      ${select(".site-header")}.getBoundingClientRect().bottom &&
      ${select(target.hash)}.getBoundingClientRect().bottom <= innerHeight`, "linked QA-02 root in viewport");
    const toggle = `${scope(id)} .replies-toggle`;
    assert.equal(await run(select(toggle) + '.getAttribute("aria-expanded")'), "false");
    assert.match(await run(select(toggle) + ".textContent"), /7 ответов/);
    await click(toggle, "Показать ответы");
    await wait(select(tree(id)) + "?.children.length === 7", "QA-02 replies");
    assert.equal(await run(select(`${tree(id)} > li[data-depth="4"]`) + " !== null"), true);
    await screenshot("qa-02-tree.png");
  }
  console.log(`${version.Browser}: flat/tree, lazy pagination, branch state, draft, reload, light/dark, mobile, creation, edits and deletion passed`);
} finally {
  for (const root of [testRoot, pagingRoot].filter(Boolean)) {
    const branch = await api(`${prefix}/${root}/replies?limit=100`).catch(() => null);
    for (const item of (branch?.body?.items ?? []).reverse()) {
      if (!item.deleted) await api(`${prefix}/${item.id}`, "DELETE").catch(() => null);
    }
    await api(`${prefix}/${root}`, "DELETE").catch(() => null);
  }
  await send("Target.disposeBrowserContext", { browserContextId });
  socket.close();
}
