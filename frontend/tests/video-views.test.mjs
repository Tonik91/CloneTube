import assert from "node:assert/strict";
import { test } from "node:test";

import { createPlaybackClock } from "../src/player/playbackClock.ts";

test("the playback clock requires continuous media advancement", () => {
  const clock = createPlaybackClock();
  assert.equal(clock.sample(8, 8_000, 1), 0);
  clock.resume(8, 8_000, 1);
  assert.equal(clock.sample(9, 9_000, 1), 1_000);
  assert.equal(clock.stop(9, 12_000, 1), 0);
  assert.equal(clock.sample(9, 15_000, 1), 0);
  clock.resume(9, 15_000, 1);
  assert.equal(clock.stop(10, 16_000, 1), 1_000);
  assert.equal(clock.sample(10, 20_000, 1), 0);
});

test("seeking or switching representation only re-anchors the clock", () => {
  const clock = createPlaybackClock();
  clock.resume(0, 0, 1);
  assert.equal(clock.sample(1, 1_000, 1), 1_000);
  clock.discard();
  assert.equal(clock.sample(40, 1_001, 1), 0);
  clock.resume(40, 2_000, 1);
  assert.equal(clock.sample(60, 2_001, 1), 0);
  assert.equal(clock.sample(0, 3_000, 1), 0);
  assert.equal(clock.sample(1, 4_000, 1), 1_000);
});

test("rate changes use the previous rate and jitter does not lose time at the threshold", () => {
  const clock = createPlaybackClock();
  clock.resume(0, 0, 2);
  assert.equal(clock.sample(0.5, 240, 2), 240);
  assert.equal(clock.sample(1, 500, 2), 260);
  assert.equal(clock.stop(2, 1_000, 2), 500);

  clock.resume(2, 1_000, 0.5);
  assert.equal(clock.sample(2.5, 2_000, 2), 1_000);
  assert.equal(clock.sample(4.5, 3_000, 2), 1_000);
});
