// Isolated regression for persistent rate limiting with the production signup form.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { performance } from "node:perf_hooks";

const { chromium } = await import(process.env.CLONETUBE_PLAYWRIGHT_MODULE ?? "playwright");
const browser = await chromium.launch({
  executablePath: process.env.CLONETUBE_CHROMIUM,
  channel: process.env.CLONETUBE_CHROMIUM_CHANNEL,
});
const origin = "http://auth-retry.clonetube.test";
const user = { id: "fixture-user", username: "test_retry", role: "USER", channel_id: "fixture-channel" };

async function checkPersistentLimit(limited) {
  const page = await browser.newPage();
  let registrations = 0;
  let csrfRequests = 0;
  let loginRequests = 0;
  const rejectedAt = [];
  function reject(route) {
    rejectedAt.push(performance.now());
    return route.fulfill({ status: 429, headers: { "Retry-After": "1" } });
  }

  await page.route(`${origin}/**`, (route) => {
    const { pathname } = new URL(route.request().url());
    switch (pathname) {
      case "/api/v1/me": return route.fulfill({ status: 401 });
      case "/api/v1/auth/csrf":
        csrfRequests++;
        if (limited === "csrf" && registrations > 0) return reject(route);
        return route.fulfill({ json: { csrf_token: "fixture-csrf" } });
      case "/api/v1/auth/register":
        registrations++;
        return route.fulfill({ status: 201, json: user });
      case "/api/v1/auth/login":
        loginRequests++;
        assert.equal(route.request().headers()["x-csrf-token"], "fixture-csrf");
        return reject(route);
      default: {
        const asset = pathname.startsWith("/assets/") || pathname === "/theme.js" ? pathname.slice(1) : "index.html";
        return route.fulfill({ path: fileURLToPath(new URL(`../dist/${asset}`, import.meta.url)) });
      }
    }
  });

  try {
    await page.goto(origin + "/register?next=%2Fstudio");
    await page.getByLabel("Имя пользователя").fill(user.username);
    await page.getByLabel("Email").fill("fixture@example.test");
    await page.getByLabel("Пароль").fill("synthetic-password");
    await page.getByRole("button", { name: "Создать аккаунт", exact: true }).click();
    await page.getByText("Аккаунт создан. Повторим вход через 1 с.").waitFor();
    await page.waitForURL(origin + "/login?next=%2Fstudio");
    await page.getByText("Аккаунт создан. Войдите, чтобы продолжить.").waitFor();
    await page.getByRole("alert").filter({ hasText: "Повторите через 1 с." }).waitFor();
    assert.equal(await page.getByLabel("Имя пользователя или email").inputValue(), user.username);
    assert.equal(await page.getByLabel("Пароль").inputValue(), "");
    assert.deepEqual(await page.evaluate(() => [localStorage.length, sessionStorage.length]), [0, 0]);

    // Give an erroneous extra retry time to issue another request.
    await page.waitForTimeout(1200);
    assert.deepEqual([registrations, csrfRequests, loginRequests], [1, 3, limited === "login" ? 2 : 0]);
    assert.equal(rejectedAt.length, 2);
    assert.ok(rejectedAt[1] - rejectedAt[0] >= 1000, "Retry-After must elapse before the second attempt");
    console.log(`Rate limited at ${limited}: one delayed retry, then manual login; no third attempt.`);
  } finally {
    await page.close();
  }
}

try {
  await checkPersistentLimit("login");
  await checkPersistentLimit("csrf");
} finally {
  await browser.close();
}
