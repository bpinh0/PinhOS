/* PinhOS WebApp Escape-to-Back/Exit bridge (loaded only in --app fullscreen web apps) */
(function () {
  if (window.__pinhosEscBound) return;
  window.__pinhosEscBound = true;
  window.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" && e.key !== "Esc" && e.keyCode !== 27) return;
    if (document.fullscreenElement) return;
    const t = e.target;
    if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) {
      t.blur();
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    const before = window.location.href;
    if (window.history.length > 1) {
      window.history.back();
      setTimeout(function () {
        if (window.location.href === before) {
          window.close();
        }
      }, 220);
    } else {
      window.close();
    }
  }, true);
})();
