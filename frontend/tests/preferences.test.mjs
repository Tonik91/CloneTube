import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createServer } from "vite";

const vite = await createServer({ server: { middlewareMode: true, ws: false } });
after(() => vite.close());

const { createPreferenceStore } = await vite.ssrLoadModule("/src/preferenceStore.ts");
const { accountPreferences, DEFAULT_PREFERENCES, preferenceKey } = await vite.ssrLoadModule("/src/preferenceModel.ts");
const defaults = accountPreferences(DEFAULT_PREFERENCES);
const saved = { ...defaults, theme: "dark", comment_mode: "tree", autoplay: false, autoplay_next: false, playback_rate: 1.75 };
const shouldNotLoad = () => assert.fail("This preference scope should not make a server request");

function storageFixture(entries = []) {
  const values = new Map(entries);
  const storage = {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  };
  return { values, storage };
}

function snapshot(store) {
  return store.getSnapshot().preferences;
}

test("fresh and corrupt guest storage are safe, and legacy theme, comments and audio migrate once", () => {
  const { storage, values } = storageFixture();
  const open = () => createPreferenceStore(() => storage, shouldNotLoad);
  assert.deepEqual(snapshot(open()), DEFAULT_PREFERENCES);

  const key = preferenceKey(null);
  for (const raw of ["{", "null", '{"version":42,"preferences":{"theme":"dark"}}']) {
    values.set(key, raw);
    assert.deepEqual(snapshot(open()), DEFAULT_PREFERENCES);
  }
  values.set(key, '{"version":1,"preferences":{"theme":"light","last_volume":"0","density":"compact","playback_rate":1.33}}');
  assert.deepEqual(snapshot(open()), { ...DEFAULT_PREFERENCES, theme: "light", density: "compact" });

  values.delete(key);
  values.set("clonetube-theme", "dark");
  values.set("clonetube:comment-mode", "tree");
  values.set("clonetube:player-audio", '{"volume":0,"muted":true}');
  const migrated = open();
  assert.deepEqual(snapshot(migrated), {
    ...DEFAULT_PREFERENCES, theme: "dark", comment_mode: "tree", last_volume: 0, last_muted: true,
  });
  assert.equal(JSON.parse(values.get(key)).version, 1);
  migrated.reset(migrated.getSnapshot().generation);
  assert.deepEqual(snapshot(open()), DEFAULT_PREFERENCES);
});

test("autoplay next defaults to on while earlier local and account choices of off survive", async () => {
  const guestKey = preferenceKey(null);
  const oldSnapshot = JSON.stringify({ version: 1, preferences: { autoplay_next: false } });
  assert.equal(snapshot(createPreferenceStore(() => storageFixture().storage, shouldNotLoad)).autoplay_next, true);

  const local = storageFixture([[guestKey, oldSnapshot], [preferenceKey("local"), oldSnapshot]]);
  const store = createPreferenceStore(() => local.storage, shouldNotLoad);
  assert.equal(snapshot(store).autoplay_next, false);
  await store.setAccount("local");
  assert.equal(snapshot(store).autoplay_next, false);
  assert.equal(local.values.get(guestKey), oldSnapshot);
  assert.equal(local.values.get(preferenceKey("local")), oldSnapshot);

  const fresh = storageFixture();
  const imported = createPreferenceStore(() => fresh.storage, async () => saved);
  await imported.setAccount("remote");
  assert.equal(snapshot(imported).autoplay_next, false);
  imported.reset(imported.getSnapshot().generation);
  assert.equal(snapshot(imported).autoplay_next, true);
});

test("storage failure preserves changes within the tab and isolates accounts from guest data", async () => {
  const blocked = () => { throw new Error("storage disabled"); };
  const store = createPreferenceStore(blocked, async () => null);
  const update = (patch) => store.update(store.getSnapshot().generation, patch);
  assert.equal(store.getSnapshot().storageAvailable, false);
  update({ theme: "light", volume: 0.13 });
  await store.setAccount("a");
  assert.deepEqual(snapshot(store), DEFAULT_PREFERENCES);
  update({ theme: "dark", volume: 0.91 });
  await store.setAccount(null);
  assert.equal(snapshot(store).volume, 0.13);
  assert.equal(snapshot(store).theme, "light");
  await store.setAccount("a");
  assert.equal(snapshot(store).volume, 0.91);
  assert.equal(snapshot(store).theme, "dark");
});

