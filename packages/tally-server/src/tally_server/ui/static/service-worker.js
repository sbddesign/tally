/* Cache only a generic reconnect page. All books, credentials, API calls and writes use the network. */
"use strict";
var CACHE = "tally-offline-v1"; // Bump when offline.html changes.
var OFFLINE = "/static/offline.html";
self.addEventListener("install", function (event) {
  event.waitUntil(caches.open(CACHE).then(function (cache) {
    return cache.add(new Request(OFFLINE, { cache: "reload", credentials: "omit" }));
  }));
});
self.addEventListener("activate", function (event) {
  event.waitUntil(caches.keys().then(function (keys) {
    return Promise.all(keys.filter(function (key) {
      return key.indexOf("tally-offline-") === 0 && key !== CACHE;
    }).map(function (key) { return caches.delete(key); }));
  }).then(function () { return self.clients.claim(); }));
});
self.addEventListener("fetch", function (event) {
  var request = event.request;
  var url = new URL(request.url);
  if (request.method !== "GET" || request.mode !== "navigate" || url.origin !== self.location.origin) return;
  // Limit the fallback to human-facing pages, never API responses, downloads, or HTMX fragments.
  if (!(url.pathname === "/" || url.pathname === "/login" || url.pathname === "/install" ||
        url.pathname === "/settings" || url.pathname === "/books" || url.pathname.indexOf("/b/") === 0)) return;
  event.respondWith(fetch(request).catch(function () {
    return caches.open(CACHE).then(function (cache) { return cache.match(OFFLINE); }).then(function (offline) {
      return offline || Response.error();
    });
  }));
});
