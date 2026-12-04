const STORAGE_KEY = "clonetube:player-audio";

export type AudioPreferences = { volume: number; muted: boolean };

export function displayedVolume({ volume, muted }: AudioPreferences) {
  return muted ? 0 : volume;
}

export function setPlaybackVolume(video: AudioPreferences, volume: number) {
  video.volume = volume;
  video.muted = false;
}

export function readAudioPreferences(): AudioPreferences {
  const defaults = { volume: 0.5, muted: false };
  try {
    const saved: Partial<AudioPreferences> | null = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "null");
    return {
      volume: typeof saved?.volume === "number" && saved.volume >= 0 && saved.volume <= 1
        ? saved.volume : defaults.volume,
      muted: typeof saved?.muted === "boolean" ? saved.muted : defaults.muted,
    };
  } catch {
    return defaults;
  }
}

export function saveAudioPreferences({ volume, muted }: AudioPreferences) {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ volume, muted }));
  } catch {
    // The current video remains adjustable when storage is denied or full.
  }
}
