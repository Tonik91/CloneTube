import assert from "node:assert/strict";
import { test } from "node:test";
import { preferredVariant } from "../src/player/qualityPreference.ts";

test("quality preferences select from the current manifest without relying on order or orientation", () => {
  const mid = { width: 720, height: 1280 };
  const low = { width: 640, height: 360 };
  const high = { width: 1080, height: 1920 };
  const variants = [mid, high, low];
  assert.equal(preferredVariant(variants, "best"), high);
  assert.equal(preferredVariant(variants, "data-saver"), low);
  assert.equal(preferredVariant(variants, "auto"), undefined);
  assert.equal(preferredVariant([mid], "best"), mid);
  assert.equal(preferredVariant([], "data-saver"), undefined);
  assert.deepEqual(variants, [mid, high, low]);
});
