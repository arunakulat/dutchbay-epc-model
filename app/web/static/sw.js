/*
 * DutchBay EPC Model — strictly static-asset-only Service Worker (#788 / #925 P2-1).
 *
 * Security & DATA-01 invariants:
 *   1. ZERO model logic on-device, ZERO caching of project/financial payloads or PII.
 *   2. Caches ONLY same-origin immutable/static shell assets under `/static/` and the
 *      public `/offline` fallback page.
 *   3. Explicitly bypasses (network-only) every non-GET request, every `/v1/*` API
 *      route, every `/login`, `/logout`, `/run`, `/cases`, `/wizard`, `/screening/badges`,
 *      `/screening/qc` action route, and any response carrying `Set-Cookie`,
 *      `Authorization`, or `Cache-Control: no-store`.
 *   4. For HTML navigation requests (`request.mode === "navigate"`), always fetches
 *      from the network first (never writing authenticated HTML into CacheStorage) and
 *      falls back ONLY to `/offline` when network connectivity is unavailable.
 */

"use strict";

const CACHE_VERSION = "dutchbay-shell-v1";
const OFFLINE_URL = "/offline";
const PRECACHE_ASSETS = [
  OFFLINE_URL,
  "/static/app.css",
  "/static/vendor/htmx.min.js",
  "/static/icons/icon.svg",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
];

const NEVER_CACHE_PREFIXES = [
  "/v1/",
  "/sw.js",
  "/static/sw.js",
  "/login",
  "/logout",
  "/run",
  "/cases",
  "/wizard/run",
  "/wizard/report.",
  "/screening/badges",
  "/screening/qc",
  "/screening/create-scenario",
];

function isBypassedPath(pathname) {
  for (let i = 0; i < NEVER_CACHE_PREFIXES.length; i += 1) {
    const prefix = NEVER_CACHE_PREFIXES[i];
    if (pathname === prefix || pathname.startsWith(prefix)) {
      return true;
    }
  }
  return false;
}

function isCacheableStaticResponse(request, response, pathname) {
  if (!response || response.status !== 200 || response.type !== "basic") {
    return false;
  }
  if (pathname === "/sw.js" || pathname === "/static/sw.js") {
    return false;
  }
  if (request.headers.has("Authorization")) {
    return false;
  }
  const cacheControl = (response.headers.get("Cache-Control") || "").toLowerCase();
  if (cacheControl.includes("no-store") || cacheControl.includes("private")) {
    return false;
  }
  if (response.headers.has("Set-Cookie")) {
    return false;
  }
  return pathname === OFFLINE_URL || pathname.startsWith("/static/");
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_VERSION)
      .then((cache) => cache.addAll(PRECACHE_ASSETS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== CACHE_VERSION)
            .map((staleKey) => caches.delete(staleKey))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") {
    return;
  }
  if (request.headers.has("Authorization")) {
    return;
  }

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) {
    return;
  }

  if (isBypassedPath(url.pathname)) {
    return;
  }

  // HTML page navigations: strictly network-first, NEVER stored in CacheStorage;
  // serve only the public /offline fallback when the network is unreachable.
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request).catch(() =>
        caches.match(OFFLINE_URL).then(
          (cached) =>
            cached ||
            new Response("Offline — server connection required.", {
              status: 503,
              headers: { "Content-Type": "text/plain; charset=utf-8" },
            })
        )
      )
    );
    return;
  }

  // Static shell assets under /static/ (plus /offline): cache-first with safe refresh.
  if (url.pathname === OFFLINE_URL || url.pathname.startsWith("/static/")) {
    event.respondWith(
      caches.match(request).then((cached) => {
        if (cached) {
          return cached;
        }
        return fetch(request).then((response) => {
          if (isCacheableStaticResponse(request, response, url.pathname)) {
            const clone = response.clone();
            caches.open(CACHE_VERSION).then((cache) => {
              cache.put(request, clone);
            });
          }
          return response;
        });
      })
    );
  }
});
