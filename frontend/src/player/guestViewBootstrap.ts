// IndexedDB serializes the first write across tabs, including HTTP LAN origins
// where Web Locks are unavailable. The value is only used to bootstrap a cookie.
export function guestViewBootstrap(signal: AbortSignal): Promise<string> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const open = indexedDB.open("clonetube-views", 1);

    function abort() {
      reject(signal.reason);
    }
    function finish(next: () => void) {
      signal.removeEventListener("abort", abort);
      next();
    }
    signal.addEventListener("abort", abort, { once: true });
    open.onerror = () => finish(() => reject(open.error));
    open.onblocked = () => finish(() => reject(new Error("Guest view storage is blocked")));
    open.onupgradeneeded = () => open.result.createObjectStore("browser");
    open.onsuccess = () => {
      const database = open.result;
      if (signal.aborted) {
        database.close();
        return;
      }
      const transaction = database.transaction("browser", "readwrite");
      const store = transaction.objectStore("browser");
      const saved = store.get("bootstrap");
      let value: string;
      saved.onsuccess = () => {
        value = saved.result;
        if (typeof value !== "string" || !/^[0-9a-f]{32}$/.test(value)) {
          const random = crypto.getRandomValues(new Uint8Array(16));
          value = Array.from(random, (byte) => byte.toString(16).padStart(2, "0")).join("");
          store.put(value, "bootstrap");
        }
      };
      transaction.oncomplete = () => {
        database.close();
        finish(() => resolve(value));
      };
      transaction.onabort = () => {
        database.close();
        finish(() => reject(transaction.error));
      };
    };
  });
}
