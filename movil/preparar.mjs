// Copia la app web (la misma que se publica en GitHub Pages) a www/ para empaquetarla en la app nativa.
import { cpSync, mkdirSync, rmSync, readFileSync, writeFileSync } from "node:fs";
const raiz = new URL("../", import.meta.url).pathname;
const www = new URL("./www/", import.meta.url).pathname;
rmSync(www, { recursive: true, force: true });
mkdirSync(www, { recursive: true });
for (const f of ["index.html", "app.js", "escaner.js", "estilos.css", "supabase.js", "manifest.webmanifest",
                 "icono.svg", "icono-192.png", "icono-512.png"]) cpSync(raiz + f, www + f);
// Marca de versión para saber qué web lleva cada compilación
const commit = (() => { try { return readFileSync(raiz + ".git/HEAD", "utf8").trim(); } catch { return "?"; } })();
writeFileSync(www + "version.txt", `${new Date().toISOString()} ${commit}\n`);
console.log("www/ lista");
