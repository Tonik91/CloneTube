import assert from "node:assert/strict";
import { after, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const vite = await createServer({ server: { middlewareMode: true, ws: false } });
after(() => vite.close());

const { AppearanceChoices, DiscussionPreview } = await vite.ssrLoadModule("/src/SettingsPreviews.tsx");
const render = (component, props) => renderToStaticMarkup(createElement(component, props));

test("appearance choices expose native radio groups and different miniature layouts", () => {
  const html = render(AppearanceChoices, { theme: "system", density: "compact", onTheme() {}, onDensity() {} });
  assert.equal((html.match(/name="theme"/g) ?? []).length, 3);
  assert.equal((html.match(/name="density"/g) ?? []).length, 2);
  assert.equal((html.match(/type="radio"/g) ?? []).length, 5);
  assert.doesNotMatch(html, /settings-mini-brand|settings-mini-account/);
  const selected = (html.match(/<input[^>]* checked=""[^>]*>/g) ?? []).map((input) => [
    input.match(/ name="([^"]+)"/)[1], input.match(/ value="([^"]+)"/)[1],
  ]);
  assert.deepEqual(selected, [["theme", "system"], ["density", "compact"]]);
  assert.match(html, /data-tone="light".*data-tone="dark".*data-tone="light".*data-tone="dark" data-split="true"/);
  const density = html.slice(html.indexOf("Плотность карточек"));
  const [standard, compact] = density.split('data-compact="true"');
  assert.equal((standard.match(/class="settings-mini-card"/g) ?? []).length, 4);
  assert.equal((compact.match(/class="settings-mini-card"/g) ?? []).length, 8);
});

test("discussion preview uses the same content in both modes and exposes tree controls only in tree mode", () => {
  const flat = render(DiscussionPreview, { mode: "flat" });
  const tree = render(DiscussionPreview, { mode: "tree" });
  const texts = (html) => Array.from(html.matchAll(/class="comment-text">([^<]+)</g), ([, text]) => text).sort();
  assert.equal(texts(flat).length, 5);
  assert.deepEqual(texts(flat), texts(tree));
  assert.doesNotMatch(flat, /class="comment-rail |branch-toggle/);
  assert.match(tree, /comment-rail-incoming/);
  assert.match(tree, /--comment-indent:3/);
  assert.match(tree, /aria-expanded="true">Свернуть ветку/);
});
