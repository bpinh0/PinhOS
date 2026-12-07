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

  let exitModalEl = null;
  function hideExitConfirm() {
    if (exitModalEl && exitModalEl.parentNode) {
      exitModalEl.parentNode.removeChild(exitModalEl);
    }
    exitModalEl = null;
  }

  function promptExitWebApp() {
    if (exitModalEl) return;
    const hostLabel = (window.location.hostname || "App").replace(/^(www\.|m\.)/, "");
    const overlay = document.createElement("div");
    overlay.id = "__pinhosExitModal";
    overlay.setAttribute("style", [
      "position:fixed;inset:0;z-index:2147483647;display:flex;align-items:center;justify-content:center;",
      "background:rgba(8,10,16,0.78);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);",
      "font-family:system-ui,-apple-system,sans-serif;"
    ].join(""));
    const card = document.createElement("div");
    card.setAttribute("style", [
      "background:#141821;border:1px solid rgba(255,255,255,0.16);border-radius:16px;",
      "padding:20px 24px;min-width:280px;max-width:340px;color:#f1f5f9;",
      "box-shadow:0 20px 50px rgba(0,0,0,0.65);text-align:center;"
    ].join(""));
    const title = document.createElement("div");
    title.textContent = "Exit " + hostLabel + "?";
    title.setAttribute("style", "font-size:17px;font-weight:700;margin-bottom:6px;");
    const sub = document.createElement("div");
    sub.textContent = "Return to PinhOS MODERN desktop";
    sub.setAttribute("style", "font-size:13px;color:#94a3b8;margin-bottom:18px;");
    const row = document.createElement("div");
    row.setAttribute("style", "display:flex;gap:10px;justify-content:center;");

    const btnCancel = document.createElement("button");
    btnCancel.textContent = "Cancel (Esc)";
    btnCancel.setAttribute("style", [
      "flex:1;padding:10px 14px;border-radius:10px;border:1px solid rgba(255,255,255,0.16);",
      "background:#1e2433;color:#e2e8f0;font-size:13px;font-weight:600;cursor:pointer;"
    ].join(""));
    btnCancel.onclick = function () { hideExitConfirm(); };

    const btnExit = document.createElement("button");
    btnExit.textContent = "Exit App (Enter)";
    btnExit.setAttribute("style", [
      "flex:1;padding:10px 14px;border-radius:10px;border:none;",
      "background:#f59e0b;color:#0b0e14;font-size:13px;font-weight:700;cursor:pointer;"
    ].join(""));
    btnExit.onclick = function () { hideExitConfirm(); closeWebAppNow(); };

    overlay.onclick = function (ev) { if (ev.target === overlay) hideExitConfirm(); };
    row.appendChild(btnCancel);
    row.appendChild(btnExit);
    card.appendChild(title);
    card.appendChild(sub);
    card.appendChild(row);
    overlay.appendChild(card);
    (document.body || document.documentElement).appendChild(overlay);
    exitModalEl = overlay;
    setTimeout(function () { try { btnExit.focus(); } catch (e) {} }, 10);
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

  // 4. Escape & Backspace = Back step-by-step, then prompt exit confirmation at root (or double-tap Escape)
  let lastEscTs = 0;
  window.addEventListener("keydown", function (e) {
    const isEsc = e.key === "Escape" || e.key === "Esc" || e.keyCode === 27;
    const isBksp = e.key === "Backspace" || e.keyCode === 8;
    const isEnter = e.key === "Enter" || e.keyCode === 13;
    if (exitModalEl) {
      if (isEsc || isBksp) {
        e.preventDefault();
        e.stopPropagation();
        hideExitConfirm();
      } else if (isEnter) {
        e.preventDefault();
        e.stopPropagation();
        hideExitConfirm();
        closeWebAppNow();
      }
      return;
    }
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
      promptExitWebApp();
      return;
    }
    if (isEsc) lastEscTs = now;

    if (isAppRootPage()) {
      promptExitWebApp();
      return;
    }
    const before = window.location.href;
    if (window.history.length > 1) {
      window.history.back();
      setTimeout(function () {
        if (window.location.href === before) {
          promptExitWebApp();
        }
      }, 260);
    } else {
      promptExitWebApp();
    }
  }, true);
})();
