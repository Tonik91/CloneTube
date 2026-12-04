import assert from "node:assert/strict";
import { test } from "node:test";
import { createServer } from "vite";

const videoId = "3ea24d88-cd1b-4929-8cdf-b54863cea1a3";
const reportId = "2e56bdf4-55b4-40d2-8a0d-e36e00b44a5a";
const report = {
  id: reportId, video_id: videoId, reason: "SPAM", description: null, status: "OPEN",
  created_at: "2026-12-01T10:00:00Z",
};

test("the moderation client uses the approved request bodies, filters, CSRF, and empty responses", async (t) => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const api = await vite.ssrLoadModule("/src/api.ts");
    const signal = new AbortController().signal;
    const calls = [];
    t.mock.method(globalThis, "fetch", async (url, options) => {
      assert.equal(options.credentials, "same-origin");
      assert.equal(options.signal, signal);
      const { method = "GET", headers = {}, body } = options;
      if (method !== "GET") {
        assert.equal(headers["X-CSRF-Token"], "fixture-token");
        assert.equal(headers["Content-Type"], "application/json");
      }
      calls.push([method, url, body === undefined ? undefined : JSON.parse(body)]);
      if (url === "/api/v1/auth/csrf") return Response.json({ csrf_token: "fixture-token" });
      if (url === `/api/v1/videos/${videoId}/reports`) {
        return calls.filter(([, path]) => path === url).length === 1
          ? Response.json(report, { status: 201 })
          : Response.json({ code: "CONFLICT" }, { status: 409 });
      }
      if (url === `/api/v1/videos/${videoId}`) return Response.json({ my_open_report: true });
      if (url === "/api/v1/admin/users/test_viewer/role" && method === "GET") {
        return Response.json({ role: "MODERATOR" });
      }
      if (method === "GET") return Response.json({ items: [report], next_cursor: null });
      if (method === "PATCH") return Response.json({ ...report, status: "RESOLVED" });
      return new Response(null, { status: 204 });
    });

    assert.deepEqual(await api.createReport(videoId, "SPAM", "   ", signal), report);
    await assert.rejects(api.createReport(videoId, "OTHER", "Второй текст", signal), { status: 409 });
    assert.equal((await api.getWatch(videoId, signal)).my_open_report, true);
    assert.deepEqual(await api.listReports("DISMISSED", "cursor+text", signal), { items: [report], next_cursor: null });
    assert.equal((await api.reviewReport(reportId, "HIDE", signal)).status, "RESOLVED");
    await api.moderateVideo(report, "VISIBLE", signal);
    assert.deepEqual(await api.getUserRole("test_viewer", signal), { role: "MODERATOR" });
    await api.assignRole("test_viewer", "MODERATOR", signal);

    const csrf = ["GET", "/api/v1/auth/csrf", undefined];
    assert.deepEqual(calls, [
      csrf, ["POST", `/api/v1/videos/${videoId}/reports`, { reason: "SPAM", description: null }],
      csrf, ["POST", `/api/v1/videos/${videoId}/reports`, { reason: "OTHER", description: "Второй текст" }],
      ["GET", `/api/v1/videos/${videoId}`, undefined],
      ["GET", "/api/v1/moderation/reports?limit=20&cursor=cursor%2Btext&status=DISMISSED", undefined],
      csrf, ["PATCH", `/api/v1/moderation/reports/${reportId}`, { decision: "HIDE" }],
      csrf, ["PUT", `/api/v1/moderation/videos/${videoId}`, { moderation: "VISIBLE", report_id: reportId }],
      ["GET", "/api/v1/admin/users/test_viewer/role", undefined],
      csrf, ["PUT", "/api/v1/admin/users/test_viewer/role", { role: "MODERATOR" }],
    ]);
  } finally {
    await vite.close();
  }
});

test("the service routes preserve allowed return paths and moderate only supported statuses", async () => {
  const vite = await createServer({ server: { middlewareMode: true, ws: false } });
  try {
    const { safeReturnPath } = await vite.ssrLoadModule("/src/navigation.tsx");
    const { reportStatus } = await vite.ssrLoadModule("/src/Moderation.tsx");
    assert.equal(safeReturnPath("/admin/roles?redirect=https://example.invalid"), "/admin/roles");
    assert.equal(safeReturnPath("/admin/users"), "/");
    assert.equal(safeReturnPath("/moderation?status=RESOLVED&other=1"), "/moderation?status=RESOLVED");
    assert.equal(safeReturnPath("/moderation?status=PRIVATE"), "/moderation");
    assert.equal(reportStatus(null), "OPEN");
    assert.equal(reportStatus("bad"), "OPEN");
    assert.equal(reportStatus("DISMISSED"), "DISMISSED");
  } finally {
    await vite.close();
  }
});
