/* Arranque de la app nativa (iPhone y Android). La app trae una copia de la página; con esto usa la última versión
   publicada en GitHub Pages y así los arreglos llegan solos, sin reinstalar. Si no hay conexión, tarda o llega algo
   incompleto, abre con la copia que trae: nunca se queda sin abrir. La sesión no se pierde (el origen es el mismo). */
(async () => {
  const PUBLICADA = "https://rafaob95.github.io/factura-app/";
  const GUIONES = ["supabase.js", "escaner.js", "app.js"];
  const ESPERA = 5000;

  async function bajar() {
    const corte = new AbortController(), reloj = setTimeout(() => corte.abort(), ESPERA);
    try {
      return Object.fromEntries(await Promise.all(["index.html", "estilos.css", ...GUIONES].map(async f => {
        const r = await fetch(PUBLICADA + f, { cache: "no-cache", signal: corte.signal });
        if (!r.ok) throw new Error(f + " " + r.status);
        return [f, await r.text()];
      })));
    } finally { clearTimeout(reloj); }
  }
  // Una publicación a medias o una página de error no debe dejar la app en blanco
  const completa = v => v["index.html"].includes('id="vista"') && v["app.js"].includes("supabase.createClient(")
    && v["app.js"].length > 20000 && v["supabase.js"].length > 20000 && v["estilos.css"].length > 1000;
  const revisar = texto => { new Function(texto); };      // truena aquí si el archivo llegó cortado

  // Como archivo (blob) y no como texto dentro de la página: supabase.js necesita saber de qué archivo viene
  const ejecutar = texto => new Promise((bien, mal) => {
    const s = document.createElement("script"), u = URL.createObjectURL(new Blob([texto], { type: "text/javascript" }));
    s.onload = () => { URL.revokeObjectURL(u); bien(); };
    s.onerror = () => { URL.revokeObjectURL(u); mal(new Error("no corrió")); };
    s.src = u;
    document.head.appendChild(s);
  });
  function copia() {
    for (const f of GUIONES) {
      const s = document.createElement("script");
      s.src = f; s.async = false;
      document.body.appendChild(s);
    }
  }

  let v = null;
  try {
    v = await bajar();
    if (!completa(v)) throw new Error("versión incompleta");
    GUIONES.forEach(f => revisar(v[f]));
    await ejecutar(v["supabase.js"]);                       // antes de tocar la página: si no corre, se usa la copia
    if (!window.supabase?.createClient) throw new Error("supabase.js no cargó");
  } catch (e) { console.warn("[arranque] se usa la copia de la app:", e); v = null; }
  if (!v) return copia();

  const nuevo = new DOMParser().parseFromString(v["index.html"], "text/html");
  nuevo.querySelectorAll("script").forEach(s => s.remove());
  const estilos = document.createElement("style");
  estilos.textContent = v["estilos.css"];
  document.querySelector('link[href="estilos.css"]')?.remove();
  document.head.appendChild(estilos);
  document.body.innerHTML = nuevo.body.innerHTML;
  window.__versionPublicada = true;
  await ejecutar(v["escaner.js"]);
  await ejecutar(v["app.js"]);
})();
