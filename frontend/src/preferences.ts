import { useMemo, useSyncExternalStore } from "react";
import { getAccountPreferences } from "./api";
import { preferenceKey } from "./preferenceModel";
import { createPreferenceStore } from "./preferenceStore";
import type { Preferences } from "./preferenceModel";

export const preferencesStore = createPreferenceStore(() => window.localStorage, getAccountPreferences);

function applyTheme() {
  const { theme } = preferencesStore.getSnapshot().preferences;
  if (theme === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
}

if (typeof window !== "undefined") {
  applyTheme();
  preferencesStore.subscribe(applyTheme);
  window.addEventListener("storage", (event) => {
    if (event.key === preferenceKey(preferencesStore.getSnapshot().accountId)) preferencesStore.refreshStorage();
  });
}

export function usePreferences() {
  const snapshot = useSyncExternalStore(
    preferencesStore.subscribe, preferencesStore.getSnapshot, preferencesStore.getSnapshot,
  );
  const { generation } = snapshot;
  const update = useMemo(() => (patch: Partial<Preferences>) => preferencesStore.update(generation, patch), [generation]);
  return { ...snapshot, update };
}
