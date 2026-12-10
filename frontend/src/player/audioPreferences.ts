import type { Preferences } from "../preferenceModel";

export type AudioPreferences = { volume: number; muted: boolean };

export function initialPlaybackAudio(preferences: Pick<Preferences,
  "volume" | "remember_volume" | "last_volume" | "last_muted">): AudioPreferences {
  return preferences.remember_volume
    ? { volume: preferences.last_volume ?? preferences.volume, muted: preferences.last_muted }
    : { volume: preferences.volume, muted: false };
}

export function displayedVolume({ volume, muted }: AudioPreferences) {
  return muted ? 0 : volume;
}

export function setPlaybackVolume(video: AudioPreferences, volume: number) {
  video.volume = volume;
  video.muted = false;
}
