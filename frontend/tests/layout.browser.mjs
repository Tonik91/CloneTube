// Isolated frontend regression for navigation and layout. The integration suite uses the real API.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";

const { chromium } = await import(process.env.CLONETUBE_PLAYWRIGHT_MODULE ?? "playwright");
const browser = await chromium.launch({ executablePath: process.env.CLONETUBE_CHROMIUM, channel: process.env.CLONETUBE_CHROMIUM_CHANNEL });
const page = await browser.newPage({ colorScheme: "dark", viewport: { width: 1440, height: 900 } });
const origin = "http://layout.clonetube.test";
const videos = Array.from({ length: 12 }, (_, index) => {
  const id = `3ea24d88-cd1b-4929-8cdf-${String(index).padStart(12, "0")}`;
  return {
    id,
    title: index % 2 ? "Длинное название с несколькими словами. ".repeat(3) : "Короткое",
    channel_username: "synthetic_fixture",
    channel_name: "Тестовый канал",
    thumbnail_url: `/api/v1/videos/${id}/thumbnail.jpg`,
    created_at: "2026-11-29T10:15:00Z",
    duration_ms: 61_000, views_count: "0",
    visibility: "PUBLIC",
  };
});
const jpeg = Buffer.from(await page.evaluate(() => {
  const canvas = document.createElement("canvas");
  canvas.width = 160;
  canvas.height = 90;
  const context = canvas.getContext("2d");
  context.fillStyle = "#426459";
  context.fillRect(0, 0, 160, 90);
  return canvas.toDataURL("image/jpeg").split(",")[1];
}), "base64");

await page.route(`${origin}/**`, async (route) => {
  const { pathname, searchParams } = new URL(route.request().url());
  if (pathname === "/api/v1/me") return route.fulfill({ status: 401 });
  if (pathname === "/api/v1/videos") {
    const query = searchParams.get("q");
    const cursor = searchParams.get("cursor");
    const start = cursor ? 2 : 0;
    const items = query ? videos.filter((video) => video.title.includes(query)).slice(start, start + 2) : videos;
    return route.fulfill({ json: { items, next_cursor: query && !cursor && items.length ? "next" : null } });
  }
  if (pathname.endsWith("/thumbnail.jpg")) return route.fulfill({ contentType: "image/jpeg", body: jpeg });
  if (pathname.startsWith("/api/v1/videos/")) return route.fulfill({ status: 404 });
  if (pathname.startsWith("/api/")) return route.fulfill({ status: 404 });
  const asset = pathname.startsWith("/assets/") || pathname === "/theme.js" ? pathname.slice(1) : "index.html";
  return route.fulfill({ path: fileURLToPath(new URL(`../dist/${asset}`, import.meta.url)) });
});

try {
  await page.goto(origin);
  const cards = page.locator(".catalog-grid .catalog-item");
  await cards.first().waitFor();
  assert.equal(await cards.count(), 12);
  const color = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  assert.equal(await color(), "rgb(15, 15, 15)", "initial theme follows system");
  async function chooseTheme(name) {
    await page.getByRole("link", { name: "Настройки", exact: true }).click();
    const radio = page.getByRole("radio", { name, exact: true });
    await page.locator(".settings-choice").filter({ has: radio }).click();
    await page.locator(".brand").click();
    await cards.first().waitFor();
  }
  await chooseTheme("Светлая");
  assert.equal(await color(), "rgb(255, 255, 255)");

  const widths = [360, 390, 768, 1024, 1440, 1920, 2560, 3440];
  const columns = [1, 1, 3, 3, 4, 5, 6, 6];
  for (const theme of ["light", "dark"]) {
    if (theme === "dark") await chooseTheme("Тёмная");

    for (const [index, width] of widths.entries()) {
      await page.setViewportSize({ width, height: 900 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `${theme} ${width}`);
      assert.equal(await page.locator(".catalog-grid").evaluate((grid) => (
        getComputedStyle(grid).gridTemplateColumns.split(" ").length
      )), columns[index], `${theme} ${width} column count`);
      const boxes = await page.locator(".catalog-item h2").evaluateAll((titles) => titles.slice(0, 2).map(
        (title) => title.getBoundingClientRect().height,
      ));
      assert.ok(Math.abs(boxes[0] - boxes[1]) < 0.5, "mixed card titles reserve equal height");
    }
  }
  assert.equal(await color(), "rgb(15, 15, 15)");

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole("button", { name: "Навигация" }).press("Enter");
  assert.equal(Math.round((await page.locator(".sidebar").boundingBox()).width), 68);
  assert.equal(await page.getByRole("link", { name: "Swagger" }).count(), 0);

  const search = page.getByRole("searchbox", { name: "Поиск видео" });
  await search.fill("Короткое");
  await search.press("Enter");
  await page.waitForURL((url) => url.pathname === "/search" && url.searchParams.get("q") === "Короткое");
  assert.equal(await page.evaluate(() => document.activeElement.id), "content");
  await page.getByRole("heading", { name: "Результаты поиска" }).waitFor();
  await page.locator(".search-results .catalog-item").first().waitFor();
  await page.getByRole("button", { name: "Показать ещё" }).click();
  await page.waitForFunction(() => document.querySelectorAll(".search-results .catalog-item").length === 4);
  await page.reload();
  await page.getByRole("heading", { name: "Результаты поиска" }).waitFor();
  assert.equal(await search.inputValue(), "Короткое");
  assert.equal(await color(), "rgb(15, 15, 15)");
  await page.goBack();
  await page.getByRole("heading", { name: "Главная" }).waitFor();
  await page.goForward();
  await page.getByRole("heading", { name: "Результаты поиска" }).waitFor();

  await page.goto(`${origin}/register`);
  const username = page.getByRole("textbox", { name: "Имя пользователя" });
  await username.waitFor();
  assert.equal(await username.evaluate((field) => field === document.activeElement), true);
  await username.fill("x");
  assert.equal(await username.getAttribute("aria-invalid"), "true");
  await username.fill("test_viewer");
  assert.equal(await username.getAttribute("aria-invalid"), null);
  const email = page.getByRole("textbox", { name: "Email" });
  await email.fill("user@invalid..host");
  assert.equal(await email.getAttribute("aria-invalid"), "true");
  await email.fill("user@example.test");
  assert.equal(await email.getAttribute("aria-invalid"), null);
  const password = page.getByLabel("Пароль");
  await password.fill("too-short");
  assert.equal(await password.getAttribute("aria-invalid"), "true");
  await password.fill("long synthetic password");
  assert.equal(await password.getAttribute("aria-invalid"), null);
  console.log("Layout, keyboard navigation, URL history, guest theme persistence, and live registration checks passed.");
} finally {
  await browser.close();
}
