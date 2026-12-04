import assert from "node:assert/strict";
import { test } from "node:test";
import {
  displayedVolume, readAudioPreferences, saveAudioPreferences, setPlaybackVolume,
} from "../src/player/audioPreferences.ts";

function useWindow(t, value) {
  Object.defineProperty(globalThis, "window", { value, configurable: true });
  t.after(() => delete globalThis.window);
}

test("player audio saves volume and mute, preserves zero and validates old or malformed data", (t) => {
  const values = new Map();
  useWindow(t, {
    localStorage: {
      getItem: (key) => values.get(key) ?? null,
      setItem: (key, value) => values.set(key, value),
    },
  });
  assert.deepEqual(readAudioPreferences(), { volume: 0.5, muted: false });

  saveAudioPreferences({ volume: 0, muted: true, ignored: "other data" });
  assert.equal(values.size, 1);
  assert.deepEqual(JSON.parse(values.get("clonetube:player-audio")), { volume: 0, muted: true });
  assert.deepEqual(readAudioPreferences(), { volume: 0, muted: true });

  for (const [invalid, expected] of [
    ["{", { volume: 0.5, muted: false }],
    ['{"volume":1.1,"muted":true}', { volume: 0.5, muted: true }],
    ['{"volume":-0.1,"muted":false}', { volume: 0.5, muted: false }],
    ['{"volume":"0","muted":true}', { volume: 0.5, muted: true }],
    ['{"volume":0.65,"muted":"true"}', { volume: 0.65, muted: false }],
  ]) {
    values.set("clonetube:player-audio", invalid);
    assert.deepEqual(readAudioPreferences(), expected, invalid);
  }
});

test("denied reads and writes leave usable player audio defaults", (t) => {
  useWindow(t, {
    get localStorage() { throw new Error("storage denied"); },
  });
  assert.deepEqual(readAudioPreferences(), { volume: 0.5, muted: false });
  assert.doesNotThrow(() => saveAudioPreferences({ volume: 0.8, muted: true }));
});

test("mute displays zero without changing stored volume and direct volume changes end mute", () => {
  const audio = { volume: 0.63, muted: true };
  assert.equal(displayedVolume(audio), 0);
  assert.equal(audio.volume, 0.63);
  audio.muted = false;
  assert.equal(displayedVolume(audio), 0.63);
  audio.muted = true;
  setPlaybackVolume(audio, 0.28);
  assert.deepEqual(audio, { volume: 0.28, muted: false });
  setPlaybackVolume(audio, 0);
  assert.deepEqual(audio, { volume: 0, muted: false });
});
