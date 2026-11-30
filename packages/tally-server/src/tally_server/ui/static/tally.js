/* tally web UI — the detail sheet. Everything else is htmx + server-rendered HTML. */
(function () {
  "use strict";

  function filterDestinations() {
    document.querySelectorAll("[data-destination-book]").forEach(function (destination) {
      destination.form.querySelectorAll("[data-book-id]").forEach(function (group) {
        group.hidden = group.dataset.bookId !== destination.value;
        group.disabled = group.hidden;
      });
    });
  }
  filterDestinations();
  document.addEventListener("htmx:afterSwap", filterDestinations);
  document.addEventListener("change", function (e) {
    if (e.target.matches("[data-destination-book]")) {
      e.target.form.querySelectorAll("select[name=ledger_account], select[name=valuation_account]").forEach(function (select) { select.value = ""; });
      filterDestinations();
    }
  });
  var dirtyForms = new Set();
  document.addEventListener("input", function (e) {
    if (e.target.form && (e.target.form.method === "post" || e.target.form.hasAttribute("hx-post"))) dirtyForms.add(e.target.form);
  });
  document.addEventListener("change", function (e) {
    if (e.target.form && (e.target.form.method === "post" || e.target.form.hasAttribute("hx-post"))) dirtyForms.add(e.target.form);
    if (!e.target.matches("[data-book-selector]")) return;
    if (dirtyForms.size && !window.confirm("Discard unsaved changes and switch books?")) {
      e.target.value = e.target.dataset.current;
      return;
    }
    var destination = e.target.value;
    if (document.querySelector("#sheet[open]")) destination = destination.replace(/(\/b\/[^/]+).*/, "$1/");
    var target = new URL(destination, window.location.origin);
    var periodControl = document.getElementById("period-select");
    var period = periodControl ? periodControl.value : new URLSearchParams(window.location.search).get("period");
    if (period) target.searchParams.set("period", period);
    window.location.assign(target.href);
  });
  document.addEventListener("click", function (e) {
    var link = e.target.closest('a[href^="/b/"]');
    if (!link || !dirtyForms.size) return;
    var currentBook = window.location.pathname.split("/")[2];
    if (new URL(link.href).pathname.split("/")[2] !== currentBook && !window.confirm("Discard unsaved changes and switch books?")) e.preventDefault();
  });
  document.addEventListener("submit", function (e) { dirtyForms.delete(e.target); });
  document.addEventListener("htmx:afterRequest", function (e) {
    if (e.detail.successful) dirtyForms.delete(e.detail.elt.closest("form"));
  });

  // Feeds: the mapping editor opens as a full-width row beneath its account row.
  document.addEventListener("click", function (e) {
    var button = e.target.closest("[data-toggle-editor]");
    if (!button) return;
    var row = document.getElementById(button.getAttribute("aria-controls"));
    if (!row) return;
    var open = row.hasAttribute("hidden");
    if (open) row.removeAttribute("hidden"); else row.setAttribute("hidden", "");
    var opener = row.parentElement.querySelector(".link-row [data-toggle-editor]");
    if (opener) opener.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
      var first = row.querySelector("select, input");
      if (first) first.focus({ preventScroll: false });
    } else if (opener) {
      opener.focus();
    }
  });

  // Add account: the ledger path and the gains account follow the name until they are edited by hand;
  // the market-value fields appear only when that box is ticked (the server recomputes everything anyway).
  var accountForm = document.querySelector("[data-account-form]");
  if (accountForm) {
    var nameInput = accountForm.querySelector("[data-slug-source]");
    var targets = accountForm.querySelectorAll("[data-slug-into]");
    var touched = {};
    function slug() {
      if (nameInput.value.indexOf(":") !== -1) return "";
      return nameInput.value.toLowerCase().replace(/[^a-z0-9\s_-]+/g, "").replace(/[\s_-]+/g, "-").replace(/^-+|-+$/g, "");
    }
    function root() {
      var checked = accountForm.querySelector("input[name=kind]:checked");
      return checked ? checked.getAttribute("data-root") : "assets";
    }
    function fill() {
      var s = slug();
      targets.forEach(function (t) {
        if (touched[t.id]) return;
        var prefix = t.getAttribute("data-slug-into") || root() + ":";
        t.placeholder = prefix + (s || "name");
      });
    }
    targets.forEach(function (t) {
      t.addEventListener("input", function () { touched[t.id] = t.value !== ""; });
    });
    nameInput.addEventListener("input", fill);
    accountForm.querySelectorAll("input[name=kind]").forEach(function (r) { r.addEventListener("change", fill); });
    var market = accountForm.querySelector("[data-market]");
    var assert = accountForm.querySelector("[data-assert]");
    if (market) {
      market.addEventListener("change", function () {
        accountForm.querySelectorAll("[data-market-only]").forEach(function (el) { el.hidden = !market.checked; });
        if (market.checked && assert) assert.checked = true;
      });
    }
    fill();
  }

  // Import: show the amount column(s) that the chosen amount mode needs.
  var mappingForm = document.querySelector("[data-mapping-form]");
  if (mappingForm) {
    var mode = mappingForm.querySelector("[data-amount-mode]");
    var showMode = function () {
      var inOut = mode.value === "in_out";
      mappingForm.querySelectorAll("[data-mode]").forEach(function (el) {
        el.hidden = (el.getAttribute("data-mode") === "in_out") !== inOut;
      });
    };
    mode.addEventListener("change", showMode);
    showMode();
  }

  var bitcoinForm = document.querySelector("[data-bitcoin-form]");
  if (bitcoinForm) {
    var keys = bitcoinForm.querySelector("[name=xpub]");
    var signatures = bitcoinForm.querySelector("[name=threshold]");
    var signatureHint = document.getElementById("btc-threshold-help");
    var updateSignatures = function () {
      var count = keys.value.split(/\r?\n/).filter(function (line) { return line.trim(); }).length;
      signatures.required = count > 1;
      signatures.max = count > 1 ? String(count) : "20";
      signatureHint.textContent = count > 1
        ? count + " public keys entered. Enter how many signatures are required (1 to " + count + ")."
        : "For a 2-of-3 wallet, paste all three public keys and enter 2. Leave blank for a single-key wallet.";
    };
    keys.addEventListener("input", updateSignatures);
    updateSignatures();
    bitcoinForm.addEventListener("submit", function () {
      bitcoinForm.querySelector("[type=submit]").disabled = true;
      bitcoinForm.querySelector("[data-bitcoin-pending]").hidden = false;
    });
    window.addEventListener("pageshow", function () {
      bitcoinForm.querySelector("[type=submit]").disabled = false;
      bitcoinForm.querySelector("[data-bitcoin-pending]").hidden = true;
    });
  }

  var sheet = document.getElementById("sheet");
  if (!sheet) return;
  var body = document.getElementById("sheet-body");
  var lastFocus = null;

  function openSheet() {
    if (sheet.open) return;
    lastFocus = document.activeElement;
    sheet.classList.remove("closing");
    sheet.showModal();
    var close = sheet.querySelector("[data-close-sheet]");
    if (close) close.focus({ preventScroll: true });
  }

  function closeSheet() {
    if (!sheet.open) return;
    var reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var finish = function () {
      sheet.classList.remove("closing");
      sheet.close();
      body.innerHTML = "";
      if (lastFocus && typeof lastFocus.focus === "function") lastFocus.focus({ preventScroll: true });
    };
    if (reduce) return finish();
    sheet.classList.add("closing");
    sheet.addEventListener("animationend", finish, { once: true });
  }

  document.addEventListener("htmx:beforeRequest", function (e) {
    if (e.detail && e.detail.target === body) {
      body.innerHTML = "";
      openSheet();
    }
  });
  document.addEventListener("htmx:afterSwap", function (e) {
    if (e.detail && e.detail.target === body) openSheet();
  });
  document.addEventListener("htmx:responseError", function (e) {
    if (e.detail && e.detail.target === body) {
      body.innerHTML = '<div class="error" role="alert">That transaction could not be loaded.</div>';
    }
  });

  sheet.addEventListener("click", function (e) {
    if (e.target === sheet) closeSheet(); // backdrop
    if (e.target.closest("[data-close-sheet]")) closeSheet();
    var link = e.target.closest("a[href]");
    if (link && !link.hasAttribute("hx-get")) closeSheet(); // navigating away from the sheet
  });
  sheet.addEventListener("cancel", function (e) {
    e.preventDefault(); // Escape: animate out instead of snapping shut
    closeSheet();
  });
})();
