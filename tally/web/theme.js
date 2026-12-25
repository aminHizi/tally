// Runs before the page is drawn, so it never flashes in the wrong colours.
try {
  const t = localStorage.getItem("theme");
  if (t) document.documentElement.dataset.theme = t;
} catch { /* private window */ }
