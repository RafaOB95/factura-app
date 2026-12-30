// Copia la app web (la misma que se publica en GitHub Pages) a www/ para empaquetarla en la app nativa.
import { cpSync, mkdirSync, rmSync, readFileSync, writeFileSync } from "node:fs";
const raiz = new URL("../", import.meta.url).pathname;
const www = new URL("./www/", import.meta.url).pathname;
rmSync(www, { recursive: true, force: true });
mkdirSync(www, { recursive: true });
for (const f of ["index.html", "app.js", "escaner.js", "estilos.css", "supabase.js", "manifest.webmanifest",
                 "icono.svg", "icono-192.png", "icono-512.png"]) cpSync(raiz + f, www + f);
// En la app nativa la página arranca con arranque.js: usa la última versión publicada y, sin conexión, esta copia
cpSync(raiz + "movil/arranque.js", www + "arranque.js");
const html = readFileSync(www + "index.html", "utf8");
const guiones = /<script src="supabase\.js"><\/script>\s*<script src="escaner\.js"><\/script>\s*<script src="app\.js"><\/script>/;
if (!guiones.test(html)) throw new Error("index.html cambió: revisa cómo se cargan los scripts en movil/preparar.mjs");
writeFileSync(www + "index.html", html.replace(guiones, '<script src="arranque.js"></script>'));
// Marca de versión para saber qué web lleva cada compilación
const commit = (() => { try { return readFileSync(raiz + ".git/HEAD", "utf8").trim(); } catch { return "?"; } })();
writeFileSync(www + "version.txt", `${new Date().toISOString()} ${commit}\n`);
console.log("www/ lista");
