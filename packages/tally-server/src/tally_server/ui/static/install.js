/* Optional home-screen installation. No credentials or book data go into browser storage. */
(function () {
  "use strict";

  var deferredPrompt = null;
  var installed = false;
  var prompting = false;
  var dismissed = false;
  var dismissalKey = "tally-install-dismissed";
  var displayMode = window.matchMedia("(display-mode: standalone), (display-mode: fullscreen)");
  var ios = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  var android = /Android/.test(navigator.userAgent);
  try { dismissed = localStorage.getItem(dismissalKey) === "1"; } catch (_) { /* Storage may be unavailable. */ }

  function standalone() { return installed || displayMode.matches || navigator.standalone === true; }
  function dismiss() {
    dismissed = true;
    try { localStorage.setItem(dismissalKey, "1"); } catch (_) { /* Keep the in-page choice. */ }
    update();
  }
  function update() {
    var inApp = standalone();
    document.querySelectorAll("[data-install-invitation]").forEach(function (el) {
      el.hidden = inApp || dismissed || !window.isSecureContext || !(ios || android || deferredPrompt);
    });
    document.querySelectorAll("[data-install-link], [data-install-options]").forEach(function (el) { el.hidden = inApp; });
    document.querySelectorAll("[data-install-installed]").forEach(function (el) { el.hidden = !inApp; });
    document.querySelectorAll("[data-install-button]").forEach(function (el) {
      el.hidden = inApp || !deferredPrompt;
      el.disabled = prompting;
    });
    document.querySelectorAll("[data-install-insecure]").forEach(function (el) { el.hidden = window.isSecureContext; });
    document.querySelectorAll("[data-install-description]").forEach(function (el) {
      el.textContent = inApp ? "You’re using tally as an app on this device." :
        "Open your books straight from your home screen, in their own window.";
    });
  }
  function status(message) {
    document.querySelectorAll("[data-install-status]").forEach(function (el) { el.textContent = message; });
  }
  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();
    deferredPrompt = event;
    update();
  });
  window.addEventListener("appinstalled", function () {
    installed = true;
    deferredPrompt = null;
    status("tally has been added to this device. Look for the green tally icon.");
    dismiss();
  });
  displayMode.addEventListener("change", update);
  window.addEventListener("pageshow", update);
  document.addEventListener("htmx:afterSwap", update);
  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-install-dismiss]")) return dismiss();
    if (!event.target.closest("[data-install-button]") || !deferredPrompt || prompting) return;
    var prompt = deferredPrompt;
    deferredPrompt = null; // A browser install prompt is single-use.
    prompting = true;
    update();
    function finished() { prompting = false; update(); }
    function failed() {
      status("The install prompt couldn’t open. Use the browser steps below, or try again later.");
      finished();
    }
    try {
      // Must run in this click, before any asynchronous work, to retain user activation.
      Promise.resolve(prompt.prompt()).then(function () { return prompt.userChoice; }).then(function (choice) {
        if (choice.outcome === "accepted") {
          status("Installation requested. Follow your browser’s confirmation, then look for the green tally icon.");
          dismiss();
        } else {
          status("No problem. You can add tally later from Settings.");
          dismiss();
        }
        finished();
      }, failed);
    } catch (_) { failed(); }
  });

  var method = document.querySelector('[data-install-method="' + (ios ? "ios" : android ? "android" : "desktop") + '"]');
  if (method) method.open = true;
  update();

  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/service-worker.js", { scope: "/", updateViaCache: "none" }).catch(function () {
      // Installation guidance and the online app still work without an offline fallback.
    });
  }
})();