test("registration seeds only the new account, and a new browser uses saved values plus device defaults", async () => {
  const { storage, values } = storageFixture();
  const store = createPreferenceStore(() => storage, shouldNotLoad);
  store.update(0, { theme: "light", comment_mode: "tree", volume: 0.19, density: "compact" });
  store.seedNewAccount("new", snapshot(store));
  await store.setAccount("new");
  assert.equal(snapshot(store).density, "compact");
  assert.equal(snapshot(store).theme, "light");
  store.update(store.getSnapshot().generation, { theme: "dark" });
  await store.setAccount(null);
  assert.equal(snapshot(store).theme, "light");
  assert.deepEqual([...values.keys()], [preferenceKey(null), preferenceKey("new")]);

  const other = storageFixture().storage;
  const newBrowser = createPreferenceStore(() => other, async () => saved);
  await newBrowser.setAccount("new");
  assert.deepEqual(snapshot(newBrowser), { ...DEFAULT_PREFERENCES, ...saved });
  const reopened = createPreferenceStore(() => other, shouldNotLoad);
  await reopened.setAccount("new");
  assert.deepEqual(snapshot(reopened), snapshot(newBrowser));
});

test("a fast local gesture during first account load cannot overwrite saved defaults", async () => {
  const { storage, values } = storageFixture();
  let resolveAccount;
  const store = createPreferenceStore(() => storage,
    () => new Promise((resolve) => { resolveAccount = resolve; }));
  const pending = store.setAccount("a");
  const { generation } = store.getSnapshot();
  assert.equal(store.getSnapshot().ready, false);
  store.update(generation, { theme: "light" });
  assert.equal(values.has(preferenceKey("a")), false);
  resolveAccount(saved);
  await pending;
  store.update(generation, { theme: "light" });
  assert.deepEqual(snapshot(store), { ...DEFAULT_PREFERENCES, ...saved, theme: "light" });
});

test("a late account response and a captured component update cannot change another scope", async () => {
  const { storage, values } = storageFixture();
  let resolveFirst;
  let previousSignal;
  const store = createPreferenceStore(() => storage, (id, signal) => {
    if (id === "a") {
      previousSignal = signal;
      return new Promise((resolve) => { resolveFirst = resolve; });
    }
    return Promise.resolve(null);
  });

  const previous = store.setAccount("a");
  const aGeneration = store.getSnapshot().generation;
  assert.equal(store.getSnapshot().ready, false);
  await store.setAccount("b");
  assert.equal(previousSignal.aborted, true);
  resolveFirst(saved);
  await previous;
  store.update(aGeneration, { theme: "dark" });
  assert.deepEqual(snapshot(store), DEFAULT_PREFERENCES);
  assert.equal(values.has(preferenceKey("a")), false);
});

test("restore preserves device values, rejects stale intent, and a reset leaves saved values alone", async () => {
  const { storage } = storageFixture();
  const store = createPreferenceStore(() => storage, async () => { throw new Error("service unavailable"); });
  await store.setAccount("existing");
  assert.equal(store.getSnapshot().initializationFailed, true);
  const { generation } = store.getSnapshot();
  store.update(generation, { volume: 0.42, last_volume: 0.77, density: "compact", quality: "best" });
  assert.equal(store.restore(generation, defaults, saved), true);
  assert.deepEqual(snapshot(store), {
    ...DEFAULT_PREFERENCES, ...saved, volume: 0.42, last_volume: 0.77, density: "compact", quality: "best",
  });
  store.update(generation, { theme: "light" });
  assert.equal(store.restore(generation, saved, saved), false);
  assert.equal(snapshot(store).theme, "light");
  store.reset(generation);
  assert.deepEqual(snapshot(store), DEFAULT_PREFERENCES);
  assert.equal(store.restore(generation, defaults, saved), true);
  assert.deepEqual(snapshot(store), { ...DEFAULT_PREFERENCES, ...saved });
});

test("the preferences transport sends the allowlisted snapshot, a session guard and fresh CSRF", async (t) => {
  const api = await vite.ssrLoadModule("/src/api.ts");
  const { signal } = new AbortController();
  const accountId = "6a0adfff-5dc8-43dc-b57d-c4578a20d8d1";
  const requests = [];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(options.signal, signal);
    assert.equal(options.credentials, "same-origin");
    requests.push(path);
    if (path === "/api/v1/auth/csrf") return Response.json({ csrf_token: "fixture-csrf" });
    assert.equal(path, "/api/v1/me/preferences");
    const headers = new Headers(options.headers);
    assert.equal(headers.get("X-Preferences-Account"), accountId);
    if (options.method === "PUT") {
      assert.equal(headers.get("X-CSRF-Token"), "fixture-csrf");
      assert.deepEqual(JSON.parse(options.body), saved);
    }
    return Response.json(saved);
  });

  assert.deepEqual(await api.getAccountPreferences(accountId, signal), saved);
  await api.saveAccountPreferences(accountId, accountPreferences({ ...DEFAULT_PREFERENCES, ...saved, quality: "best" }), signal);
  assert.deepEqual(requests, ["/api/v1/me/preferences", "/api/v1/auth/csrf", "/api/v1/me/preferences"]);
});
