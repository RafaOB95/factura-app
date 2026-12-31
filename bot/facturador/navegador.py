"""
De dónde sale el navegador del bot: el Chromium del servidor (siempre, salvo que la receta diga otra cosa) o uno rentado
en Browserless.

Browserless sirve para abrir MÁS navegadores a la vez sin crecer el servidor. No es para entrar a portales que no quieren
bots: aquí se conecta como un navegador normal, sin resolver captchas, sin disfraz («stealth») y sin salir por conexiones
de casas («proxy residencial»). Si un portal bloquea al bot, su ticket va al celular del cliente (ver celular.py).

Se usa en dos casos, y solo si hay `BROWSERLESS_TOKEN`:
- la receta dice `usa_browserless: true`;
- sale una verificación que contesta una persona («no soy un robot», elegir imágenes…) y ella está en la app: el portal se
  vuelve a abrir allá y la contesta en esa pantalla (motor.con_cambio_de_navegador). Pedido del dueño, 31/dic/2026.
  Con el plan gratis (sesiones de 2 minutos) solo entra si la receta ya está completa: con la IA no alcanza. Si el tiempo
  no da para contestar y emitir, la verificación le sale otra vez en el navegador del servidor.
No aplica a la verificación invisible ni a los bloqueos del portal: ahí no hay nada que una persona pueda contestar.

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
# Menos que esto no alcanza ni para ver la verificación
MINIMO_PARA_CONTESTAR = 15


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


def reserva() -> int:
    """Lo que debe quedarle a la sesión para dar el clic de emitir y bajar los archivos."""
    return min(90, max(30, int(_segundos() * 0.3)))


def cambio_listo(con_ia: bool = False) -> bool:
    """¿Se puede pasar una verificación a Browserless? La IA tarda minutos en llenar un portal: pide una sesión larga."""
    return disponible() and _segundos() >= (SEGUNDOS_PARA_EMITIR if con_ia else 100)


def restante(nav) -> float:
    """Segundos que le quedan a la sesión; infinito con el navegador del servidor."""
    return getattr(nav, "_vence", float("inf")) - time.time()


def poner_limite(nav, persona, guardar: int | None = None) -> None:
    """Hasta cuándo puede contestar la persona sin que la sesión se acabe antes de emitir."""
    if persona:
        persona.hasta = time.time() + restante(nav) - (reserva() if guardar is None else guardar)


def se_corto(nav) -> bool:
    return hasattr(nav, "_vence") and (not nav.is_connected() or restante(nav) <= 0)


def corte(nav, res) -> tuple:
    """Para un `except`: si la sesión rentada se cortó ANTES de emitir, cualquier error que haya salido es por eso (y no
    porque el portal rechazara el ticket). Con el navegador del servidor, o ya emitiendo, no atrapa nada."""
    return (Exception,) if res.fase != "emitir" and se_corto(nav) else ()


def _remoto(p):
    try:
        nav = p.chromium.connect(direccion(), timeout=30_000)
        nav._vence = time.time() + _segundos()
        return nav
    except Exception as e:
        raise RuntimeError(f"Browserless no contestó: {sin_llave(e)[:300]}") from None


def abrir(p, receta: dict, *, headless: bool = True, emitir: bool = False, remoto: bool = False):
    """(navegador, contexto). Si Browserless falla al conectar se usa el del servidor: todavía no se ha hecho nada en el
    portal, así que el ticket no tiene por qué esperar."""
    nav = None
    if (remoto and disponible()) or toca_remoto(receta, emitir):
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
