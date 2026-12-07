/* PinhOS Fullscreen WebApp Container Bridge (Android/PWA-style experience)
   - Blocks right-click context menu (prevents accidental exit-fullscreen)
   - Keeps Sign-In (accounts.google.com) & all target=_blank / window.open links inside the SAME window
   - Maps Escape & Backspace (outside text inputs) to Back -> cleanly exits app at root via chrome.tabs.remove
*/
(function () {
  if (window.__pinhosWebAppBound) return;
  window.__pinhosWebAppBound = true;

  function closeWebAppNow() {
    try {
      if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.sendMessage) {
        chrome.runtime.sendMessage({ action: "close_app" });
      }
    } catch (e) {}
    try { window.close(); } catch (e) {}
  }

  function isAppRootPage() {
    const p = (window.location.pathname || "/").replace(/\/+$/, "") || "/";
    const q = window.location.search || "";
    return p === "/" && !q;
  }

  // 1. Disable right-click context menu completely in locked fullscreen web apps
  window.addEventListener("contextmenu", function (e) {
    e.preventDefault();
    e.stopPropagation();
    return false;
  }, true);

  // 2. Keep window.open() popups (e.g. Sign In / OAuth) inside the same fullscreen app window
  try {
    const _origOpen = window.open;
    window.open = function (url) {
      if (url && typeof url === "string" && /^https?:\/\//i.test(url)) {
        window.location.href = url;
        return window;
      }
      return _origOpen ? _origOpen.apply(window, arguments) : null;
    };
  } catch (e) {}

  // 3. Keep target="_blank" links in-app and block Android intent:// "Open App" prompts
  document.addEventListener("click", function (e) {
    const a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
    if (!a) return;
    const href = a.getAttribute("href") || "";
    if (/^(intent:|vnd\.youtube:|youtube:)/i.test(href)) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    if (a.target === "_blank" && /^https?:\/\//i.test(a.href)) {
      e.preventDefault();
      e.stopPropagation();
      window.location.href = a.href;
    }
  }, true);

  // 4. Escape & Backspace = Back step-by-step, then exit app cleanly at root (or on double-tap Escape)
  let lastEscTs = 0;
  window.addEventListener("keydown", function (e) {
    const isEsc = e.key === "Escape" || e.key === "Esc" || e.keyCode === 27;
    const isBksp = e.key === "Backspace" || e.keyCode === 8;
    if (!isEsc && !isBksp) return;
    const t = e.target;
    const inText = !!(t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable));
    if (inText) {
      if (isEsc) t.blur();
      return;
    }
    if (isEsc && document.fullscreenElement) return;
    e.preventDefault();
    e.stopPropagation();

    const now = Date.now();
    if (isEsc && (now - lastEscTs) < 420) {
      closeWebAppNow();
      return;
    }
    if (isEsc) lastEscTs = now;

    if (isAppRootPage()) {
      closeWebAppNow();
      return;
    }
    const before = window.location.href;
    if (window.history.length > 1) {
      window.history.back();
      setTimeout(function () {
        if (window.location.href === before) {
          closeWebAppNow();
        }
      }, 260);
    } else {
      closeWebAppNow();
    }
  }, true);
})();
