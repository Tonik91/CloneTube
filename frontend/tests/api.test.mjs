import assert from "node:assert/strict";
import { test } from "node:test";
import { createServer } from "vite";

const user = {
  id: "cee9fad7-ab8a-4b64-bbae-789e39d06101",
  username: "channel_name",
  role: "USER",
  channel_id: "c657bc22-30ab-457c-9271-5c3d92ddb102",
};

const video = {
  id: "3ea24d88-cd1b-4929-8cdf-b54863cea1a3",
  channel_id: user.channel_id,
  title: "Видео",
  description: "",
  visibility: "PRIVATE",
  moderation: "VISIBLE",
  status: "UPLOADING",
  failure_code: null,
  created_at: "2026-11-29T10:15:00Z",
  likes_count: 0,
  dislikes_count: 0,
};

test("subscription pages and comment edits use the contract paths and credentials", async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const api = await vite.ssrLoadModule("/src/api.ts");
    const { signal } = new AbortController();
    const comment = {
      id: "094349ad-f44f-4bb1-80b9-d67fa1acb024", video_id: video.id, parent_id: null, reply_to_id: null,
      author: user.username, content: "Исправлено", created_at: video.created_at,
      updated_at: "2026-11-29T10:15:00.001Z", deleted: false, reply_count: 1,
    };
    const channel = {
      id: user.channel_id, username: user.username, display_name: "Тестовый канал", description: "",
      avatar_url: null, banner_url: null, subscriber_count: 1, subscribed: true,
    };
    const channelPage = { items: [{ channel, videos: { items: [], next_cursor: null } }], next_cursor: "channels+/=" };
    const feedPage = { items: [], next_cursor: "videos+/=" };
    t.mock.method(globalThis, "fetch", async (url, options) => {
      assert.equal(options.credentials, "same-origin");
      assert.equal(options.signal, signal);
      switch (url) {
        case "/api/v1/me/subscriptions?limit=10":
        case "/api/v1/me/subscriptions?limit=10&cursor=channels%2B%2F%3D":
          assert.equal(options.method, undefined);
          return Response.json(channelPage);
        case "/api/v1/me/subscriptions/videos?limit=20&cursor=videos%2B%2F%3D":
          assert.equal(options.method, undefined);
          return Response.json(feedPage);
        case "/api/v1/auth/csrf":
          return Response.json({ csrf_token: "fixture-csrf" });
        case `/api/v1/videos/${video.id}/comments/${comment.id}`:
          assert.equal(options.method, "PATCH");
          assert.deepEqual(options.headers, { "Content-Type": "application/json", "X-CSRF-Token": "fixture-csrf" });
          assert.deepEqual(JSON.parse(options.body), { content: comment.content });
          return Response.json(comment);
        default:
          assert.fail(`Unexpected request ${url}`);
      }
    });

    assert.deepEqual(await api.listSubscriptions(null, signal), channelPage);
    assert.deepEqual(await api.listSubscriptions(channelPage.next_cursor, signal), channelPage);
    assert.deepEqual(await api.listSubscriptionVideos(feedPage.next_cursor, signal), feedPage);
    assert.deepEqual(await api.updateComment(video.id, comment.id, comment.content, signal), comment);
  } finally {
    await vite.close();
  }
});

test("browser client sends the contract's auth and upload requests", async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const api = await vite.ssrLoadModule("/src/api.ts");
    const requests = [];
    let tokensIssued = 0;
    t.mock.method(globalThis, "fetch", async (url, options) => {
      assert.equal(options.credentials, "same-origin");
      requests.push([url, options]);
      switch (url) {
        case "/api/v1/auth/csrf":
          tokensIssued += 1;
          return Response.json({ csrf_token: `test-csrf-${tokensIssued}` });
        case "/api/v1/auth/register":
          return Response.json(user, { status: 201 });
        case "/api/v1/auth/login":
        case "/api/v1/me":
          return Response.json(user);
        case "/api/v1/me/videos":
          return Response.json(video, { status: 201 });
        case `/api/v1/me/videos/${video.id}`:
          return Response.json({ ...video, status: "QUEUED" });
        case "/api/v1/me/videos?limit=20&cursor=next%2B%2F%3D":
          return Response.json({ items: [video], next_cursor: null });
        case "/api/v1/auth/logout":
          return new Response(null, { status: 204 });
        default:
          assert.fail(`Unexpected request ${url}`);
      }
    });

    const file = new File([new Uint8Array(8)], "video.mp4", { type: "video/mp4" });
    const bytes = [];
    const uploadRequests = [];
    class StubXHR {
      method;
      url;
      headers = {};
      upload = {};
      response = { ...video, status: "QUEUED" };
      status = 202;
      open(method, url) {
        this.method = method;
        this.url = url;
      }
      setRequestHeader(key, value) {
        this.headers[key] = value;
      }
      send(body) {
        uploadRequests.push([this.method, this.url, this.headers, body]);
        this.upload.onprogress({ loaded: 4 });
        assert.deepEqual(bytes, [4]);
        this.upload.onprogress({ loaded: 8 });
        this.onload();
      }
    }
    Object.defineProperty(globalThis, "XMLHttpRequest", { configurable: true, value: StubXHR });
    t.after(() => Reflect.deleteProperty(globalThis, "XMLHttpRequest"));

    const password = "demo-password-only";
    const signup = { username: user.username, email: "case@example.test", password };
    assert.deepEqual(await api.register(signup), user);
    assert.deepEqual(await api.login({ identifier: signup.email, password }), user);
    assert.deepEqual(await api.getMe(), user);
    assert.equal((await api.listStudio("next+/=")).items.length, 1);

    const metadata = { title: video.title, description: video.description, visibility: video.visibility };
    const cards = [];
    const result = await api.uploadVideo(metadata, file, (card) => cards.push(card), (sent) => bytes.push(sent));
    assert.deepEqual(cards, [video]);
    assert.equal(result.status, "QUEUED");
    assert.equal((await api.getStudio(video.id)).status, "QUEUED");
    assert.deepEqual(bytes, [4, 8]);
    assert.deepEqual(uploadRequests, [[
      "PUT", `/api/v1/me/videos/${video.id}/source`,
      { "Content-Type": "application/octet-stream", "X-CSRF-Token": "test-csrf-3" }, file,
    ]]);

    await api.logout();
    const mutations = requests.filter(([, options]) => options.method === "POST");
    assert.deepEqual(mutations.map(([url, options]) => [
      url, options.headers["X-CSRF-Token"], options.body ? JSON.parse(options.body) : null,
    ]), [
      ["/api/v1/auth/register", "test-csrf-1", signup],
      ["/api/v1/auth/login", "test-csrf-2", { identifier: signup.email, password }],
      ["/api/v1/me/videos", "test-csrf-3", metadata],
      ["/api/v1/auth/logout", "test-csrf-4", null],
    ]);
  } finally {
    await vite.close();
  }
});

