/* Copy buttons: [data-copy="#id"] copies that element's text. Invite links, tokens and agent credentials are
   shown once, so a copy must never fail silently (#159). The Clipboard API exists only in secure contexts (https
   or localhost) and may reject; then the older execCommand copy is tried, and failing that the text stays
   selected with a keyboard instruction. Every outcome shows on the button and is announced. */
(function () {
  "use strict";

  var keys = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "") ? "⌘C" : "Ctrl+C";
  // Created at load: screen readers often skip text written into a live region inserted in the same tick.
  var status = document.createElement("span");
  status.className = "visually-hidden";
  status.setAttribute("role", "status");
  document.body.appendChild(status);

  function announce(message) {
    status.textContent = message;
  }

  function select(source) {
    var range = document.createRange();
    range.selectNodeContents(source);
    var selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  function show(button, label, message, ms) {
    if (!button.hasAttribute("data-copy-label")) button.setAttribute("data-copy-label", button.textContent);
    button.textContent = label;
    announce(message);
    clearTimeout(button.copyTimer);
    button.copyTimer = setTimeout(function () {
      button.textContent = button.getAttribute("data-copy-label");
    }, ms);
  }

  document.addEventListener("click", function (e) {
    var button = e.target.closest && e.target.closest("[data-copy]");
    if (!button) return;
    var source = document.querySelector(button.getAttribute("data-copy"));
    if (!source) return;
    var copied = function () { show(button, "Copied", "Copied to the clipboard.", 1500); };
    var manual = function () {
      select(source);
      show(button, "Press " + keys, "Could not copy automatically. The text is selected: press " + keys + " to copy it.", 8000);
    };
    var legacy = function () {
      select(source);
      var ok = false;
      try { ok = document.execCommand("copy") === true; } catch (err) { ok = false; }
      if (ok) copied(); else manual();
    };
    var pending = null;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try { pending = navigator.clipboard.writeText(source.textContent.trim()); } catch (err) { pending = null; }
    }
    if (pending && typeof pending.then === "function") pending.then(copied, legacy);
    else legacy();
  });
})();
