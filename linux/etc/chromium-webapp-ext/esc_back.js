/* PinhOS WebApp Escape & Backspace-to-Back/Exit bridge (loaded only in --app fullscreen web apps) */
(function () {
  if (window.__pinhosEscBound) return;
  window.__pinhosEscBound = true;
  window.addEventListener("keydown", function (e) {
    const isEsc = e.key === "Escape" || e.key === "Esc" || e.keyCode === 27;
    const isBksp = e.key === "Backspace" || e.keyCode === 8;
    if (!isEsc && !isBksp) return;
    const t = e.target;
    const inText = !!(t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable));
    if (inText) {
      if (isEsc) t.blur();
      return; // Let Backspace delete characters normally inside search/text inputs
    }
    if (isEsc && document.fullscreenElement) return;
    e.preventDefault();
    e.stopPropagation();
    const before = window.location.href;
    if (window.history.length > 1) {
      window.history.back();
      setTimeout(function () {
        if (window.location.href === before) {
          window.close();
        }
      }, 240);
    } else {
      window.close();
    }
  }, true);
})();
