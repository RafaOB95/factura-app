"""
De dónde sale el navegador del bot: el Chromium del servidor (siempre, salvo que la receta diga otra cosa) o uno rentado
en Browserless.

Browserless sirve para abrir MÁS navegadores a la vez sin crecer el servidor. No es para entrar a portales que no quieren
bots: aquí se conecta como un navegador normal, sin resolver captchas, sin disfraz («stealth») y sin salir por conexiones
de casas («proxy residencial»). Si un portal bloquea al bot, su ticket va al celular del cliente (ver celular.py).

Está apagado mientras falte `BROWSERLESS_TOKEN` o ninguna receta diga `usa_browserless: true`.

Variables (en /etc/factura.env):
- BROWSERLESS_TOKEN     llave de la cuenta. Nunca va en el repo ni en los mensajes de error.
- BROWSERLESS_SEGUNDOS  lo que dura una sesión en el plan contratado. Gratis: 120 (el valor por omisión).
- BROWSERLESS_HOST      región; por omisión production-sfo.browserless.io.
"""

from __future__ import annotations

import os
import re
import time
from urllib.parse import quote

# Con menos que esto la sesión se puede cortar justo al emitir: la factura quedaría hecha y el bot sin saberlo.
SEGUNDOS_PARA_EMITIR = 300


def _segundos() -> int:
    try:
        return int(os.environ.get("BROWSERLESS_SEGUNDOS") or 120)
    except ValueError:
        return 120


def disponible() -> bool:
    return bool(os.environ.get("BROWSERLESS_TOKEN"))


def direccion() -> str:
    """Conexión con el protocolo de Playwright, no con CDP: por CDP los archivos se quedan en la otra máquina y la
    factura se guardaba VACÍA sin avisar (probado el 31/dic/2026)."""
    host = os.environ.get("BROWSERLESS_HOST") or "production-sfo.browserless.io"
    base = host if "://" in host else f"wss://{host}"
    return f"{base}/chromium/playwright?token={quote(os.environ['BROWSERLESS_TOKEN'], safe='')}&timeout={_segundos() * 1000}"


def sin_llave(texto) -> str:
    """Los errores se guardan en la base y los lee el doctor: la llave no debe ir ahí."""
    t = str(texto)
    llave = os.environ.get("BROWSERLESS_TOKEN")
    for v in {llave, quote(llave, safe="")} if llave else ():
        t = t.replace(v, "***")
    return re.sub(r"(token=)[^&\s\"']+", r"\1***", t)


def toca_remoto(receta: dict, emitir: bool) -> bool:
    if not (receta.get("usa_browserless") and disponible()):
        return False
    return not emitir or _segundos() >= SEGUNDOS_PARA_EMITIR


def _remoto(p):
    try:
        return p.chromium.connect(direccion(), timeout=30_000)
    except Exception as e:
        raise RuntimeError(f"Browserless no contestó: {sin_llave(e)[:300]}") from None


def abrir(p, receta: dict, *, headless: bool = True, emitir: bool = False):
    """(navegador, contexto). Si Browserless falla al conectar se usa el del servidor: todavía no se ha hecho nada en el
    portal, así que el ticket no tiene por qué esperar."""
    nav = None
    if toca_remoto(receta, emitir):
        try:
            nav = _remoto(p)
        except RuntimeError as e:
            print(f"[navegador] {e}; se usa el del servidor", flush=True)
    nav = nav or p.chromium.launch(headless=headless)
    return nav, nav.new_context(accept_downloads=True, locale="es-MX")


def probar(urls: list[str]) -> dict:
    """Abre cada página una vez con el navegador del servidor y otra con Browserless, sin llenar nada. Dice si cargan y
    cuánto tardan."""
    from playwright.sync_api import sync_playwright

    from facturador import celular

    def una(nav, url: str) -> dict:
        ctx = nav.new_context(locale="es-MX")
        inicio = time.time()
        try:
            page = ctx.new_page()
            r = page.goto(url, timeout=30_000, wait_until="domcontentloaded")
            texto = page.inner_text("body")[:4000] if page.query_selector("body") else ""
            fw = celular.firma_antibot(texto, page.title(), r.status if r else None, r.headers if r else None)
            return {"abre": bool(r and r.ok and not fw), "bloqueo": fw, "segundos": round(time.time() - inicio, 1)}
        except Exception as e:
            return {"abre": False, "error": sin_llave(e).splitlines()[0][:160], "segundos": round(time.time() - inicio, 1)}
        finally:
            ctx.close()

    res: dict = {"ok": False, "paginas": {u: {} for u in urls}}
    with sync_playwright() as p:
        for lugar, abre in (("servidor", lambda: p.chromium.launch()), ("browserless", lambda: _remoto(p))):
            try:
                nav = abre()
            except Exception as e:
                res["error"] = sin_llave(e)[:300]
                continue
            try:
                for u in urls:
                    res["paginas"][u][lugar] = una(nav, u)
            finally:
                nav.close()
    res["ok"] = "error" not in res and all(d.get("browserless", {}).get("abre") for d in res["paginas"].values())
    return res
