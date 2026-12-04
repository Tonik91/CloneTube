try {
  const theme = localStorage.getItem("clonetube-theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  // The CSS system preference also works when storage is unavailable.
}
