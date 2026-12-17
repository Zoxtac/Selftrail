const CACHE_NAME = 'selftrail-v59';
const TILE_CACHE = 'selftrail-tuiles-v1';
const TILE_CACHE_MAX = 400;
const NAV_TIMEOUT_MS = 3000;
const SHELL_URL = '/voyages';

const STATIC_ASSETS = [
  SHELL_URL,
  '/manifest.webmanifest',
  '/static/i18n.js',
  '/static/leaflet/leaflet.css',
  '/static/leaflet/leaflet.js',
  '/static/leaflet/images/layers.png',
  '/static/leaflet/images/layers-2x.png',
  '/static/leaflet/images/marker-icon.png',
  '/static/leaflet/images/marker-icon-2x.png',
  '/static/leaflet/images/marker-shadow.png',
  '/static/icons/apple-touch-icon.png',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/api/fonts.css',
  '/static/pdfjs/pdf.min.js',
  '/static/pdfjs/pdf.worker.min.js'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS))
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys
          .filter((k) => k !== CACHE_NAME && k !== TILE_CACHE)
          .map((k) => caches.delete(k))
      )
    ).then(() => self.clients.claim())
  );
});

function fetchWithTimeout(request, ms) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('timeout')), ms);
    fetch(request).then(
      (res) => { clearTimeout(timer); resolve(res); },
      (err) => { clearTimeout(timer); reject(err); }
    );
  });
}

// La même page HTML sert /voyages et /voyage/<id> : on la met en cache sous une seule clé.
async function navigationHandler(request) {
  const cache = await caches.open(CACHE_NAME);
  try {
    const res = await fetchWithTimeout(request, NAV_TIMEOUT_MS);
    if (res && res.status === 200) cache.put(SHELL_URL, res.clone());
    return res;
  } catch {
    const cached = await cache.match(SHELL_URL);
    return cached || Response.error();
  }
}

async function trimCache(cache, max) {
  const keys = await cache.keys();
  if (keys.length > max) {
    await Promise.all(keys.slice(0, keys.length - max).map((k) => cache.delete(k)));
  }
}

async function tileHandler(request) {
  const cache = await caches.open(TILE_CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  try {
    const res = await fetch(request);
    if (res && (res.status === 200 || res.type === 'opaque')) {
      await cache.put(request, res.clone());
      trimCache(cache, TILE_CACHE_MAX);
    }
    return res;
  } catch {
    return Response.error();
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  if (cached) return cached;
  const res = await fetch(request);
  if (res && res.status === 200) cache.put(request, res.clone());
  return res;
}

// Dictionnaire de langue : toujours à jour en ligne, copie en cache hors-ligne.
async function networkFirst(request) {
  const cache = await caches.open(CACHE_NAME);
  try {
    const res = await fetchWithTimeout(request, NAV_TIMEOUT_MS);
    if (res && res.status === 200) cache.put(request, res.clone());
    return res;
  } catch {
    return (await cache.match(request)) || Response.error();
  }
}

async function staleWhileRevalidate(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  const network = fetch(request).then((res) => {
    if (res && res.status === 200) cache.put(request, res.clone());
    return res;
  }).catch(() => cached);
  return cached || network;
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);

  // Téléchargements de l'API (sauvegarde…) : jamais mis en cache comme page de l'application.
  if (request.mode === 'navigate' && !url.pathname.startsWith('/api/')) {
    event.respondWith(navigationHandler(request));
    return;
  }

  if (url.hostname.endsWith('tile.openstreetmap.org')) {
    event.respondWith(tileHandler(request));
    return;
  }

  if (url.origin !== self.location.origin) return;

  // Les données passent par IndexedDB : seules les photos locales (URL versionnée) sont mises en cache.
  if (/^\/api\/(bookings|trips|expenses)\/-?\d+\/(photo|cover|receipt)$/.test(url.pathname) && url.searchParams.has('v')) {
    event.respondWith(cacheFirst(request));
    return;
  }

  // Polices locales : disponibles hors-ligne une fois chargées
  if (url.pathname === '/api/fonts.css') {
    event.respondWith(staleWhileRevalidate(request));
    return;
  }
  if (/^\/api\/fonts\/[a-z]+\/(regular|italic)\.ttf$/.test(url.pathname)) {
    event.respondWith(cacheFirst(request));
    return;
  }

  if (/^\/api\/i18n\/[a-z]{2}\.js$/.test(url.pathname)) {
    event.respondWith(networkFirst(request));
    return;
  }

  if (url.pathname.startsWith('/api/')) return;

  if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.webmanifest') {
    event.respondWith(staleWhileRevalidate(request));
  }
});
