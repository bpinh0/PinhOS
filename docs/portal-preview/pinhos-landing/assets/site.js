/* PinhOS Shared Site Script: theme toggle, mobile nav, and single-source version hydration */
(function () {
  const root = document.documentElement;
  const savedTheme = localStorage.getItem("pinhos_theme");
  if (savedTheme === "light" || savedTheme === "dark") {
    root.setAttribute("data-theme", savedTheme);
  }

  function updateThemeLabel(btn) {
    if (!btn) return;
    const isLight =
      root.getAttribute("data-theme") === "light" ||
      (!root.getAttribute("data-theme") && window.matchMedia("(prefers-color-scheme: light)").matches);
    btn.textContent = isLight ? "Dark" : "Light";
    btn.setAttribute("aria-label", isLight ? "Switch to dark theme" : "Switch to light theme");
  }

  const themeBtn = document.getElementById("theme-toggle");
  if (themeBtn) {
    updateThemeLabel(themeBtn);
    themeBtn.addEventListener("click", function () {
      const current =
        root.getAttribute("data-theme") ||
        (window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
      const next = current === "light" ? "dark" : "light";
      root.setAttribute("data-theme", next);
      localStorage.setItem("pinhos_theme", next);
      updateThemeLabel(themeBtn);
    });
  }

  const menuBtn = document.getElementById("menu-toggle");
  const navList = document.getElementById("nav-links");
  if (menuBtn && navList) {
    menuBtn.addEventListener("click", function () {
      const open = navList.classList.toggle("open");
      menuBtn.setAttribute("aria-expanded", String(open));
    });
  }

  // Hydrate version & license slots from single source of truth (/assets/site-data.json)
  const dataPath = document.body.getAttribute("data-site-data") || "/assets/site-data.json";
  fetch(dataPath)
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (data) {
      if (!data) return;
      document.querySelectorAll("[data-bind]").forEach(function (el) {
        const key = el.getAttribute("data-bind");
        const val = key.split(".").reduce(function (obj, k) {
          return obj && obj[k] !== undefined ? obj[k] : undefined;
        }, data);
        if (val !== undefined && val !== null) {
          el.textContent = String(val);
        }
      });
    })
    .catch(function () { /* Static fallback remains visible */ });
})();
