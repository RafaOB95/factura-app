// Guarda la "cáscara" de la app para que abra rápido; los datos siempre vienen de Supabase.
const VERSION = "factura-v31";
const CASCARA = ["./", "index.html", "app.js", "escaner.js", "estilos.css", "supabase.js", "manifest.webmanifest", "icono.svg", "icono-192.png", "icono-512.png"];
// cache: "reload" = siempre del servidor (no de la caché del navegador, que GitHub Pages deja 10 min)
self.addEventListener("install", e => { e.waitUntil(caches.open(VERSION).then(c => c.addAll(CASCARA.map(u => new Request(u, { cache: "reload" }))))); self.skipWaiting(); });
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== VERSION).map(k => caches.delete(k)))));
  self.clients.claim();
});
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin) return;   // Supabase y CDN: siempre a la red
  // Abre al instante con lo guardado y, por detrás, trae la versión nueva para la próxima vez.
  // cache: "no-cache" obliga a revisar con el servidor (GitHub Pages guarda los archivos 10 min en el navegador)
  const red = fetch(e.request, { cache: "no-cache" }).then(r => {
    if (r.ok) { const c = r.clone(); caches.open(VERSION).then(k => k.put(e.request, c)); }
    return r;
  });
  e.respondWith(caches.match(e.request).then(g => g || red).catch(() => red));
  e.waitUntil(red.catch(() => {}));
});

// Avisos al celular: los manda el bot (bot/backend/avisos.py)
self.addEventListener("push", e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { cuerpo: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(d.titulo || "Factura", {
    body: d.cuerpo || "", icon: "icono-192.png", badge: "icono-192.png",
    tag: d.etiqueta || "factura", renotify: true, data: { url: d.url || "./" } }));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "./";
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(ws => {
    const w = ws.find(c => c.url.startsWith(self.registration.scope));
    if (w) return w.navigate(url).then(c => (c || w).focus());
    return self.clients.openWindow(url);
  }));
});