test("an uncertain source upload rejects once, even after sending every byte", async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const api = await vite.ssrLoadModule("/src/api.ts");
    const file = new File(["input"], "video.mp4");
    const progress = [];
    let attempts = 0;
    class BrokenXHR {
      upload = {};
      open() {}
      setRequestHeader() {}
      send() {
        attempts += 1;
        this.upload.onprogress({ loaded: file.size });
        this.onerror();
      }
    }
    Object.defineProperty(globalThis, "XMLHttpRequest", { configurable: true, value: BrokenXHR });
    t.after(() => Reflect.deleteProperty(globalThis, "XMLHttpRequest"));

    await assert.rejects(
      api.sendSource(video.id, file, "test-csrf", (bytes) => progress.push(bytes)),
      (error) => api.hasStatus(error, 0),
    );
    assert.deepEqual(progress, [file.size]);
    assert.equal(attempts, 1);
  } finally {
    await vite.close();
  }
});

test("studio management uses the approved endpoints and CSRF for every mutation", async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const api = await vite.ssrLoadModule("/src/api.ts");
    const { signal } = new AbortController();
    const requests = [];
    const studio = `/api/v1/me/videos/${video.id}`;
    const patch = { title: "Новое название", visibility: "PUBLIC" };
    const updated = { ...video, ...patch, status: "READY", likes_count: 3, dislikes_count: 1 };
    const grant = { username: "viewer_name", created_at: video.created_at };
    let issuance = 0;
    t.mock.method(globalThis, "fetch", async (url, options) => {
      assert.equal(options.signal, signal);
      assert.equal(options.credentials, "same-origin");
      if (url === "/api/v1/auth/csrf") {
        assert.equal(options.method, undefined);
        return Response.json({ csrf_token: `csrf-${++issuance}` });
      }
      requests.push({ url, method: options.method ?? "GET", headers: options.headers, body: options.body });
      if (options.method === "PATCH") return Response.json(updated);
      if (options.method) return new Response(null, { status: 204 });
      return Response.json({ items: url.startsWith(`${studio}/grants`) ? [grant] : [], next_cursor: null });
    });

    assert.deepEqual(await api.patchStudioVideo(video.id, patch, signal), updated);
    assert.deepEqual((await api.listGrants(video.id, "grants+/=", signal)).items, [grant]);
    await api.setGrant(video.id, grant.username, true, signal);
    await api.setGrant(video.id, grant.username, false, signal);
    assert.deepEqual((await api.listShared("videos+/", signal)).items, []);
    await api.deleteStudioVideo(video.id, signal);
    assert.deepEqual(requests, [
      { url: studio, method: "PATCH", headers: { "Content-Type": "application/json", "X-CSRF-Token": "csrf-1" },
        body: JSON.stringify(patch) },
      { url: `${studio}/grants?limit=20&cursor=grants%2B%2F%3D`, method: "GET", headers: undefined, body: undefined },
      { url: `${studio}/grants/viewer_name`, method: "PUT", headers: { "X-CSRF-Token": "csrf-2" }, body: undefined },
      { url: `${studio}/grants/viewer_name`, method: "DELETE", headers: { "X-CSRF-Token": "csrf-3" }, body: undefined },
      { url: "/api/v1/me/shared-videos?limit=20&cursor=videos%2B%2F", method: "GET", headers: undefined, body: undefined },
      { url: studio, method: "DELETE", headers: { "X-CSRF-Token": "csrf-4" }, body: undefined },
    ]);
  } finally {
    await vite.close();
  }
});

test("grant form normalizes usernames while leaving additional @ signs for validation", async () => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const { normalizeGrantUsername } = await vite.ssrLoadModule("/src/StudioDialogs.tsx");
    for (const input of ["sonik", "Sonik", "@sonik", "  sonik  ", "  @Sonik  "]) {
      assert.equal(normalizeGrantUsername(input), "sonik");
    }
    assert.equal(normalizeGrantUsername("@@Sonik"), "@sonik");
    assert.equal(normalizeGrantUsername("Sonik Channel"), "sonik channel");
  } finally {
    await vite.close();
  }
});
