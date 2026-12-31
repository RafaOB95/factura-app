"""
Verificación en vivo: cuando un portal pone una verificación «humana» (hCaptcha, reCAPTCHA, Cloudflare Turnstile,
casillas, rompecabezas, imágenes… de cualquier tipo), el bot NO la resuelve: se pausa con el navegador abierto y
una PERSONA (el operador) ve la pantalla del bot en la app y la usa con toques y teclado. Cuando la página deja de
pedir la verificación, el bot sigue solo.

Este módulo solo detecta la verificación, describe qué controles tienen sentido mostrar y aplica en la página lo
que la persona hizo (clic, texto, teclas, desplazamiento). No contesta nada por su cuenta.
"""
import re

# Marcos (iframes) de servicios de verificación conocidos. No hace falta conocerlos todos: una página que bloquea con
# un texto de verificación también cuenta (ver TEXTO), y la persona ve la pantalla tal cual.
MARCOS = re.compile(r"hcaptcha\.com|google\.com/recaptcha|recaptcha\.net|challenges\.cloudflare\.com|"
                    r"geetest|arkoselabs|funcaptcha|perimeterx|px-cloud|captcha-delivery|datadome|"
                    r"friendlycaptcha|mtcaptcha|keycaptcha|captcha\.aws|awswaf", re.I)
TEXTO = re.compile(r"verifying (that )?you are (not a robot|human)|verify you are human|are you a robot|"
                   r"checking (if the site connection is secure|your browser)|just a moment|"
                   r"comprobando (que eres|si eres) humano|verifica que eres humano|no soy un robot", re.I)
# La insignia «protegido por reCAPTCHA» de la esquina (versión invisible) es solo un aviso: no hay nada que resolver. Si
# Google sí quiere un reto, abre otro marco (bframe) y ese sí se detecta. (Costco, 30/dic/2026)
INSIGNIA = re.compile(r"/anchor\?(.*&)?size=invisible", re.I)
# Campos donde los servicios dejan el resultado cuando la persona ya pasó
RESPUESTAS = ("textarea[name='h-captcha-response']", "textarea[name='g-recaptcha-response']",
              "input[name='cf-turnstile-response']", "input[name='frc-captcha-solution']")
# Botones de «otra imagen / recargar» dentro de los retos (si existen se ofrece «Cambiar»)
CAMBIAR = ("#recaptcha-reload-button", ".refresh.button", "[aria-label*='refresh' i]", "[aria-label*='reload' i]",
           "[title*='recargar' i]", "[title*='otra imagen' i]", "[aria-label*='nueva' i]", "[title*='refresh' i]",
           ".geetest_refresh", "button[class*='refresh' i]")


def _resuelta(page) -> bool:
    for sel in RESPUESTAS:
        try:
            if page.eval_on_selector_all(sel, "els => els.some(e => (e.value || '').length > 20)"):
                return True
        except Exception:
            pass
    return False


def _marcos_visibles(page) -> list:
    """[(frame, caja)] de los marcos de verificación que se ven en pantalla (los ocultos no cuentan)."""
    vis = []
    for f in page.frames:
        if f == page.main_frame or not MARCOS.search(f.url or "") or INSIGNIA.search(f.url or ""):
            continue
        try:
            el = f.frame_element()
            if el.evaluate("e => !!e.closest('.grecaptcha-badge')"):
                continue
            caja = el.bounding_box()
            if caja and caja["width"] > 30 and caja["height"] > 30 and el.is_visible():
                vis.append((f, caja))
        except Exception:
            continue
    return vis


def detectar(page) -> dict | None:
    """None si no hay verificación pendiente; si hay: {tipo, caja, botones}. `caja` en px de la pantalla del bot."""
    if _resuelta(page):
        return None
    marcos = _marcos_visibles(page)
    try:
        texto = page.inner_text("body")[:3000]
    except Exception:
        texto = ""
    if not marcos and not TEXTO.search(texto):
        return None
    vp = page.viewport_size or {"width": 1280, "height": 800}
    if marcos:
        # el más grande es el reto (la casilla de reCAPTCHA/hCaptcha es chica; el reto de imágenes, grande)
        f, caja = max(marcos, key=lambda x: x[1]["width"] * x[1]["height"])
        tipo = re.sub(r"^https?://(www\.)?|/.*$", "", f.url or "")
    else:
        f, caja, tipo = None, {"x": 0, "y": 0, "width": vp["width"], "height": vp["height"]}, "pagina"
    return {"tipo": tipo, "caja": {k: round(v) for k, v in caja.items()},
            "botones": botones(page, [m for m, _ in marcos], caja, vp)}


def botones(page, marcos: list, caja: dict, vp: dict) -> list[str]:
    """Solo los controles que tienen sentido en ESTA pantalla (si el reto no trae «otra imagen», no se ofrece)."""
    b = []
    if any(_hay(m, CAMBIAR) for m in marcos + [page.main_frame]):
        b.append("cambiar")
    if any(_hay(m, ("input[type='text']:visible", "input:not([type]):visible", "textarea:visible:not([name$='-response'])"))
           for m in marcos) or _foco_en_texto(page):
        b.append("teclado")
    if caja["width"] * caja["height"] < 0.2 * vp["width"] * vp["height"]:
        b.append("acercar")
    if caja["y"] < 0 or caja["y"] + caja["height"] > vp["height"] or caja["x"] + caja["width"] > vp["width"]:
        b.append("desplazar")
    return b


def _hay(frame, selectores) -> bool:
    for s in selectores:
        try:
            if frame.query_selector(s):
                return True
        except Exception:
            continue
    return False


def _foco_en_texto(page) -> bool:
    try:
        return bool(page.evaluate("""() => { const e = document.activeElement;
            return !!e && (e.tagName === 'TEXTAREA' || (e.tagName === 'INPUT' && /^(text|search|tel|number|)$/.test(e.type))); }"""))
    except Exception:
        return False


TECLAS = {"Enter", "Backspace", "Tab", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Space"}


def aplicar(page, ev: dict) -> str | None:
    """Hace en la página lo que la persona hizo. Devuelve 'no_se_puede' / 'listo' si terminó la sesión."""
    tipo = ev.get("tipo")
    if tipo == "clic":
        page.mouse.click(float(ev["x"]), float(ev["y"]))
    elif tipo == "arrastrar":   # rompecabezas «desliza la pieza»
        page.mouse.move(float(ev["x"]), float(ev["y"]))
        page.mouse.down()
        for i in range(1, 11):
            page.mouse.move(float(ev["x"]) + (float(ev["x2"]) - float(ev["x"])) * i / 10,
                            float(ev["y"]) + (float(ev["y2"]) - float(ev["y"])) * i / 10)
        page.mouse.up()
    elif tipo == "texto":
        page.keyboard.type(str(ev.get("texto", ""))[:200], delay=40)
    elif tipo == "tecla" and ev.get("tecla") in TECLAS:
        page.keyboard.press(" " if ev["tecla"] == "Space" else ev["tecla"])
    elif tipo == "desplazar":
        page.mouse.wheel(0, max(-1500, min(1500, float(ev.get("dy", 300)))))
    elif tipo == "cambiar":
        for m in [f for f in page.frames if MARCOS.search(f.url or "")] + [page.main_frame]:
            for s in CAMBIAR:
                try:
                    el = m.query_selector(s)
                    if el:
                        el.click()
                        return None
                except Exception:
                    continue
    elif tipo == "recargar":
        page.reload(wait_until="domcontentloaded")
    elif tipo in ("listo", "no_se_puede"):
        return tipo
    return None
