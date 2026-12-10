export const THEMES = ["system", "light", "dark"] as const;
export const COMMENT_MODES = ["flat", "tree"] as const;
export const PLAYBACK_RATES = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2] as const;
export const QUALITIES = ["auto", "best", "data-saver"] as const;
export const DENSITIES = ["standard", "compact"] as const;

export type Theme = typeof THEMES[number];
export type CommentMode = typeof COMMENT_MODES[number];
export type AccountPreferences = {
  theme: Theme;
  comment_mode: CommentMode;
  autoplay: boolean;
  autoplay_next: boolean;
  playback_rate: typeof PLAYBACK_RATES[number];
};
export type Preferences = AccountPreferences & {
  volume: number;
  remember_volume: boolean;
  last_volume: number | null;
  last_muted: boolean;
  quality: typeof QUALITIES[number];
  density: typeof DENSITIES[number];
};

export const DEFAULT_PREFERENCES: Readonly<Preferences> = Object.freeze({
  theme: "system",
  comment_mode: "flat",
  autoplay: true,
  autoplay_next: true,
  playback_rate: 1,
  volume: 0.5,
  remember_volume: true,
  last_volume: null,
  last_muted: false,
  quality: "auto",
  density: "standard",
});

function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : {};
}

function choice<T>(options: readonly T[], value: unknown, fallback: T): T {
  return options.find((option) => option === value) ?? fallback;
}

function boolean(value: unknown, fallback: boolean) {
  return typeof value === "boolean" ? value : fallback;
}

function volume<T extends number | null>(value: unknown, fallback: T): number | T {
  return typeof value === "number" && value >= 0 && value <= 1 ? value : fallback;
}

export function accountPreferences(source: Preferences): AccountPreferences {
  const { theme, comment_mode, autoplay, autoplay_next, playback_rate } = source;
  return { theme, comment_mode, autoplay, autoplay_next, playback_rate };
}

export function validatePreferences(value: unknown): Preferences {
  const input = record(value);
  const defaults = DEFAULT_PREFERENCES;
  return {
    theme: choice(THEMES, input.theme, defaults.theme),
    comment_mode: choice(COMMENT_MODES, input.comment_mode, defaults.comment_mode),
    autoplay: boolean(input.autoplay, defaults.autoplay),
    autoplay_next: boolean(input.autoplay_next, defaults.autoplay_next),
    playback_rate: choice(PLAYBACK_RATES, input.playback_rate, defaults.playback_rate),
    volume: volume(input.volume, defaults.volume),
    remember_volume: boolean(input.remember_volume, defaults.remember_volume),
    last_volume: volume(input.last_volume, defaults.last_volume),
    last_muted: boolean(input.last_muted, defaults.last_muted),
    quality: choice(QUALITIES, input.quality, defaults.quality),
    density: choice(DENSITIES, input.density, defaults.density),
  };
}

export function parseAccountPreferences(value: unknown): AccountPreferences | null {
  if (value === null) return null;
  const input = record(value);
  const validated = accountPreferences(validatePreferences(input));
  if (Object.entries(validated).some(([field, validValue]) => input[field] !== validValue)) {
    throw new Error("Invalid account preferences");
  }
  return validated;
}

export type PreferenceStorage = Pick<Storage, "getItem" | "setItem">;

export function preferenceKey(accountId: string | null) {
  return accountId === null ? "clonetube:preferences:guest" : `clonetube:preferences:account:${accountId}`;
}

export function readPreferences(storage: PreferenceStorage, accountId: string | null): Preferences | undefined {
  const saved = storage.getItem(preferenceKey(accountId));
  if (saved === null) return undefined;
  try {
    const envelope = record(JSON.parse(saved));
    const values = envelope.preferences;
    return envelope.version === 1 && values !== null && typeof values === "object" && !Array.isArray(values)
      ? validatePreferences(values) : undefined;
  } catch {
    return undefined;
  }
}

export function writePreferences(storage: PreferenceStorage, accountId: string | null, preferences: Preferences) {
  storage.setItem(preferenceKey(accountId), JSON.stringify({ version: 1, preferences }));
}

export function migrateGuestPreferences(storage: PreferenceStorage): Preferences | undefined {
  const theme = storage.getItem("clonetube-theme");
  const mode = storage.getItem("clonetube:comment-mode");
  const audio = storage.getItem("clonetube:player-audio");
  if (theme === null && mode === null && audio === null) return undefined;

  let previousAudio: Record<string, unknown> = {};
  try {
    if (audio !== null) previousAudio = record(JSON.parse(audio));
  } catch {
    // The remaining preferences can still be migrated.
  }
  return validatePreferences({
    theme,
    comment_mode: mode,
    last_volume: previousAudio.volume,
    last_muted: previousAudio.muted,
  });
}
