try {
  const saved = localStorage.getItem("clonetube:preferences:guest");
  const guest = saved === null ? null : JSON.parse(saved);
  const theme = saved === null
    ? localStorage.getItem("clonetube-theme")
    : guest?.version === 1 ? guest.preferences?.theme : undefined;
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  // The CSS system preference also works when storage is unavailable.
}
