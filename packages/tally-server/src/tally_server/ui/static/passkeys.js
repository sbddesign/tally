/* tally web UI — passkeys. The only place the UI uses fetch: WebAuthn needs JavaScript, htmx does the rest.
   Buttons carry data-passkey="login" | "register" (with data-invite) | "add"; status goes to [data-passkey-status]. */
(function () {
  "use strict";

  var supported = !!(window.PublicKeyCredential && navigator.credentials && window.isSecureContext);

  function b64uToBuf(s) {
    s = String(s).replace(/-/g, "+").replace(/_/g, "/");
    while (s.length % 4) s += "=";
    var bin = atob(s), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }
  function bufToB64u(buf) {
    var bytes = new Uint8Array(buf), bin = "";
    for (var i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  function withIds(list) {
    return (list || []).map(function (c) { return Object.assign({}, c, { id: b64uToBuf(c.id) }); });
  }

  // Older Safari lacks parseCreationOptionsFromJSON / toJSON, so both directions have a manual fallback.
  function parseCreate(json) {
    if (PublicKeyCredential.parseCreationOptionsFromJSON) return PublicKeyCredential.parseCreationOptionsFromJSON(json);
    var o = Object.assign({}, json, { challenge: b64uToBuf(json.challenge) });
    o.user = Object.assign({}, json.user, { id: b64uToBuf(json.user.id) });
    if (json.excludeCredentials) o.excludeCredentials = withIds(json.excludeCredentials);
    return o;
  }
  function parseGet(json) {
    if (PublicKeyCredential.parseRequestOptionsFromJSON) return PublicKeyCredential.parseRequestOptionsFromJSON(json);
    var o = Object.assign({}, json, { challenge: b64uToBuf(json.challenge) });
    if (json.allowCredentials) o.allowCredentials = withIds(json.allowCredentials);
    return o;
  }
  function credToJSON(cred) {
    if (typeof cred.toJSON === "function") return cred.toJSON();
    var r = cred.response;
    var out = {
      id: cred.id, rawId: bufToB64u(cred.rawId), type: cred.type,
      authenticatorAttachment: cred.authenticatorAttachment || null,
      clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {},
      response: { clientDataJSON: bufToB64u(r.clientDataJSON) }
    };
    if (r.attestationObject) {
      out.response.attestationObject = bufToB64u(r.attestationObject);
      out.response.transports = typeof r.getTransports === "function" ? r.getTransports() : [];
    } else {
      out.response.authenticatorData = bufToB64u(r.authenticatorData);
      out.response.signature = bufToB64u(r.signature);
      out.response.userHandle = r.userHandle ? bufToB64u(r.userHandle) : null;
    }
    return out;
  }

  function post(url, body) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(body || {})
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error((data.error && data.error.message) || ("The server answered " + res.status + "."));
        return data;
      });
    });
  }

  function status(text, bad) {
    var el = document.querySelector("[data-passkey-status]");
    if (!el) return;
    el.textContent = text || "";
    el.classList.toggle("tone-bad", !!bad);
  }
  function explain(err) {
    if (!err) return "Something went wrong.";
    if (err.name === "NotAllowedError") return "That was cancelled or timed out. Try again.";
    if (err.name === "InvalidStateError") return "This device already has a passkey for tally.";
    if (err.name === "SecurityError") return "This page's address does not match the server's public URL.";
    return err.message || "Something went wrong.";
  }

  function register(button) {
    var invite = button.getAttribute("data-invite") || null;
    var nameInput = document.querySelector("input[name=passkey_name]");
    status("Waiting for your device…");
    return post("/webauthn/register/options", invite ? { invite: invite } : {})
      .then(function (opts) { return navigator.credentials.create({ publicKey: parseCreate(opts) }); })
      .then(function (cred) {
        status("Saving…");
        return post("/webauthn/register/verify", {
          invite: invite, name: nameInput ? nameInput.value : "", credential: credToJSON(cred)
        });
      })
      .then(function (data) { status("Done."); location.assign(data.redirect || "/"); });
  }
  function login() {
    status("Waiting for your device…");
    return post("/webauthn/login/options", {})
      .then(function (opts) { return navigator.credentials.get({ publicKey: parseGet(opts) }); })
      .then(function (cred) { status("Checking…"); return post("/webauthn/login/verify", { credential: credToJSON(cred) }); })
      .then(function (data) { status("Signed in."); location.assign(data.redirect || "/"); });
  }

  document.addEventListener("click", function (e) {
    var button = e.target.closest("[data-passkey]");
    if (!button || button.disabled) return;
    e.preventDefault();
    button.disabled = true;
    var run = button.getAttribute("data-passkey") === "login" ? login() : register(button);
    run.catch(function (err) { status(explain(err), true); }).then(function () { button.disabled = false; });
  });

  function init() {
    var buttons = document.querySelectorAll("[data-passkey]");
    if (!buttons.length || supported) return;
    buttons.forEach(function (b) { b.disabled = true; });
    var msg = document.querySelector("[data-passkey-unsupported]");
    if (msg) msg.hidden = false;
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
