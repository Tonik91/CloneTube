import assert from "node:assert/strict";
import { test } from "node:test";
import { isDoubleSurfacePress } from "../src/player/surfacePress.ts";

test("fullscreen activation recognizes desktop double clicks and nearby mobile taps", () => {
  const mouse = { pointerType: "mouse", detail: 1, time: 100, x: 50, y: 50 };
  assert.equal(isDoubleSurfacePress(mouse, { ...mouse, time: 550, detail: 2 }), true);
  assert.equal(isDoubleSurfacePress(mouse, { ...mouse, time: 610, detail: 2 }), false);
  assert.equal(isDoubleSurfacePress(mouse, { ...mouse, time: 150 }), false);
  assert.equal(isDoubleSurfacePress(mouse, { ...mouse, time: 150, x: 65, detail: 2 }), false);

  const touch = { ...mouse, pointerType: "touch" };
  assert.equal(isDoubleSurfacePress(touch, { ...touch, time: 320, x: 65 }), true);
  assert.equal(isDoubleSurfacePress(touch, { ...touch, time: 430 }), false);
  assert.equal(isDoubleSurfacePress(touch, { ...touch, time: 320, x: 80 }), false);
  assert.equal(isDoubleSurfacePress(touch, { ...mouse, time: 320, detail: 2 }), false);
});
