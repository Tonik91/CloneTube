import assert from "node:assert/strict";
import { test } from "node:test";
import { readCommentMode, saveCommentMode } from "../src/commentPreferences.ts";
import { appendReplyPage, applyCommentChange, commentAncestors, commentTree } from "../src/commentThreads.ts";

const reply = (id, parent_id, depth, extra = {}) => ({ id, parent_id, depth, ...extra });

test("the tree groups siblings, preserves actual ancestors, and caps only the visual indent", () => {
  const items = [
    reply("a", "root", 1), reply("b", "root", 1), reply("aa", "a", 2),
    reply("aaa", "aa", 3), reply("ba", "b", 2), reply("aaaa", "aaa", 4), reply("ab", "a", 2),
  ];
  const byId = new Map(items.map((item) => [item.id, item]));
  const rows = commentTree("root", items, new Set(["aa"]));
  assert.deepEqual(rows.map(({ item, indent, hidden }) => [item.id, indent, hidden]), [
    ["a", 1, false], ["aa", 2, false], ["aaa", 3, true], ["aaaa", 3, true],
    ["ab", 2, false], ["b", 1, false], ["ba", 2, false],
  ]);
  assert.deepEqual([...commentAncestors(byId.get("aaaa"), byId)], ["aaa", "aa", "a", "root"]);
  assert.deepEqual(items.map(({ id }) => id), ["a", "b", "aa", "aaa", "ba", "aaaa", "ab"]);
});

test("pages place acknowledged local replies in server order without duplicates and preserve edits", () => {
  const a = reply("a", "root", 1);
  const b = reply("b", "a", 2);
  const c = reply("c", "a", 2, { content: "Edited" });
  const d = reply("d", "root", 1);
  const locals = new Set(["c", "d"]);
  const items = appendReplyPage([a, c, d], locals, [a, b, { ...c, content: "Earlier snapshot" }]);
  assert.deepEqual(items, [a, b, c, d]);
  assert.deepEqual(appendReplyPage(items, new Set(["d"]), [d]), [a, b, c, d]);
});

test("a server-confirmed tombstone erases cached content and both author names", () => {
  const item = reply("b", "a", 2, { content: "Text", author: "author", reply_to_author: "recipient", reply_count: 0 });
  assert.deepEqual(applyCommentChange(item, { id: "b", deleted: true, reply_count: 2 }), {
    ...item, deleted: true, author: null, reply_to_author: null, content: null, reply_count: 2,
  });
});

test("flat is the default and tree mode is persisted with safe storage fallback", (t) => {
  const values = new Map();
  Object.defineProperty(globalThis, "window", {
    configurable: true, value: {
      localStorage: { getItem: (key) => values.get(key), setItem: (key, value) => values.set(key, value) },
    },
  });
  t.after(() => delete globalThis.window);
  assert.equal(readCommentMode(), "flat");
  saveCommentMode("tree");
  assert.equal(readCommentMode(), "tree");
  saveCommentMode("flat");
  assert.equal(readCommentMode(), "flat");
  values.set("clonetube:comment-mode", "corrupt");
  assert.equal(readCommentMode(), "flat");
  Object.defineProperty(window, "localStorage", { get() { throw new Error("storage denied"); } });
  assert.equal(readCommentMode(), "flat");
  assert.doesNotThrow(() => saveCommentMode("tree"));
});

test("tree rails continue across branches, stop at the last sibling, and share the third lane at greater depth", () => {
  const items = [
    reply("a", "root", 1), reply("b", "root", 1),
    reply("aa", "a", 2), reply("ab", "a", 2),
    reply("aaa", "aa", 3), reply("aaaa", "aaa", 4), reply("ab1", "ab", 3),
  ];
  const byId = new Map(commentTree("root", items, new Set()).map((row) => [row.item.id, row]));
  assert.deepEqual([...byId.values()].map(({ item, through, continues, startsChild }) =>
    [item.id, through, continues, startsChild]), [
    ["a", [], true, true],
    ["aa", [1], true, true],
    ["aaa", [1, 2], true, false],
    ["aaaa", [1, 2], false, false],
    ["ab", [1], false, true],
    ["ab1", [1], false, false],
    ["b", [], false, false],
  ]);
  const collapsed = commentTree("root", items, new Set(["aa"]));
  assert.equal(collapsed.find(({ item }) => item.id === "aa").startsChild, false);
  assert.equal(collapsed.find(({ item }) => item.id === "aaa").hidden, true);
  assert.equal(collapsed.find(({ item }) => item.id === "ab").hidden, false);
});
