/* PinhOS WebApp Background Service Worker: closes kiosk/app tab reliably when content script requests exit */
chrome.runtime.onMessage.addListener(function (msg, sender) {
  if (msg && msg.action === "close_app" && sender && sender.tab && sender.tab.id !== undefined) {
    chrome.tabs.remove(sender.tab.id);
  }
});
