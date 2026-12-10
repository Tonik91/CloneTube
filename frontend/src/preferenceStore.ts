import {
  accountPreferences, DEFAULT_PREFERENCES, migrateGuestPreferences, preferenceKey, readPreferences,
  validatePreferences, writePreferences,
} from "./preferenceModel";
import type { AccountPreferences, Preferences, PreferenceStorage } from "./preferenceModel";

type Loader = (accountId: string, signal: AbortSignal) => Promise<AccountPreferences | null>;

type Snapshot = {
  accountId: string | null;
  generation: number;
  preferences: Readonly<Preferences>;
  ready: boolean;
  storageAvailable: boolean;
  initializationFailed: boolean;
};

const INITIAL_SNAPSHOT: Snapshot = {
  accountId: null,
  generation: 0,
  preferences: DEFAULT_PREFERENCES,
  ready: true,
  storageAvailable: true,
  initializationFailed: false,
};

export function createPreferenceStore(storage: () => PreferenceStorage, loadAccount: Loader) {
  let snapshot = INITIAL_SNAPSHOT;
  let initialization: AbortController | undefined;
  const listeners = new Set<() => void>();
  const unsaved = new Map<string | null, Preferences>();

  function publish(patch: Partial<Snapshot>) {
    snapshot = { ...snapshot, ...patch };
    listeners.forEach((listen) => listen());
  }

  function read(accountId: string | null) {
    try {
      return { values: readPreferences(storage(), accountId), storageAvailable: true };
    } catch {
      return { values: undefined, storageAvailable: false };
    }
  }

  function persist(accountId: string | null, values: Preferences) {
    try {
      writePreferences(storage(), accountId, values);
      unsaved.delete(accountId);
      return true;
    } catch {
      unsaved.set(accountId, values);
      return false;
    }
  }

  function local(accountId: string | null) {
    const memory = unsaved.get(accountId);
    if (memory) return { values: memory, storageAvailable: false };

    const local = read(accountId);
    if (accountId !== null || local.values || !local.storageAvailable) return local;
    try {
      // An existing envelope, even from a newer version, takes precedence over legacy keys.
      const source = storage();
      if (source.getItem(preferenceKey(null)) !== null) return local;
      const migrated = migrateGuestPreferences(source);
      if (migrated) return { values: migrated, storageAvailable: persist(null, migrated) };
    } catch {
      return { values: undefined, storageAvailable: false };
    }
    return local;
  }

  function apply(values: Preferences) {
    initialization?.abort();
    initialization = undefined;
    publish({
      preferences: values,
      storageAvailable: persist(snapshot.accountId, values),
      ready: true,
      initializationFailed: false,
    });
  }

  function refreshStorage() {
    if (unsaved.has(snapshot.accountId)) return;
    const { values, storageAvailable } = read(snapshot.accountId);
    if (values) {
      initialization?.abort();
      initialization = undefined;
      publish({ preferences: values, ready: true, storageAvailable, initializationFailed: false });
    }
  }

  async function setAccount(accountId: string | null) {
    if (accountId === snapshot.accountId) return;
    initialization?.abort();
    initialization = undefined;
    const { values, storageAvailable } = local(accountId);
    publish({
      accountId,
      generation: snapshot.generation + 1,
      preferences: values ?? DEFAULT_PREFERENCES,
      storageAvailable,
      ready: accountId === null || !!values,
      initializationFailed: false,
    });
    if (snapshot.ready || accountId === null) return;

    const controller = new AbortController();
    initialization = controller;
    const timeout = setTimeout(() => {
      controller.abort();
      if (initialization === controller) {
        initialization = undefined;
        publish({ ready: true, initializationFailed: true });
      }
    }, 5000);
    controller.signal.addEventListener("abort", () => clearTimeout(timeout), { once: true });
    try {
      const account = await loadAccount(accountId, controller.signal);
      if (initialization === controller) {
        // A second tab may have populated the local scope while the request was in flight.
        const current = read(accountId).values;
        apply(current ?? { ...DEFAULT_PREFERENCES, ...account });
      }
    } catch {
      if (initialization === controller) publish({ ready: true, initializationFailed: true });
    } finally {
      clearTimeout(timeout);
      if (initialization === controller) initialization = undefined;
    }
  }

  const guest = local(null);
  snapshot = {
    ...INITIAL_SNAPSHOT,
    preferences: guest.values ?? DEFAULT_PREFERENCES,
    storageAvailable: guest.storageAvailable,
  };

  return {
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    setAccount,
    refreshStorage,
    seedNewAccount(accountId: string, guestValues: Preferences) {
      if (snapshot.accountId === accountId) return;
      if (!local(accountId).values) persist(accountId, validatePreferences(guestValues));
    },
    update(generation: number, patch: Partial<Preferences>) {
      if (snapshot.generation === generation && snapshot.ready) apply(validatePreferences({ ...snapshot.preferences, ...patch }));
    },
    reset(generation: number) {
      if (snapshot.generation === generation) apply(DEFAULT_PREFERENCES);
    },
    restore(generation: number, before: AccountPreferences, saved: AccountPreferences) {
      if (snapshot.generation !== generation) return false;
      const current = accountPreferences(snapshot.preferences);
      if (Object.keys(current).some((field) => current[field as keyof AccountPreferences] !== before[field as keyof AccountPreferences])) {
        return false;
      }
      apply({ ...snapshot.preferences, ...saved });
      return true;
    },
  };
}
