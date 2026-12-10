import assert from "node:assert/strict";
import { test } from "node:test";
import { displayedVolume, initialPlaybackAudio, setPlaybackVolume } from "../src/player/audioPreferences.ts";

test("player initializes from default volume until a remembered value is available", () => {
  const preferences = { volume: 0.37, last_volume: null, last_muted: false, remember_volume: true };
  assert.deepEqual(initialPlaybackAudio(preferences), { volume: 0.37, muted: false });
  assert.deepEqual(initialPlaybackAudio({ ...preferences, last_volume: 0 }), { volume: 0, muted: false });
  assert.deepEqual(initialPlaybackAudio({ ...preferences, last_volume: 0.8, last_muted: true }),
    { volume: 0.8, muted: true });
  assert.deepEqual(initialPlaybackAudio({ ...preferences, last_volume: 0.8, last_muted: true, remember_volume: false }),
    { volume: 0.37, muted: false });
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
