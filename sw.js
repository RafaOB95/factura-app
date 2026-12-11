// Guarda la "cáscara" de la app para que abra rápido; los datos siempre vienen de Supabase.
const VERSION = "factura-v17";
const CASCARA = ["./", "index.html", "app.js", "estilos.css", "supabase.js", "manifest.webmanifest", "icono.svg", "icono-192.png", "icono-512.png"];
self.addEventListener("install", e => { e.waitUntil(caches.open(VERSION).then(c => c.addAll(CASCARA))); self.skipWaiting(); });
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== VERSION).map(k => caches.delete(k)))));
  self.clients.claim();
});
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin) return;   // Supabase y CDN: siempre a la red
  // Red primero (para recibir actualizaciones); si no hay señal, lo guardado
  // cache: "no-cache" obliga a revisar con el servidor (GitHub Pages guarda los archivos 10 min en el navegador)
  e.respondWith(fetch(e.request, { cache: "no-cache" }).then(r => { const c = r.clone(); caches.open(VERSION).then(k => k.put(e.request, c)); return r; })
    .catch(() => caches.match(e.request)));
});
