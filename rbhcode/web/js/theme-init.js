try {
  var t = localStorage.getItem("rbhcode-theme");
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
} catch (e) {}
