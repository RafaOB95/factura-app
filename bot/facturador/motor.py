"""
Motor de recetas: ejecuta en un navegador los pasos de una receta YAML para pedir una factura.

No usa IA. Una receta describe, para un proveedor de portal, qué campos llenar,
en qué orden y con qué datos del ticket y del perfil fiscal.

Por seguridad, nada dentro del bloque `emitir` se ejecuta salvo que se pida
explícitamente (emitir=True): una factura emitida no se puede corregir ni cancelar.
"""

from __future__ import annotations

import itertools
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from playwright.sync_api import Page, sync_playwright, TimeoutError as PWTimeout

from facturador import navegador

# --------------------------------------------------------------------------- resultados


class PortalError(Exception):
    """El portal rechazó algo (ticket no encontrado, datos inválidos...)."""


class PortalRechazo(PortalError):
    """El portal lo dijo con su propio mensaje (error_si_texto): es el ticket, no la receta."""


class CaptchaIncorrecto(Exception):
    """El portal dijo que el código de seguridad no coincide: se pide otro (el portal genera una imagen nueva)."""


class CaptchaOtra(CaptchaIncorrecto):
    """El usuario pidió otra imagen y el portal no tiene botón para cambiarla: se vuelve a abrir (no cuenta como fallo)."""


PEDIR_OTRA, PEDIR_AUDIO = "\x00otra", "\x00audio"   # lo que devuelve pedir_captcha cuando el usuario toca un botón

# Botón/enlace para cambiar la imagen o para escucharla, cerca del CAPTCHA
_BUSCAR_CERCA_JS = """([imagen, patron]) => {
  const re = new RegExp(patron, 'i');
  let raiz = document.querySelector(imagen);
  for (let i = 0; raiz && i < 4; i++) raiz = raiz.parentElement;
  raiz = raiz || document.body;
  const txt = e => [e.title, e.alt, e.getAttribute('aria-label'), e.innerText, e.id, e.name, e.getAttribute('onclick'),
                    e.getAttribute('href'), e.getAttribute('src'), e.className].join(' ');
  const el = [...raiz.querySelectorAll('a,button,input[type=image],input[type=button],img,span,i')]
    .find(e => (e.offsetWidth || e.offsetHeight) && re.test(txt(e)) && !e.matches(imagen));
  if (!el) return null;
  el.setAttribute('data-factura-boton', patron.length);
  return '[data-factura-boton="' + patron.length + '"]';
}"""
_PATRON_OTRA = r"actualiz|recarg|refresh|reload|otra imagen|otro c[oó]digo|cambiar|nuev[oa] (imagen|c[oó]digo)|regenera"
_PATRON_AUDIO = r"audio|escuch|sonido|\bo[ií]r\b|speaker|bocina|\.mp3|\.wav"


def separar_nombre(perfil: dict) -> dict:
    """Completa «nombres» y «apellidos» a partir de «nombre» cuando el perfil no los trae (persona física)."""
    if perfil.get("nombres") and perfil.get("apellidos"):
        return perfil
    partes = (perfil.get("nombre") or "").split()
    if len(partes) < 3:
        return perfil
    n = len(partes) - 2
    return {**perfil, "nombres": perfil.get("nombres") or " ".join(partes[:n]),
            "apellidos": perfil.get("apellidos") or " ".join(partes[n:])}


def _llamar_pedir(pedir, png, **kw):
    """Compatibilidad: funciones pedir viejas solo aceptan (png) o (png, aviso)."""
    try:
        return pedir(png, **kw)
    except TypeError:
        return pedir(png, kw.get("aviso")) if kw.get("aviso") else pedir(png)


def _boton_cerca(page: Page, arg: dict, clave: str, patron: str) -> str | None:
    if arg.get(clave):
        return arg[clave]
    try:
        return page.evaluate(_BUSCAR_CERCA_JS, [arg["imagen"], patron])
    except Exception:
        return None


def _hay_audio(page: Page, arg: dict) -> bool:
    try:
        return bool(page.query_selector("audio")) or bool(_boton_cerca(page, arg, "audio", _PATRON_AUDIO))
    except Exception:
        return False


def _refrescar_captcha(page: Page, arg: dict) -> bool:
    """Pide otra imagen al portal: su botón de 'otra imagen' o, si no tiene, recargando la imagen."""
    sel = _boton_cerca(page, arg, "refrescar", _PATRON_OTRA)
    try:
        if sel:
            localizar(page, sel, timeout=3).click()
            return True
        # Muchos portales generan una imagen nueva cada vez que se pide su URL (sin recargar la página)
        return bool(page.eval_on_selector(arg["imagen"], """img => {
            if (!img.src || img.src.startsWith('data:')) return false;
            const u = new URL(img.src, location.href); u.searchParams.set('_r', Date.now()); img.src = u.href; return true; }"""))
    except Exception:
        return False


def _bajar_audio(page: Page, arg: dict) -> bytes | None:
    """Baja el audio del CAPTCHA (con la misma sesión del navegador) para que la persona lo escuche en la app."""
    try:
        url = page.evaluate("""() => { const a = document.querySelector('audio');
            return a ? (a.currentSrc || a.src || (a.querySelector('source') || {}).src || null) : null; }""")
        if not url:
            sel = _boton_cerca(page, arg, "audio", _PATRON_AUDIO)
            if not sel:
                return None
            href = page.eval_on_selector(sel, "e => e.getAttribute('href') || ''")
            if href and re.search(r"\.(mp3|wav|ogg)|audio|sonido", href, re.I) and not href.startswith("javascript"):
                url = page.evaluate("h => new URL(h, location.href).href", href)
            else:
                # El botón reproduce el audio con JS: se captura la respuesta de audio que pide al servidor
                with page.expect_response(lambda r: "audio" in (r.headers.get("content-type") or ""), timeout=10_000) as rr:
                    localizar(page, sel, timeout=3).click()
                return rr.value.body() or None
        r = page.request.get(url)
        return r.body() if r.ok else None
    except Exception:
        return None


# "El código de seguridad es incorrecto", "Captcha inválido", "Los caracteres no coinciden con la imagen"...
CAPTCHA_MALO = re.compile(
    r"(c[oó]digo|captcha|caracteres|texto de la imagen|verificaci[oó]n|seguridad)[^.\n]{0,60}"
    r"(incorrect|inv[aá]lid|no coincide|err[oó]ne|no es v[aá]lid|no corresponde)"
    r"|(incorrect|inv[aá]lid|err[oó]ne)[oa]?s?[^.\n]{0,30}(c[oó]digo|captcha)", re.I)


def escuchar_dialogos(page: Page, ctx: dict) -> None:
    """Las ventanas emergentes (alert) del portal se guardan para leerlas: ahí suelen venir los errores.
    Se cierran como antes (dismiss): nunca se acepta un 'confirm' por accidente."""
    ctx.setdefault("_dialogos", [])
    page._dialogos_factura = ctx["_dialogos"]   # texto_pagina también los ve (error_si_texto, etc.)

    def al_dialogo(d):
        page._dialogos_factura.append(d.message or "")
        try:
            d.dismiss()
        except Exception:
            pass
    page.on("dialog", al_dialogo)


def revisar_captcha(page: Page, ctx: dict) -> None:
    """Después de enviar un código: si el portal (página o ventana emergente) dice que no coincide, se avisa."""
    if not ctx.get("_captcha_enviado"):
        return
    try:   # la ventana emergente de "código incorrecto" puede llegar unos milisegundos después del clic
        page.wait_for_timeout(400)
    except Exception:
        pass
    textos = list(getattr(page, "_dialogos_factura", None) or [])
    try:
        textos.append(page.evaluate("() => (document.body && document.body.innerText) || ''"))
    except Exception:
        pass
    for t in textos:
        m = CAPTCHA_MALO.search(t)
        if m:
            ctx["_captcha_enviado"] = False
            if hasattr(page, "_dialogos_factura"):
                page._dialogos_factura.clear()
            raise CaptchaIncorrecto(m.group(0))


class YaFacturado(Exception):
    """El portal ya tiene la factura de este ticket: se bajan sus archivos (y se validan) en vez de emitir otra."""


class DatosNoCoinciden(Exception):
    """Lo que el portal va a facturar no coincide con el cliente o el ticket: no se emite."""


class RequiereUsuario(Exception):
    """El portal pide algo que solo una persona puede hacer (CAPTCHA, verificación)."""


class CambiarNavegador(Exception):
    """Salió una verificación y se puede contestar en el otro navegador (ver con_cambio_de_navegador). Nunca después de
    empezar a emitir."""


class SesionAgotada(Exception):
    """El navegador rentado se cortó, o ya no le alcanza el tiempo para emitir. Todavía no se emite nada."""


class RecetaIncompleta(Exception):
    """La receta llegó a un paso que todavía no conocemos."""


class NoEmitida(Exception):
    """Ya en 'emitir', el portal dijo con su propio mensaje que NO generó la factura: se puede reintentar solo."""


@dataclass
class Resultado:
    estado: str                      # simulado | emitido | requiere_usuario | rechazado | incompleta | error
    receta: str
    mensaje: str = ""
    fase: str = "preparar"           # preparar | emitir  (si falló en 'emitir', NO reintentar solo)
    archivos: list[str] = field(default_factory=list)
    datos: dict[str, str] = field(default_factory=dict)   # lo que se leyó del portal (folio, totales...)
    bitacora: list[str] = field(default_factory=list)
    captura: str | None = None


# --------------------------------------------------------------------------- valores

def _partes_nombre(v) -> tuple[str, str, str]:
    """'RAFAEL ORIHUELA GARCIA' → (nombre, primer apellido, segundo apellido). Para portales que piden el nombre
    de persona física en tres campos (Proscai, verificado 2026-12-24). Con 2 palabras: nombre y primer apellido."""
    p = str(v).split()
    if len(p) >= 3:
        return " ".join(p[:-2]), p[-2], p[-1]
    return (p[0] if p else ""), (p[1] if len(p) > 1 else ""), ""


FILTROS = {
    "nombre_pila": lambda v: _partes_nombre(v)[0],
    "apellido1": lambda v: _partes_nombre(v)[1],
    "apellido2": lambda v: _partes_nombre(v)[2],
    "sin_diagonal": lambda v: str(v).replace("/", ""),
    "sin_espacios": lambda v: re.sub(r"\s+", "", str(v)),
    "sin_guiones": lambda v: str(v).replace("-", ""),
    "mayus": lambda v: str(v).upper(),
    "ruta": lambda v: re.sub(r"^https?://[^/]+/?", "", str(v)).strip("/"),   # https://x.com/a/b/ → a/b
    "monto2": lambda v: f"{float(v):.2f}",
    "pesos": lambda v: f"${float(v):,.2f}",                           # campos con máscara: 1234.5 → $1,234.50
    "entero_si_cabe": lambda v: (str(int(float(v))) if float(v).is_integer() else f"{float(v):.2f}"),
    "fecha_dmy": lambda v: datetime.strptime(str(v), "%Y-%m-%d").strftime("%d/%m/%Y"),
    "fecha_ymd_diagonal": lambda v: datetime.strptime(str(v), "%Y-%m-%d").strftime("%Y/%m/%d"),
    "fecha_iso": lambda v: str(v),
    "dia": lambda v: str(datetime.strptime(str(v), "%Y-%m-%d").day),   # para calendarios: "10"
    "sin_ceros": lambda v: str(v).lstrip("0") or "0",                  # folio 000000031019 → 31019
    # Deprisa (14/dic): el "Recibo 52237" impreso en el ticket es el campo "Recibo" del portal; solo viene en el texto
    "recibo_texto": lambda v: (re.search(r"Recibo\s*[:#]?\s*(\d{3,})", str(v), re.I) or [None, ""])[1],
    "sin_parentesis": lambda v: re.sub(r"\s*\([^)]*\)", "", str(v)).strip(),   # La Mexicana (Espacia) → La Mexicana
    "ultimos7": lambda v: re.sub(r"\D", "", str(v))[-7:],
    # Parco (19/dic): el portal pide los últimos 8 caracteres del número de boleto, que es un UUID (hexadecimal);
    # el OCR lee «1» como «l» y «0» como «O», así que se normaliza a hex antes de cortar.
    "ultimos8_hex": lambda v: re.sub(r"[^0-9a-z]", "", str(v).lower())[-8:].translate(
        str.maketrans({"o": "0", "l": "1", "i": "1"})),
    # Hora de compra (HH:MM:SS) del texto del ticket: "Fecha de Compra:11/12/2026 13:06:02" (eGas pide la hora)
    "hora_compra": lambda v: _hora_compra(v),
    # Nombre del estacionamiento impreso tras "ESTACIONAMIENTO" (SET GG1: "PALMASUNO"), en mayúsculas y sin espacios
    "hora_cobro": lambda v: _hora_cobro(v),
    "estacionamiento_nombre": lambda v: _estacionamiento_nombre(v),
    "rfc_base": lambda v: str(v)[:-3],      # Chedraui pide el RFC en dos campos
    "homoclave": lambda v: str(v)[-3:],
    # Para portales que muestran la descripción en vez de la clave del SAT
    "forma_pago_texto": lambda v: {"01": "Efectivo", "02": "Cheque", "03": "Transferencia",
                                   "04": "Tarjeta de crédito", "05": "Monedero electrónico",
                                   "28": "Tarjeta de débito"}.get(str(v), str(v)),
    "regimen_nombre": lambda v: REGIMENES.get(str(v), str(v)),
    "uso_nombre": lambda v: USOS_CFDI.get(str(v), str(v)),
}

def _hora_cobro(texto) -> str:
    # "Fecha: 14/12/202619:35:56(-6)" (hora del cobro, HH:MM; el OCR pega la fecha con la hora)
    m = re.search(r"Fecha\s*:\s*\d{1,2}/\d{1,2}/\d{4}\s*(\d{2}):(\d{2})", str(texto), re.I)
    if not m:
        raise RecetaIncompleta("falta la hora del cobro en el ticket")
    return f"{m.group(1)}:{m.group(2)}"


def _estacionamiento_nombre(texto) -> str:
    m = re.search(r"ESTACIONAMIENTOS?[ \t]+([^\n]+)", str(texto), re.I)
    nombre = re.sub(r"[^A-Z0-9]", "", m.group(1).upper()) if m else ""
    if not nombre:
        raise RecetaIncompleta("falta el nombre del estacionamiento en el ticket")
    return nombre


def _hora_compra(texto) -> str:
    t = str(texto)
    # El OCR a veces pega palabras y números ("Fecha deCompra:11/12/202613:06:02"): se busca la hora tras la fecha
    m = (re.search(r"compra\D{0,5}\d{1,2}/\d{1,2}/\d{4}\s*(\d{1,2}:\d{2}:\d{2})", t, re.I)
         or re.search(r"\b(\d{1,2}:\d{2}:\d{2})\b", t))
    if not m:
        raise RecetaIncompleta("falta la hora de compra en el ticket")
    h, mi, s = m.group(1).split(":")
    return f"{int(h):02d}:{mi}:{s}"


REGIMENES = {
    "601": "General de Ley Personas Morales", "603": "Personas Morales con Fines no Lucrativos",
    "605": "Sueldos y Salarios", "606": "Arrendamiento", "608": "Demás ingresos",
    "612": "Actividades Empresariales y Profesionales", "616": "Sin obligaciones fiscales",
    "621": "Incorporación Fiscal", "625": "Plataformas Tecnológicas", "626": "Simplificado de Confianza",
    "607": "Enajenación o Adquisición de Bienes", "610": "Residentes en el Extranjero sin Establecimiento Permanente",
    "611": "Ingresos por Dividendos", "614": "Ingresos por intereses", "615": "Ingresos por obtención de premios",
    "622": "Actividades Agrícolas, Ganaderas, Silvícolas y Pesqueras", "624": "Coordinados",
}
USOS_CFDI = {"G01": "Adquisición de mercancías", "G03": "Gastos en general", "S01": "Sin efectos fiscales",
             "D01": "Honorarios médicos"}

PLANTILLA = re.compile(r"\{\s*([A-Za-z_][\w]*(?:\.[\w]+)*(?:\s*\|\s*\w+)*)\s*\}")


def resolver(valor: Any, contexto: dict) -> str:
    """Convierte '{ticket.folio|sin_diagonal}' en el valor real. Falla si falta un dato.
    '{{' y '}}' son llaves literales (para código JS dentro de la receta)."""
    if not isinstance(valor, str):
        return valor
    if "{{" in valor or "}}" in valor:
        partes = valor.replace("{{", "\x00").replace("}}", "\x01")
        return resolver(partes, contexto).replace("\x00", "{").replace("\x01", "}")

    def sustituir(m: re.Match) -> str:
        ruta, *filtros = [p.strip() for p in m.group(1).split("|")]
        actual: Any = contexto
        for parte in ruta.split("."):
            if not isinstance(actual, dict) or actual.get(parte) in (None, ""):
                raise RecetaIncompleta(f"falta el dato '{ruta}'")
            actual = actual[parte]
        for f in filtros:
            actual = FILTROS[f](actual)
        return str(actual)

    return PLANTILLA.sub(sustituir, valor)


# --------------------------------------------------------------------------- selectores


def localizar(page: Page, selector: str, timeout: float = 10):
    """
    Selectores legibles en las recetas:
      label=Uso CFDI        campo por su etiqueta
      name=rfc              atributo name
      texto=Buscar          botón, enlace o elemento con ese texto
      placeholder=RFC       por placeholder
      cualquier otra cosa   selector CSS
    Devuelve el primer elemento visible.
    """
    tipo, _, valor = selector.partition("=") if "=" in selector.split()[0] else ("css", "", selector)
    if tipo == "label":
        loc = page.get_by_label(valor, exact=False)
    elif tipo == "name":
        loc = page.locator(f'[name="{valor}"]')
    elif tipo == "texto":
        # Primero lo que tiene EXACTAMENTE ese texto (un botón «Siguiente»), y solo después lo que lo contiene.
        # 2026-12-13, Cinemex: «texto=Siguiente» tocaba el párrafo «Verifique que los siguientes datos…» (va antes
        # en la página) en vez del botón, y la factura nunca se emitía.
        loc = [page.get_by_role("button", name=valor, exact=True), page.get_by_role("link", name=valor, exact=True),
               page.get_by_text(valor, exact=True), page.get_by_text(valor, exact=False)]
    elif tipo == "placeholder":
        loc = page.get_by_placeholder(valor)
    else:
        loc = page.locator(selector)

    candidatos = loc if isinstance(loc, list) else [loc]
    limite = time.time() + timeout
    while time.time() < limite:
        for loc in candidatos:
            for i in range(loc.count()):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        return el
                except Exception:
                    pass
        time.sleep(0.25)
    raise RecetaIncompleta(f"no encontré '{selector}' en la página")


def texto_pagina(page: Page) -> str:
    try:
        t = page.inner_text("body")
    except Exception:
        t = ""
    dialogos = getattr(page, "_dialogos_factura", None)
    return t + ("\n" + "\n".join(dialogos) if dialogos else "")


# --------------------------------------------------------------------------- pasos


def revisar_vivo(page, ctx: dict) -> None:
    """Verificación humana de cualquier tipo (hCaptcha, reCAPTCHA, Turnstile, rompecabezas…): la resuelve una
    persona viendo la pantalla del bot en la app (ctx['_vivo']). El bot nunca la contesta."""
    f = ctx.get("_vivo")
    if not f:
        return
    from . import vivo
    info = vivo.detectar(page)
    if not info:
        return
    if ctx.get("_cambiar_navegador") and info["tipo"] != "pagina":
        raise CambiarNavegador(info["tipo"])
    # La sesión rentada es corta. Ya emitiendo NUNCA se vuelve a empezar: serían dos facturas
    hasta, puede_empezar = getattr(f, "hasta", float("inf")), not ctx.get("_emitiendo")
    if puede_empezar and hasta - time.time() < navegador.MINIMO_PARA_CONTESTAR:
        raise SesionAgotada("no alcanza el tiempo para contestar")
    if not f(page, info):
        if puede_empezar and time.time() >= hasta:
            raise SesionAgotada("no alcanzó el tiempo para contestar")
        raise RequiereUsuario("el portal pide una verificación de seguridad; la resuelve una persona")
    page.wait_for_timeout(1500)


def con_cambio_de_navegador(correr, persona):
    """Corre con el navegador del servidor y, si sale una verificación para una persona, vuelve a empezar en Browserless
    para que la conteste ahí. Si Browserless se corta antes de emitir, termina en el del servidor.
    `persona.cambio`: None (no aplica), "si_sale" (al aparecer) o "ya" (desde el principio). Ver worker.vivo_factory."""
    while cambio := getattr(persona, "cambio", None):
        if cambio == "ya":
            persona.al_remoto()
        try:
            return correr(remoto=cambio == "ya", cambiar=cambio == "si_sale")
        except CambiarNavegador:
            persona.cambio = "ya"
        except SesionAgotada:
            persona.cambio = None
    return correr(remoto=False, cambiar=False)


def antes_de_emitir_en(nav, ctx: dict) -> None:
    """Punto de no retorno: de aquí en adelante ya no se cambia de navegador, y la sesión debe alcanzar para terminar."""
    ctx["_cambiar_navegador"] = False
    if navegador.restante(nav) < navegador.reserva():
        raise SesionAgotada("no alcanza el tiempo para emitir")
    ctx["_emitiendo"] = True
    navegador.poner_limite(nav, ctx.get("_vivo"), guardar=10)


def ejecutar_paso(page: Page, paso: dict, ctx: dict, res: Resultado, salida: Path) -> None:
    res.datos["ultimo_paso"] = {k: v for k, v in paso.items()}
    paso = dict(paso)
    condicion = paso.pop("si", None)   # p. ej. si: perfil.correo → el paso solo corre si hay correo
    opcional = paso.pop("opcional", False)   # p. ej. un aviso que a veces aparece y a veces no
    si_texto = paso.pop("si_texto", None)    # el paso corre solo si la página muestra ese texto
    if condicion:
        try:
            resolver("{" + condicion + "}", ctx)
        except RecetaIncompleta:
            res.bitacora.append(f"omitido (sin {condicion})")
            return
    if si_texto and not re.search(si_texto, texto_pagina(page), re.I):
        res.bitacora.append(f"omitido (la página no dice '{si_texto}')")
        return
    if opcional:
        try:
            _ejecutar_accion(page, paso, ctx, res, salida, espera=3)
        except RecetaIncompleta as e:
            res.bitacora.append(f"omitido (opcional: {e})")
        except PWTimeout:
            res.bitacora.append("omitido (opcional: el elemento no respondió a tiempo)")
        return
    _ejecutar_accion(page, paso, ctx, res, salida)
    revisar_captcha(page, ctx)
    revisar_vivo(page, ctx)
    if "ticket.folio" in str(paso):
        ctx.setdefault("_capturados", set()).add("folio")
    for campo in ("rfc", "nombre", "cp"):
        if f"perfil.{campo}" in str(paso):
            # Lo escribimos (o confirmamos) nosotros desde el perfil y el portal siguió adelante: cuenta para el
            # candado aunque la pantalla final no lo repita
            ctx.setdefault("_capturados", set()).add(campo)
            if campo == "rfc":
                ctx["_rfc_capturado"] = True


# --------------------------------------------------------------------------- preguntar al usuario

# Describe un campo del formulario para mostrárselo al usuario: su etiqueta y, si es lista, las opciones del portal
DESCRIBIR_CAMPO_JS = """el => {
  const limpio = s => (s || '').replace(/\\s+/g, ' ').replace(/[*:]+\\s*$/, '').trim();
  let etiqueta = '';
  if (el.id) { const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l) etiqueta = l.innerText; }
  if (!etiqueta) etiqueta = el.getAttribute('aria-label') || el.placeholder || el.title || '';
  if (!etiqueta) { const td = el.closest('td'); const prev = td && td.previousElementSibling; if (prev) etiqueta = prev.innerText; }
  if (!etiqueta) { const l = el.closest('label'); if (l) etiqueta = l.innerText; }
  if (!etiqueta) { let p = el.previousElementSibling; while (p && !limpio(p.innerText)) p = p.previousElementSibling; if (p) etiqueta = p.innerText; }
  etiqueta = limpio(etiqueta) || el.name || el.id || 'Dato';
  const opciones = el.tagName === 'SELECT'
    ? [...el.options].filter(o => o.text.trim() && !/^\\s*-*\\s*(selecciona|elige|seleccione)/i.test(o.text))
        .map(o => [o.value, o.text.trim()])
    : null;
  return {etiqueta: etiqueta.slice(0, 80), opciones, valor: el.value || ''};
}"""

# Campos vacíos y visibles cerca de un ancla (el bloque de formulario donde está), con un selector estable para cada uno
VACIOS_JS = """([ancla]) => {
  const campo = e => e.matches('input:not([type]),input[type=text],input[type=number],input[type=tel],input[type=email],textarea,select');
  const visible = e => !!(e.offsetWidth || e.offsetHeight) && !e.disabled && !e.readOnly;
  const vacio = e => e.tagName === 'SELECT' ? (!e.value || /^(-1|0)$/.test(e.value)) : !e.value.trim();
  let raiz = document.body;
  const a = ancla && document.querySelector(ancla);
  if (a) { raiz = a; while (raiz.parentElement && raiz.querySelectorAll('input,select,textarea').length < 4) raiz = raiz.parentElement; }
  const sel = e => e.id ? '#' + CSS.escape(e.id) : (e.name ? e.tagName.toLowerCase() + '[name="' + e.name + '"]' : null);
  return [...raiz.querySelectorAll('input,select,textarea')]
    .filter(e => campo(e) && visible(e) && vacio(e) && e.type !== 'email' && !/captcha|codigo|c[oó]digo|buscar|search|mail|correo/i.test((e.id || '') + (e.name || '')))
    .map(sel).filter(Boolean);
}"""


# Etiquetas de portal → dato del perfil del cliente (se pregunta una vez y sirve en cualquier portal)
CLAVES_PERFIL = [
    ("num_int", r"(n[uú]m|no\b|n[uú]mero|#).*int|^int(erior)?\b"),
    ("num_ext", r"(n[uú]m|no\b|n[uú]mero|#).*ext|^ext(erior)?\b"),
    ("cp", r"c[oó]digo postal|^c\.?\s?p\.?$"),
    ("colonia", r"colonia|asentamiento"),
    ("municipio", r"municipio|alcald|delegaci"),
    ("estado", r"^estado|entidad federativa|^entidad"),
    ("ciudad", r"ciudad|poblaci[oó]n|localidad"),
    ("pais", r"pa[ií]s"),
    ("telefono", r"tel[eé]fono|celular|m[oó]vil"),
    ("calle", r"calle|vialidad"),
]


# --------------------------------------------------------------------------- revisar antes de emitir

# Texto visible + lo escrito en los campos + la opción elegida en cada lista: lo que el portal va a facturar
LEER_FORMULARIO_JS = """() => {
  const partes = [document.body.innerText || ''];
  for (const e of document.querySelectorAll('input,select,textarea')) {
    if (e.type === 'hidden' || e.type === 'password' || !(e.offsetWidth || e.offsetHeight)) continue;
    if (e.tagName === 'SELECT') { const o = e.options[e.selectedIndex]; if (o) partes.push(o.text + ' ' + o.value); }
    else if (e.value) partes.push(e.value);
  }
  return partes.join('\\n');
}"""


def _norm(s) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9]+", " ", s).strip()


def _num(v) -> float | None:
    try:
        return float(str(v).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def totales_aceptables(ticket: dict) -> list[float]:
    """Importes que el portal puede mostrar como «total» de este ticket. El total pagado y, si el ticket trae
    propina y total = subtotal + propina (cuadra al centavo), el subtotal: la propina no se factura.
    El Bajío (30/dic/2026): el portal muestra TOTAL $855.00 (subtotal, IVA incluido) y el ticket pagó 940.50."""
    t = _num((ticket or {}).get("total"))
    if t is None:
        return []
    out = [t]
    s, p = _num((ticket or {}).get("subtotal")), _num((ticket or {}).get("propina"))
    if s and p and 0 < s < t and abs(s + p - t) < 0.015:
        out.append(s)
    return out


def formas_importe(v: float) -> set[str]:
    f = {f"{v:.2f}", f"{v:,.2f}", f"{v:.2f}".replace(".", ","),
         f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")}
    if float(v).is_integer():
        f.add(str(int(v)))
    return f


def revisar_confirmacion(texto: str, perfil: dict, ticket: dict) -> tuple[list[str], list[str]]:
    """
    Compara lo que muestra el portal justo antes de emitir con el perfil del cliente y el ticket.
    Devuelve (problemas, faltan): problemas = el portal muestra OTRO valor (nunca se emite);
    faltan = no se ve el dato (en un portal aún no verificado tampoco se emite).
    """
    problemas, faltan = [], []
    t = texto.replace("\u00a0", " ")
    tn = _norm(t)
    rfc = (perfil.get("rfc") or "").upper()
    compacto = re.sub(r"[\s\-_.]+", "", t.upper())
    # Algunos portales lo piden en dos campos (10 caracteres + homoclave): cuenta si se ven las dos partes
    partido = len(rfc) >= 12 and rfc[:-3] in compacto and re.search(rf"(^|[^A-Z0-9]){re.escape(rfc[-3:])}($|[^A-Z0-9])", t.upper())
    if rfc and rfc not in compacto and not partido:
        faltan.append("RFC")
    total = ticket.get("total")
    if total not in (None, ""):
        formas = set().union(*(formas_importe(v) for v in totales_aceptables(ticket)))
        if not any(f in t for f in formas):
            faltan.append("total")
    cp = perfil.get("cp")
    if cp:
        # Los CP del emisor (sucursal / lugar de expedición / domicilio del aviso de privacidad) no son del cliente
        otros = set()
        for m in re.finditer(r"(?:c\.\s?p\.?|c[oó]digo\s+postal|domicilio\s+fiscal)[^0-9\n]{0,25}(\d{5})\b", t, re.I):
            antes = t[max(0, m.start() - 120):m.start()]
            if re.search(r"sucursal|expedici|emisor|tienda|domicilio\s+ubicado|con\s+domicilio|aviso\s+de\s+privacidad",
                         antes, re.I):
                continue
            otros.add(m.group(1))
        if otros and cp not in otros and not re.search(rf"\b{cp}\b", t):
            problemas.append(f"código postal {', '.join(sorted(otros))} (el tuyo es {cp})")
    reg = str(perfil.get("regimen") or "")
    if reg:
        otros = set(re.findall(r"r[eé]gimen[^0-9\n]{0,60}\b(6\d\d)\b", t, re.I))
        if otros and reg not in otros and not re.search(rf"\b{reg}\b", t):
            problemas.append(f"régimen {', '.join(sorted(otros))} (el tuyo es {reg})")
    uso = (perfil.get("uso_cfdi") or "").upper()
    if uso:
        otros = {m.upper() for m in re.findall(r"uso\s+(?:de\s+)?(?:l\s+)?cfdi[^A-Z0-9\n]{0,20}\b([GDI]\d\d|CP01|S01|CN01)\b", t, re.I)}
        if otros and uso not in otros and not re.search(rf"\b{uso}\b", t, re.I):
            problemas.append(f"uso de CFDI {', '.join(sorted(otros))} (se pidió {uso})")
    nombre = _norm(perfil.get("nombre"))
    if nombre and nombre not in tn:
        faltan.append("nombre")
    return problemas, faltan


def verificar_antes_de_emitir(page: Page, ctx: dict, res: Resultado) -> None:
    """Candado automático antes del clic que genera la factura (todas las recetas y el agente)."""
    try:
        texto = page.evaluate(LEER_FORMULARIO_JS)
    except Exception:
        texto = texto_pagina(page)
    problemas, faltan = revisar_confirmacion(texto, ctx.get("perfil") or {}, ctx.get("ticket") or {})
    res.datos["revision_previa"] = {"problemas": problemas, "faltan": faltan}
    if problemas:
        raise DatosNoCoinciden("el portal iba a facturar con datos distintos a los tuyos: " + "; ".join(problemas)
                               + ". No emitimos nada.")
    # Portal no verificado: el nombre también es crítico (CFDI 4.0 exige el nombre exacto del SAT y hay portales
    # que precargan el de OTRA persona para el mismo RFC: lo vimos en San Pablo el 10/dic)
    criticos = [f for f in faltan if f in ("RFC", "total", "nombre")]
    if "RFC" in criticos and ctx.get("_rfc_capturado"):
        # Hay portales que no repiten el RFC en la pantalla final (Chedraui lo pide al inicio en dos campos)
        criticos.remove("RFC")
        res.bitacora.append("el RFC no se repite en la pantalla final; se capturó desde el perfil al inicio")
    if "nombre" in criticos and "nombre" in ctx.get("_capturados", ()):
        # Palacio de Hierro: el nombre se captura en una pantalla anterior y la final solo lista productos
        criticos.remove("nombre")
        res.bitacora.append("el nombre no se repite en la pantalla final; se capturó desde el perfil antes")
    if "nombre" in criticos and ctx.get("_nombre_por_rfc") and ctx.get("_rfc_capturado"):
        # Deprisa (verificado 14/dic): el portal nunca muestra ni pide el nombre; lo toma del RFC que escribimos
        criticos.remove("nombre")
        res.bitacora.append("el portal no muestra el nombre; lo resuelve por el RFC capturado desde el perfil")
    if "total" in criticos and ctx.get("_total_por_ticket") and "folio" in ctx.get("_capturados", ()):
        # Interfactura/Alsea (19/dic/2026): el formulario final nunca muestra el total; el portal ya aceptó el
        # folio+tienda+fecha del ticket que capturamos, y con eso identifica la venta
        criticos.remove("total")
        res.bitacora.append("el portal no muestra el total; el ticket se identificó por el folio capturado")
    if "total" in criticos and ctx.get("_total_no_se_muestra") and ctx.get("_rfc_capturado"):
        # Interfactura/Alsea (19/dic/2026): la pantalla del formulario nunca muestra importes; el ticket se
        # identifica por folio+tienda+fecha y el portal ya lo aceptó (si no, error_si_texto habría parado antes)
        criticos.remove("total")
        res.bitacora.append("el portal no muestra el total; el ticket ya fue localizado por folio, tienda y fecha")
    if criticos and not ctx.get("_verificado"):
        # Portal nuevo o en revisión: sin ver RFC y total no se arriesga una factura
        raise DatosNoCoinciden(f"no pudimos confirmar en el portal: {', '.join(criticos)}. No emitimos nada; lo revisamos.")
    if faltan:
        res.bitacora.append(f"antes de emitir no se vio: {', '.join(faltan)}")


def clave_perfil(etiqueta: str) -> str | None:
    e = (etiqueta or "").strip().lower()
    return next((k for k, pat in CLAVES_PERFIL if re.search(pat, e)), None)


def preguntar_campos(page: Page, selectores: list[str], ctx: dict, res: Resultado, motivo: str,
                     opciones_extra: dict | None = None) -> None:
    """
    Pide al usuario los valores de estos campos (texto o, si es lista, una de las opciones del portal) y los llena.
    Usa primero las respuestas que el usuario ya dio para este ticket. Sin quien responda, se detiene.
    """
    previas = ctx.setdefault("_respuestas", {})
    perfil = ctx.get("perfil") or {}
    campos = []
    for sel in selectores:
        d = localizar(page, sel).evaluate(DESCRIBIR_CAMPO_JS)
        if opciones_extra and sel in opciones_extra:
            d["opciones"] = opciones_extra[sel]
        d["sel"], d["clave"] = sel, clave_perfil(d["etiqueta"])
        # Lo que el cliente ya nos dio en otro portal (o en su perfil) se usa sin volver a preguntar
        guardado = perfil.get(d["clave"]) if d["clave"] else None
        if guardado not in (None, "") and previas.get(sel) is None:
            if d["opciones"]:
                elegida = elegir_opcion(d["opciones"], str(guardado))
                if elegida is not None:
                    previas[sel] = elegida
            else:
                previas[sel] = str(guardado)
        if previas.get(sel) not in (None, ""):
            d["valor"] = previas[sel]
        campos.append(d)

    def valida(c):   # ya respondido (vacío cuenta: el usuario lo dejó en blanco a propósito)
        v = previas.get(c["sel"])
        return v is not None and (v == "" or not c["opciones"] or any(str(v) == o[0] for o in c["opciones"]))

    pendientes = [c for c in campos if not valida(c)]
    respuesta = {c["sel"]: previas[c["sel"]] for c in campos if valida(c)}
    if not pendientes:
        res.bitacora.append(f"uso datos que el usuario ya dio: {', '.join(c['etiqueta'] for c in campos)}")
    else:
        preguntar = ctx.get("_preguntar")
        nombres = ", ".join(c["etiqueta"] for c in pendientes)
        if not preguntar:
            raise RequiereUsuario(f"{motivo}: {nombres}")
        try:
            png = page.screenshot(full_page=False)
        except Exception:
            png = None
        nuevas = preguntar(motivo, pendientes, png)
        if not nuevas:
            raise RequiereUsuario(f"{motivo}: {nombres}")
        respuesta.update(nuevas)
        previas.update(respuesta)

    # Guardar en el perfil del cliente lo que sirve para otros portales (en listas, el TEXTO de la opción)
    guardar, extra = ctx.get("_guardar_perfil"), {}
    for c in campos:
        v = str(respuesta.get(c["sel"]) or "").strip()
        if c["clave"] and v and (ctx.get("perfil") or {}).get(c["clave"]) in (None, ""):
            extra[c["clave"]] = next((o[1] for o in c["opciones"] if o[0] == v), v) if c["opciones"] else v
    if guardar and extra:
        guardar(extra)

    for c in campos:
        v = str(respuesta.get(c["sel"]) or "").strip()
        if not v:
            continue        # el usuario lo dejó vacío (p. ej. número interior); si era obligatorio, el portal lo dirá
        el = localizar(page, c["sel"])
        if c["opciones"] is not None:
            el.select_option(v)
        else:
            el.fill(v)
        el.dispatch_event("change")
    res.bitacora.append(f"datos del usuario: {', '.join(c['etiqueta'] for c in campos)}")


def _reto_recaptcha_visible(page) -> bool:
    """¿Hay un reto de imágenes de reCAPTCHA abierto (iframe bframe)? Nunca lanza."""
    try:
        marcos = page.locator('iframe[src*="recaptcha"][src*="bframe"]')
        return any(marcos.nth(i).is_visible() for i in range(marcos.count()))
    except Exception:
        return False


def _js_seguro(page: Page, codigo: str):
    """
    Evalúa una condición JS; si la página está a media recarga (postback: el body todavía no existe,
    el contexto se destruyó) cuenta como 'todavía no' en vez de tumbar la receta.
    """
    envuelto = f"() => {{ try {{ return ({codigo}); }} catch (e) {{ return false; }} }}"
    try:
        return page.evaluate(envuelto)
    except Exception as e:
        if "context was destroyed" in str(e) or "navigat" in str(e).lower() or "Target closed" in str(e):
            return False
        raise


DESCRIBIR_CLIC_JS = """el => {
  const t = (el.innerText || el.value || '').trim().replace(/\\s+/g, ' ').slice(0, 60);
  const rol = el.getAttribute('role') || '';
  const activo = /^(BUTTON|A|INPUT|SELECT|LABEL|SUMMARY|OPTION)$/.test(el.tagName) || /button|link|tab|menuitem|option/.test(rol)
    || el.hasAttribute('onclick') || el.hasAttribute('ng-click') || el.hasAttribute('(click)') || el.hasAttribute('@click')
    || getComputedStyle(el).cursor === 'pointer';
  return {tag: el.tagName.toLowerCase(), texto: t, activo};
}"""


def _clic(page: Page, selector: str, ctx: dict, res: Resultado, timeout: float = 10) -> None:
    """Hace clic y deja dicho EN QUÉ: si la página no avanza, el doctor ve si el clic fue a un párrafo y no a un botón
    (Cinemex 2026-12-13: «texto=Siguiente» tocaba «Verifique que los siguientes datos…» y nadie lo notó)."""
    el = localizar(page, selector, timeout=timeout)
    try:
        d = el.evaluate(DESCRIBIR_CLIC_JS)
        nota = f"<{d['tag']}> «{d['texto']}»" + ("" if d["activo"] else " (no parece botón ni enlace)")
    except Exception:
        nota = selector
    ctx["_ultimo_clic"] = nota
    res.bitacora.append(f"clic en {nota}")
    # Un clic de paso opcional (espera corta) no debe colgarse 50 s: Sanborns 2026-12-13 tras emitir, «OK» existía
    # pero estaba tapado/oculto y el clic opcional agotó el tiempo y tumbó la corrida con la factura ya emitida.
    if timeout != 10:
        el.click(timeout=timeout * 1000)
    else:
        el.click()


def _ejecutar_accion(page: Page, paso: dict, ctx: dict, res: Resultado, salida: Path, espera: float = 10) -> None:
    (accion, arg), = paso.items()
    if accion == "clic" and espera != 10:
        _clic(page, resolver(arg, ctx), ctx, res, timeout=espera)
        return

    if accion == "ir":
        url = resolver(arg, ctx)
        carga = ctx.get("_timeout_carga", 60) * 1000
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=carga)
        except PWTimeout:
            # portales lentos (p. ej. Chedraui tarda ~35 s): un segundo intento antes de rendirse
            res.bitacora.append("el portal tardó en cargar; segundo intento")
            page.goto(url, wait_until="domcontentloaded", timeout=carga)

    elif accion == "llenar":
        for sel, val in arg.items():
            try:
                valor = resolver(val, ctx)
            except RecetaIncompleta:
                if not ctx.get("_preguntar") and not (ctx.get("_respuestas") or {}).get(sel):
                    raise
                preguntar_campos(page, [sel], ctx, res, "El portal pide un dato que no tenemos")
                continue
            el = localizar(page, sel)
            try:
                actual = el.input_value()
            except Exception:
                actual = None
            if actual is not None and actual.strip() == str(valor).strip():
                # El portal ya tiene exactamente ese dato (p. ej. lo precargó): no se toca
                res.bitacora.append(f"{sel} ya tenía el valor correcto")
                continue
            el.fill(valor)
            el.dispatch_event("change")
            el.blur()   # muchos portales cargan opciones al salir del campo (p. ej. régimen tras el RFC)

    elif accion == "seleccionar":
        for sel, val in arg.items():
            try:
                v = resolver(val, ctx)
            except RecetaIncompleta:
                if not ctx.get("_preguntar") and not (ctx.get("_respuestas") or {}).get(sel):
                    raise
                preguntar_campos(page, [sel], ctx, res, "El portal pide un dato que no tenemos")
                continue
            el = localizar(page, sel)
            if el.evaluate("e => e.tagName") != "SELECT":
                # Menú hecho con JS (Material UI, Ant, etc.): role=combobox que abre una lista role=option
                _seleccionar_menu(page, el, sel, v, ctx, res)
                continue
            # Algunos portales llenan el combo después de buscar al cliente: se espera a que aparezca la opción
            limite, elegida = time.time() + 15, None
            while True:
                opciones = el.evaluate("s => [...s.options].map(o => [o.value, o.text])")
                elegida = elegir_opcion(opciones, v)
                if elegida is not None or time.time() > limite:
                    break
                time.sleep(0.5)
            if elegida is None:
                if opciones and (ctx.get("_preguntar") or (ctx.get("_respuestas") or {}).get(sel)):
                    # No encontramos la opción: el usuario elige de la misma lista del portal
                    preguntar_campos(page, [sel], ctx, res, f"El portal no tiene la opción «{v}»; elige la correcta")
                    continue
                visibles = ", ".join(o[1].strip()[:30] for o in opciones[:6]) or "sin opciones"
                raise PortalError(f"el portal no ofrece la opción '{v}' en {sel} (ofrece: {visibles})")
            el.select_option(elegida)

    elif accion == "marcar":
        localizar(page, arg).check()

    elif accion == "clic":
        _clic(page, resolver(arg, ctx), ctx, res)

    elif accion == "tecla":
        localizar(page, arg["selector"]).press(arg["tecla"])

    elif accion == "escribir":
        # Tecla por tecla, para campos que ignoran fill() (validan con keyup, máscaras, etc.)
        for sel, val in arg.items():
            el = localizar(page, sel)
            el.fill("")
            el.press_sequentially(resolver(val, ctx), delay=30)
            el.blur()

    elif accion == "js":
        # Último recurso para widgets propios del portal (PrimeFaces, Telerik, Angular...).
        # Las plantillas {…} se resuelven antes; el resultado se guarda si la receta da un nombre.
        codigo = arg["codigo"] if isinstance(arg, dict) else arg
        valor = page.evaluate(resolver(codigo, ctx))
        if isinstance(arg, dict) and arg.get("guardar"):
            res.datos[arg["guardar"]] = "" if valor is None else str(valor)

    elif accion == "exigir_js":
        # Condición que debe cumplirse en la página; si no, el portal rechazó algo.
        # espera: segundos para que se cumpla (portales lentos que precargan datos después del postback)
        codigo, limite = resolver(arg["codigo"], ctx), time.time() + float(arg.get("espera", 0))
        while not _js_seguro(page, codigo):
            if time.time() >= limite:
                raise PortalError(resolver(arg.get("mensaje", "el portal no aceptó los datos"), ctx))
            time.sleep(1)

    elif accion == "completar_vacios":
        # Los campos que el portal deja vacíos (p. ej. domicilio de un RFC que nunca facturó ahí) los llena el usuario.
        # campos: lista de selectores; o ancla: un campo del bloque y se toman todos los vacíos de ese bloque.
        arg = arg or {}
        if arg.get("campos"):
            vacios = [c for c in arg["campos"] if localizar(page, c).evaluate(
                "e => e.tagName === 'SELECT' ? (!e.value || /^(-1|0)$/.test(e.value)) : !e.value.trim()")]
        else:
            vacios = page.evaluate(VACIOS_JS, [arg.get("ancla")])
        if vacios:
            preguntar_campos(page, vacios, ctx, res, resolver(arg.get("motivo", "El portal pide estos datos"), ctx))

    elif accion == "esperar_js":
        # Espera hasta que la condición sea verdadera (p. ej. que cargue el siguiente formulario)
        codigo, limite = resolver(arg["codigo"], ctx), time.time() + float(arg.get("segundos", 60))
        while not _js_seguro(page, codigo):
            revisar_captcha(page, ctx)      # código equivocado: no esperar en vano
            if time.time() >= limite:
                if arg.get("obligatorio") is False:
                    return
                raise PortalError(resolver(arg.get("mensaje", "el portal no terminó de cargar"), ctx))
            time.sleep(1)

    elif accion == "esperar":
        time.sleep(float(arg))

    elif accion == "esperar_texto":
        # arg: texto | lista de textos | {textos: [...], segundos: N} (el timbrado puede tardar más de 30 s)
        segundos = 30.0
        if isinstance(arg, dict):
            segundos = float(arg.get("segundos", 30))
            arg = arg["textos"]
        textos = arg if isinstance(arg, list) else [arg]
        limite = time.time() + segundos
        while time.time() < limite:
            t = texto_pagina(page)
            if any(x in t for x in textos):
                return
            time.sleep(0.5)
        if _reto_recaptcha_visible(page):
            # Edicom/Cinemex 2026-12-13: el botón "Siguiente" final usa reCAPTCHA; si Google pide el reto de imágenes
            # (iframe, no sale en el texto) la pantalla se queda igual y parecía un rechazo del portal.
            raise RequiereUsuario("el portal pide resolver un reCAPTCHA (imágenes) antes de generar la factura")
        ultimo = ctx.get("_ultimo_clic")
        raise PortalError(f"el portal no mostró: {textos}" + (f"; el último clic fue en {ultimo}" if ultimo else ""))

    elif accion == "error_si_texto":
        t = texto_pagina(page)
        for patron in arg:
            m = re.search(patron, t, re.I)
            if m:
                raise PortalRechazo(m.group(0))

    elif accion == "no_emitida_si_texto":
        # Después del clic que emite: {textos: [...], hasta: "<selector del resultado>", segundos: 30}.
        # Espera a que salga el resultado (sigue la receta) o un mensaje del portal que diga que NO facturó.
        # Walmart 2026-12-14: «EL TICKET NO PUDO SER FACTURADO, POR FAVOR INTÉNTALO NUEVAMENTE» salía en una
        # alerta y el motor solo veía que faltaba el PDF: el ticket se iba a revisión manual como si quizá se
        # hubiera emitido.
        textos = arg.get("textos") if isinstance(arg, dict) else arg
        hasta = arg.get("hasta") if isinstance(arg, dict) else None
        limite = time.time() + float((arg.get("segundos") if isinstance(arg, dict) else None) or 30)
        while True:
            if hasta:
                try:
                    if page.locator(hasta).first.is_visible():
                        return
                except Exception:
                    pass
            t = texto_pagina(page)
            for patron in textos:
                m = re.search(patron, t, re.I)
                if m:
                    res.fase = "preparar"   # el portal confirma que no hay factura: no es punto de no retorno
                    raise NoEmitida(m.group(0))
            if not hasta or time.time() > limite:
                return
            time.sleep(0.5)

    elif accion == "verificar_texto":
        esperado = resolver(arg, ctx)
        if esperado not in texto_pagina(page):
            raise PortalError(f"el portal no muestra '{esperado}': los datos no cuadran con el ticket")

    elif accion == "verificar_total":
        # El portal debe mostrar el total del ticket en alguna de sus formas (1047.69 / 1,047.69 / 1047,69)
        t = float(resolver("{ticket.total}", ctx))
        formas = set().union(*(formas_importe(v) for v in totales_aceptables(ctx.get("ticket") or {"total": t})))
        if not any(f in texto_pagina(page).replace("\u00a0", " ") for f in formas):
            raise PortalError(f"el portal no muestra el total {t:.2f}: los datos no cuadran con el ticket")

    elif accion == "leer":
        # Guarda un dato visible del portal: {folio: "con folio (\\d+) y serie (\\w+)"}
        t = texto_pagina(page)
        for nombre, patron in arg.items():
            m = re.search(patron, t)
            if m:
                res.datos[nombre] = " ".join(m.groups()) if m.groups() else m.group(0)

    elif accion == "adjuntar":
        # Sube un archivo a un <input type=file>: {"input[type=file]": "{ticket._foto}"} (formularios de solicitud)
        for sel, val in arg.items():
            ruta = resolver(str(val), ctx)
            if not ruta or not Path(ruta).exists():
                raise RecetaIncompleta(f"no hay archivo para adjuntar ({val})")
            page.locator(sel).first.set_input_files(ruta)
    elif accion == "captcha":
        # Si aparece un CAPTCHA visible, el motor se detiene y la app se lo muestra al usuario.
        for sel in (arg if isinstance(arg, list) else [arg]):
            try:
                localizar(page, sel, timeout=1)
            except RecetaIncompleta:
                continue
            if ctx.get("_vivo"):
                # La persona la resuelve viendo la pantalla del bot. Antes se rendía aquí y el ticket quedaba
                # «esperándote» sin nada que tocar en la app (La Mexicana, 30/dic/2026)
                from . import vivo
                if vivo.detectar(page):
                    revisar_vivo(page, ctx)      # si nadie la resuelve, deja el botón «Resolver verificación»
                    return
            raise RequiereUsuario("el portal pide un CAPTCHA: lo debe resolver el usuario")

    elif accion == "captcha_usuario":
        # CAPTCHA de imagen que resuelve una PERSONA: se le muestra la imagen en la app y escribe el código.
        # El motor no intenta leerlo. La persona puede pedir otra imagen o escuchar el audio del portal.
        # Opcionales en la receta: refrescar (botón de otra imagen) y audio (botón o enlace del audio).
        pedir = ctx.get("_pedir_captcha")
        if not pedir:
            raise RequiereUsuario("el portal pide un código de seguridad: lo debe escribir el usuario")
        aviso = "el código anterior no coincidió; escribe el de esta imagen nueva" if ctx.get("_captcha_fallos") else None
        opciones = {"otra": True, "audio": _hay_audio(page, arg)}
        audio = None
        codigo = None
        for _ in range(8):
            png = localizar(page, arg["imagen"]).screenshot()
            imagen_path = salida / "captcha.png"
            imagen_path.write_bytes(png)
            res.captura = str(imagen_path)
            r = _llamar_pedir(pedir, png, aviso=aviso, opciones=opciones, audio=audio)
            if r == PEDIR_OTRA:
                if not _refrescar_captcha(page, arg):
                    raise CaptchaOtra("el usuario pidió otra imagen")   # se repite la receta: el portal da otra
                res.bitacora.append("el usuario pidió otra imagen")
                aviso, audio = "imagen nueva", None
                time.sleep(1.5)
                continue
            if r == PEDIR_AUDIO:
                audio = _bajar_audio(page, arg)
                if not audio:
                    opciones["audio"] = False
                    aviso = "este portal no tiene audio disponible; prueba con otra imagen"
                else:
                    aviso = "escucha el audio y escribe el código"
                continue
            codigo = r
            break
        if not codigo:
            raise RequiereUsuario("el portal pide un código de seguridad: lo debe escribir el usuario")
        localizar(page, arg["campo"]).fill(codigo.strip())
        ctx["_captcha_enviado"] = True
        if hasattr(page, "_dialogos_factura"):
            page._dialogos_factura.clear()

    elif accion == "pendiente":
        raise RecetaIncompleta(arg)

    elif accion == "descargar":
        for nombre, spec in arg.items():
            destino = salida / resolver(nombre, ctx)
            modo = spec.get("modo", "enlace")
            el = localizar(page, spec["selector"])
            if modo == "enlace":
                # Descarga con la misma sesión del navegador, sin abrir el visor de PDF.
                destino.write_bytes(_cuerpo_de_enlace(page, el.get_attribute("href"), nombre))
            elif modo == "ventana":
                # El botón pide una liga firmada (p. ej. CloudFront) y la abre con window.open: se captura la liga
                page.evaluate("""() => { window.__ligas = []; window.open = (u) => { window.__ligas.push(String(u)); return null; }; }""")
                el.click()
                limite, url = time.time() + 20, None
                while time.time() < limite and not url:
                    time.sleep(0.5)
                    url = (page.evaluate("() => window.__ligas || []") or [None])[-1]
                if not url:
                    raise PortalError(f"el botón de {nombre} no dio liga de descarga")
                r = page.request.get(_url_abs(page, url))
                if not r.ok:
                    raise PortalError(f"descarga fallida ({r.status}) de {nombre}")
                destino.write_bytes(r.body())
            elif modo == "popup":
                # El botón abre una ventana nueva con el archivo (enlace firmado de S3, visor con el PDF embebido...)
                with page.context.expect_page(timeout=30_000) as nueva:
                    el.click()
                if not _bajar_de_ventana(nueva.value, destino):
                    raise PortalError(f"la ventana emergente de {nombre} no traía el archivo")
            elif modo == "src":
                # El archivo ya está en la página: iframe/embed con src blob: o data: (p. ej. PDF en pantalla).
                # Bodega Aurrera 14/dic: Walmart pinta el iframe visible SIN src y se lo pone después; bajar el src
                # vacío daba el HTML de la página («PDF» ilegible). Se espera a que el src traiga el archivo.
                import base64
                limite, cuerpo = time.time() + float(spec.get("segundos", 40)), b""
                while True:
                    info = page.evaluate("""async el => {
                        let src = el.src || el.data || el.href || '';
                        if (!src || src === 'about:blank' || src === location.href) return null;
                        // visor con el archivo en el parámetro (p. ej. viewer.html?file=blob:...)
                        const m = src.match(/[?&]file=([^&]+)/);
                        if (m) { try { src = decodeURIComponent(m[1]); } catch (e) {} }
                        try {
                            const b = await (await fetch(src)).blob();
                            const u = new Uint8Array(await b.arrayBuffer());
                            let s = ''; for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode(...u.subarray(i, i + 0x8000));
                            return {src: src, b64: btoa(s)};
                        } catch (e) { return {src: src, b64: null}; }
                    }""", localizar(page, spec["selector"]).element_handle())
                    cuerpo = base64.b64decode(info["b64"]) if info and info.get("b64") else b""
                    if destino.suffix.lower() == ".pdf":
                        pdf = _pdf_de_cuerpo(cuerpo)
                        # Si el fetch del navegador no sirvió pero el src es una liga http(s), con la sesión del navegador
                        if not pdf and info and re.match(r"https?://", info.get("src") or ""):
                            try:
                                rr = page.request.get(info["src"])
                                pdf = _pdf_de_cuerpo(rr.body()) if rr.ok else None
                            except Exception:
                                pdf = None
                        if pdf:
                            cuerpo = pdf
                            break
                    elif cuerpo:
                        break
                    if time.time() > limite:
                        # Walmart 14/dic: tras «Facturar» el visor trajo «otra cosa» y no sabíamos qué; se deja en la
                        # bitácora (diagnósticos) el tipo de src y el inicio de lo que trajo para ver la causa real.
                        src = page.evaluate("el => String(el.src || el.data || el.href || '')",
                                            localizar(page, spec["selector"]).element_handle())
                        res.bitacora.append(f"visor: src={src.split(':', 1)[0] or 'vacío'}:… ({len(src)} car.), "
                                            f"{len(cuerpo)} bytes, inicio={cuerpo[:80]!r}")
                        raise PortalError(f"{resolver(nombre, ctx)}: el visor del portal nunca trajo el archivo"
                                          + (" (trae otra cosa, no un PDF)" if cuerpo else ""))
                    time.sleep(1)
                destino.write_bytes(cuerpo)
            else:
                with page.expect_download(timeout=60_000) as d:
                    el.click()
                d.value.save_as(destino)
            if destino.suffix.lower() == ".xml" and modo in ("clic", "enlace"):
                _insistir_xml(page, spec, modo, destino, res)
            res.archivos.append(str(destino))

    elif accion == "si_ya_facturado":
        # {texto: "Ver/Guardar XML", descargar: {...como 'descargar'...}}: si el portal muestra la factura ya hecha
        # (p. ej. se emitió y algo falló después), se baja y la receta termina como emitida.
        # o {js: "<condición>", descargar_api: {...}} para portales que lo dicen en su API
        ya = (bool(_js_seguro(page, resolver(arg["js"], ctx))) if arg.get("js")
              else bool(re.search(arg["texto"], texto_pagina(page), re.I)))
        if ya:
            if arg.get("ir"):
                _ejecutar_accion(page, {"ir": arg["ir"]}, ctx, res, salida)
            if arg.get("esperar_texto"):
                # La lista de facturas se pinta después de cargar la página (Parrot): se espera a que aparezca
                limite = time.time() + 30
                while not re.search(arg["esperar_texto"], texto_pagina(page), re.I) and time.time() < limite:
                    time.sleep(1)
            if arg.get("descargar_api"):
                _ejecutar_accion(page, {"descargar_api": arg["descargar_api"]}, ctx, res, salida)
            else:
                _ejecutar_accion(page, {"descargar": arg["descargar"]}, ctx, res, salida)
            raise YaFacturado("el portal ya tenía la factura de este ticket")
        return

    elif accion == "descargar_api":
        # {url: "...", ruta: "data.order.invoices"}: el portal publica la factura en un JSON; se toma la última
        # y se bajan las ligas que digan xml/pdf (en la llave o en la URL), con la misma sesión del navegador.
        r = page.request.get(_url_abs(page, resolver(arg["url"], ctx)))
        datos = r.json() if r.ok else {}
        for parte in arg.get("ruta", "").split("."):
            datos = datos.get(parte) if isinstance(datos, dict) and parte else datos
        if isinstance(datos, list):
            datos = datos[-1] if datos else {}
        ligas = {}

        def recorrer(o, llave=""):
            if isinstance(o, dict):
                for k, x in o.items():
                    recorrer(x, f"{llave}.{k}".lower())
            elif isinstance(o, list):
                for x in o:
                    recorrer(x, llave)
            elif isinstance(o, str) and o.startswith("http"):
                for ext in ("xml", "pdf"):
                    if ext not in ligas and (ext in llave.rsplit(".", 1)[-1] or f".{ext}" in o.lower()):
                        ligas[ext] = o
        recorrer(datos)
        base = resolver(arg.get("nombre", "{ticket.fecha} {ticket.comercio} {ticket.total|monto2}"), ctx)
        for ext, url in ligas.items():
            r = page.request.get(url)
            if r.ok and len(r.body()) > 100:
                destino = salida / f"{base}.{ext}"
                destino.write_bytes(r.body())
                res.archivos.append(str(destino))
        res.datos["factura_api"] = {k: v for k, v in (datos or {}).items() if isinstance(v, (str, int, float))} \
            if isinstance(datos, dict) else None
        res.bitacora.append(f"API del portal: {', '.join(ligas) or 'sin ligas de XML/PDF'}")

    elif accion == "descargar_auto":
        # Después de emitir, en portales que aún no conocemos bien: busca los botones/enlaces de XML y PDF
        # y prueba descargarlos (enlace, descarga del navegador o ventana nueva). Si no hay, no falla:
        # la factura ya existe y el portal la manda por correo.
        base = resolver(arg.get("nombre", "{ticket.fecha} {ticket.comercio} {ticket.total|monto2}"), ctx)
        for ext in ("xml", "pdf"):
            sel = page.evaluate("""ext => {
                // (antes: '\\b' dentro de un string de Python llegaba al navegador como retroceso y NUNCA encontraba
                // los botones; 16/dic) — se usa un límite de palabra explícito
                const re = new RegExp('(^|[^a-z0-9])' + ext + '([^a-z0-9]|$)', 'i');
                const el = [...document.querySelectorAll('a,button,input[type=button],input[type=image],img,span')]
                  .find(e => (e.offsetWidth || e.offsetHeight) && re.test([e.innerText, e.value, e.title, e.alt,
                         e.getAttribute('href'), e.getAttribute('onclick'), e.id, e.className].join(' ')));
                if (!el) return null;
                el.setAttribute('data-factura-descarga', ext);
                return '[data-factura-descarga="' + ext + '"]';
            }""", ext)
            if not sel:
                res.bitacora.append(f"sin botón de {ext.upper()} después de emitir")
                continue
            destino = salida / f"{base}.{ext}"
            el = localizar(page, sel, timeout=3)
            href = el.get_attribute("href") or ""
            try:
                if href and not href.startswith(("javascript", "#")):
                    r = page.request.get(_url_abs(page, href))
                    if r.ok:
                        destino.write_bytes(r.body())
                else:
                    antes = list(page.context.pages)
                    try:
                        with page.expect_download(timeout=20_000) as d:
                            el.click()
                        d.value.save_as(destino)
                    except PWTimeout:
                        # A veces la factura sale en una ventana emergente en vez de descargarse
                        nuevas = [p for p in page.context.pages if p not in antes]
                        if nuevas and _bajar_de_ventana(nuevas[-1], destino):
                            res.bitacora.append(f"{ext.upper()} tomado de una ventana emergente")
                        else:
                            res.bitacora.append(f"el botón de {ext.upper()} no descargó nada")
                if destino.exists() and destino.stat().st_size > 100:
                    res.archivos.append(str(destino))
            except Exception as e:
                res.bitacora.append(f"no se pudo bajar el {ext.upper()}: {type(e).__name__}")

    else:
        raise RecetaIncompleta(f"acción desconocida en la receta: {accion}")

    res.bitacora.append(f"ok {accion}")


_OPCIONES_MENU_JS = """() => [...document.querySelectorAll('[role=option]')]
    .filter(o => o.offsetWidth || o.offsetHeight)
    .map((o, i) => { o.setAttribute('data-factura-op', i);
                     return [o.getAttribute('data-value') || o.getAttribute('value') || o.id || String(i), o.innerText.trim()]; })"""


def _seleccionar_menu(page: Page, el, sel: str, v: str, ctx: dict, res: Resultado) -> None:
    """Elige una opción en un menú que no es <select>: lo abre, lee las opciones y hace clic en la correcta."""
    actual = (el.inner_text() or "").strip()
    if actual and elegir_opcion([[actual, actual]], v) is not None:
        res.bitacora.append(f"{sel} ya tenía «{actual[:40]}»")
        return
    opciones, limite = [], time.time() + 15
    while not opciones and time.time() < limite:   # puede tardar en habilitarse (p. ej. hasta validar el RFC)
        try:
            el.click(timeout=3000)
        except Exception:
            pass
        time.sleep(0.6)
        opciones = page.evaluate(_OPCIONES_MENU_JS)
    elegida = elegir_opcion(opciones, v)
    if elegida is None:
        page.keyboard.press("Escape")
        if opciones and (ctx.get("_preguntar") or (ctx.get("_respuestas") or {}).get(sel)):
            raise PortalError(f"el portal no ofrece la opción '{v}' en {sel}; ofrece: "
                              + ", ".join(o[1][:30] for o in opciones[:6]))
        visibles = ", ".join(o[1][:30] for o in opciones[:6]) or "sin opciones"
        raise PortalError(f"el portal no ofrece la opción '{v}' en {sel} (ofrece: {visibles})")
    i = next(i for i, o in enumerate(opciones) if o[0] == elegida)
    page.locator(f'[data-factura-op="{i}"]').first.click()
    res.bitacora.append(f"{sel}: «{opciones[i][1][:40]}»")


def elegir_opcion(opciones: list, v: str):
    """Valor de la opción de un combo que corresponde a `v` (código del SAT o nombre), o None."""
    v = str(v)
    # Valor exacto, o una opción cuyo texto empiece con el código (p. ej. "612 - Personas Físicas...")
    elegida = next((o[0] for o in opciones if o[0] == v or o[0].endswith(":" + v)
                    or o[1].strip().startswith(v) or o[1].strip().startswith(f"({v})")), None)
    if elegida is None and len(v) >= 4:
        # Portales que muestran solo el nombre ("Personas Físicas con Actividades Empresariales...")
        nv = _normal(v)
        elegida = next((o[0] for o in opciones if nv in _normal(o[1])), None)
    if elegida is None:
        # Código del SAT (612, G03...) y el portal muestra el nombre: se busca por el nombre oficial
        nombre = REGIMENES.get(v) or USOS_CFDI.get(v)
        if nombre:
            nn = _normal(nombre)
            elegida = next((o[0] for o in opciones if nn in _normal(o[1])), None)
    if elegida is None and len(v) < 4:
        # El código aparece suelto en el texto o en el valor ("Régimen 612", "G03-Gastos")
        patron = re.compile(rf"(?<![0-9A-Za-z]){re.escape(v)}(?![0-9A-Za-z])", re.I)
        elegida = next((o[0] for o in opciones if patron.search(o[1]) or patron.search(o[0])), None)
    return elegida


def _normal(s: str) -> str:
    import unicodedata
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()).strip()


def _pdf_de_cuerpo(cuerpo: bytes) -> bytes | None:
    """Devuelve los bytes de un PDF si el cuerpo lo trae: directo, con basura antes del %PDF-, o en base64/data URI
    (Bodega Aurrera 14/dic: el visor traía «otra cosa, no un PDF»). None si no es un PDF."""
    import base64
    if not cuerpo:
        return None
    ini = cuerpo[:1024].find(b"%PDF-")
    if ini >= 0:
        return cuerpo[ini:]
    txt = cuerpo.strip()
    if txt[:5] == b"data:" and b"," in txt[:100]:
        txt = txt.split(b",", 1)[1]
    try:
        dec = base64.b64decode(txt, validate=False)
    except Exception:
        return None
    ini = dec[:1024].find(b"%PDF-")
    return dec[ini:] if ini >= 0 else None


_BAJAR_DE_VENTANA_JS = """async () => {
    const leer = async src => {
        if (!src || src === 'about:blank') return null;
        const m = src.match(/[?&]file=([^&]+)/);   // visor tipo viewer.html?file=...
        if (m) { try { src = decodeURIComponent(m[1]); } catch (e) {} }
        try {
            const b = await (await fetch(src)).blob();
            const u = new Uint8Array(await b.arrayBuffer());
            let s = ''; for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode(...u.subarray(i, i + 0x8000));
            return btoa(s);
        } catch (e) { return null; }
    };
    const fuentes = [location.href, ...[...document.querySelectorAll('iframe,embed,object')]
                       .map(e => e.src || e.data || '')];
    for (const src of fuentes) { const b = await leer(src); if (b) return b; }
    // XML mostrado como texto en la ventana
    const t = (document.body && document.body.innerText) || '';
    if (/<cfdi:Comprobante/i.test(t)) return btoa(unescape(encodeURIComponent(t)));
    return null;
}"""


def _bajar_de_ventana(nueva, destino: Path) -> bool:
    """La factura salió en una ventana emergente (pestaña nueva): se baja lo que muestre (la liga directa, un
    PDF/XML embebido en iframe/embed o un blob:/data:) y se cierra la ventana. True si se guardó un archivo útil."""
    import base64
    try:
        nueva.wait_for_load_state("domcontentloaded", timeout=30_000)
    except Exception:
        pass
    cuerpo = b""
    try:
        if re.match(r"https?://", nueva.url or ""):
            r = nueva.context.request.get(nueva.url)
            if r.ok:
                cuerpo = r.body()
        es_pdf = destino.suffix.lower() == ".pdf"
        util = (_pdf_de_cuerpo(cuerpo) if es_pdf else (cuerpo if b"<cfdi:Comprobante" in cuerpo[:5000] or
                                                       b"cfdi:Comprobante" in cuerpo else None))
        if not util:
            b64 = nueva.evaluate(_BAJAR_DE_VENTANA_JS)
            cuerpo = base64.b64decode(b64) if b64 else b""
            util = _pdf_de_cuerpo(cuerpo) if es_pdf else (cuerpo if b"cfdi:Comprobante" in cuerpo else None)
        if util:
            destino.write_bytes(util)
            return True
        return False
    finally:
        try:
            nueva.close()
        except Exception:
            pass


def _es_cfdi(cuerpo: bytes) -> bool:
    return cuerpo[:2] == b"PK" or b"Comprobante" in cuerpo


def _insistir_xml(page: Page, spec: dict, modo: str, destino: Path, res: Resultado, esperas=(4, 8)) -> None:
    """Recién emitida la factura, el portal a veces entrega otra cosa en lugar del XML (Centro Santa Fe: 4 de 5 se
    quedaron solo con PDF, dic/2026). Se vuelve a pedir y queda anotado qué dio. Nunca lanza error: ya se emitió."""
    for espera in esperas:
        cuerpo = destino.read_bytes()
        if _es_cfdi(cuerpo):
            return
        res.bitacora.append(f"el portal no dio el XML ({len(cuerpo)} bytes, inicio={cuerpo[:60]!r}); se pide otra vez")
        time.sleep(espera)
        try:
            el = localizar(page, spec["selector"])
            if modo == "enlace":
                destino.write_bytes(_cuerpo_de_enlace(page, el.get_attribute("href")))
            else:
                with page.expect_download(timeout=30_000) as d:
                    el.click()
                d.value.save_as(destino)
        except Exception as e:
            res.bitacora.append(f"no se pudo volver a pedir el XML: {type(e).__name__}")


def _url_abs(page: Page, href: str) -> str:
    return page.evaluate("h => new URL(h, location.href).href", href)


def _cuerpo_de_enlace(page: Page, href: str, nombre: str = "archivo") -> bytes:
    """Contenido de un enlace de descarga. Los `data:...;base64,` (El Bajío, 30/dic/2026: «DESCARGAR PDF/XML» del visor
    son así) se decodifican aquí, porque `page.request.get` no los soporta; el resto se pide con la sesión del navegador."""
    if (href or "").startswith("data:"):
        import base64
        import urllib.parse
        cabecera, _, datos = href.partition(",")
        return base64.b64decode(datos) if cabecera.endswith(";base64") else urllib.parse.unquote_to_bytes(datos)
    r = page.request.get(_url_abs(page, href))
    if not r.ok:
        raise PortalError(f"descarga fallida ({r.status}) de {nombre}")
    return r.body()


# --------------------------------------------------------------------------- receta completa


def variables_del_ticket(variables: dict | None, ticket: dict) -> dict:
    """Variables del comercio para ESTE ticket: `por_nombre` cambia algunas según el nombre impreso (Alsea usa un solo
    portal con una página por marca: Starbucks, Vips, Domino's…)."""
    v = dict(variables or {})
    por_nombre = v.pop("por_nombre", None) or {}
    nombre = f" {_norm(ticket.get('comercio'))} "
    for clave, extra in por_nombre.items():
        if f" {_norm(clave)}" in nombre:
            v.update(extra)
            break
    return v


def folio_del_patron(receta: dict | None, ticket: dict) -> str | None:
    """El número que pide el portal, cuando la receta dice cómo es (`folio_patron`): primero en los códigos de barras y
    luego en el texto del ticket. Sirve cuando el ticket trae varios números y la lectura elige otro como folio (Costco:
    se tomaba el del cajero o el de autorización de la tarjeta)."""
    patron = (receta or {}).get("folio_patron")
    if not patron:
        return None
    candidatos = [ticket.get("folio"), *(ticket.get("codigos_barras") or []),
                  *((ticket.get("candidatos") or {}).get("folio") or [])]
    for v in candidatos:
        v = re.sub(r"\s", "", str(v or ""))
        if re.fullmatch(patron, v):
            return v
    m = re.search(rf"(?<!\d)(?:{patron})(?!\d)", str(ticket.get("texto") or ""))
    return m.group(0) if m else None


def cargar_receta(ruta: Path) -> dict:
    return yaml.safe_load(Path(ruta).read_text(encoding="utf-8"))


def facturar(receta: dict, ticket: dict, perfil: dict, *, vivo=None, **kw) -> Resultado:
    """Ver `_facturar`. Si sale una verificación para una persona, puede cambiar de navegador."""
    return con_cambio_de_navegador(
        lambda remoto, cambiar: _facturar(receta, ticket, perfil, vivo=vivo, remoto=remoto, cambiar=cambiar, **kw), vivo)


def _facturar(receta: dict, ticket: dict, perfil: dict, *, emitir: bool = False,
              salida: Path = Path("facturas"), headless: bool = True,
              variables: dict | None = None, pedir_captcha=None, permitir_borrador: bool = False,
              paciencia: float = 1, preguntar=None, respuestas: dict | None = None,
              guardar_perfil=None, verificado: bool = False, vivo=None,
              remoto: bool = False, cambiar: bool = False) -> Resultado:
    """
    paciencia: multiplica los tiempos de espera (el worker la sube en cada reintento: x1, x2, x3).
    Ejecuta la receta. Con emitir=False (por defecto) llena todo, valida que el portal
    reconozca el ticket y se detiene antes del punto de no retorno.

    pedir_captcha(png: bytes) -> str | None: muestra la imagen al usuario y devuelve lo que escribió
    (o None si no respondió a tiempo). Sin esta función, un CAPTCHA detiene la receta.
    """
    salida.mkdir(parents=True, exist_ok=True)
    nombre = receta.get("nombre", "receta")
    res = Resultado(estado="error", receta=nombre)
    # La lectura por IA a veces nombra «tienda» lo que las recetas llaman sucursal_codigo (Starbucks, 29/dic/2026).
    if ticket.get("tienda") and not ticket.get("sucursal_codigo"):
        ticket = {**ticket, "sucursal_codigo": ticket["tienda"]}
    # Starbucks/Alsea (29/dic/2026): el portal pide Nombres y Apellidos por separado y el perfil solo trae «nombre».
    # Si faltan, se parten (los dos últimos renglones son apellidos: «RAFAEL ORIHUELA GARCIA»).
    perfil = separar_nombre(perfil)
    ctx = {"ticket": ticket, "perfil": perfil, **receta.get("variables", {}), **variables_del_ticket(variables, ticket),
           "_pedir_captcha": pedir_captcha, "hoy": datetime.now().strftime("%Y-%m-%d"),
           "_timeout_carga": min(receta.get("timeout_carga", 60) * paciencia, 180),
           "_preguntar": preguntar, "_respuestas": dict(respuestas or {}), "_guardar_perfil": guardar_perfil,
           "_verificado": verificado, "_nombre_por_rfc": bool(receta.get("nombre_por_rfc")),
           "_total_no_se_muestra": bool(receta.get("total_no_se_muestra")),
           "_total_por_ticket": bool(receta.get("total_por_ticket")), "_vivo": vivo, "_cambiar_navegador": cambiar}

    if receta.get("estado") == "borrador" and emitir and not permitir_borrador:
        res.estado, res.mensaje = "incompleta", "receta en borrador: no se permite emitir"
        return res


    with sync_playwright() as p:
        nav, contexto = navegador.abrir(p, receta, headless=headless, emitir=emitir, remoto=remoto)
        navegador.poner_limite(nav, vivo)
        page = contexto.new_page()
        page.set_default_timeout(min(receta.get("timeout", 20) * paciencia, 90) * 1000)
        escuchar_dialogos(page, ctx)
        try:
            for vuelta in range(6):
                try:
                    for paso in receta["pasos"]:
                        ejecutar_paso(page, paso, ctx, res, salida)
                    break
                except CaptchaOtra:
                    res.bitacora.append("otra imagen: se vuelve a abrir el portal")
                    if vuelta == 5:
                        raise RequiereUsuario("toca «Resolver código» para intentarlo de nuevo") from None
                except CaptchaIncorrecto as e:
                    # El portal genera otra imagen: se repite desde el inicio y se pide un código nuevo
                    ctx["_captcha_fallos"] = ctx.get("_captcha_fallos", 0) + 1
                    res.bitacora.append(f"código de seguridad incorrecto ({e}); van {ctx['_captcha_fallos']}")
                    if ctx["_captcha_fallos"] >= 3 or vuelta == 5:
                        raise RequiereUsuario("el código de seguridad no coincidió 3 veces: toca «Resolver código» "
                                              "para intentarlo con una imagen nueva") from None

            if not emitir:
                res.estado = "simulado"
                res.mensaje = "todo listo; se detuvo antes de emitir (usa emitir=True para generar la factura)"
                return res

            verificar_antes_de_emitir(page, ctx, res)
            antes_de_emitir_en(nav, ctx)
            res.fase = "emitir"
            for paso in receta.get("emitir", []):
                ejecutar_paso(page, paso, ctx, res, salida)
            res.estado, res.mensaje = "emitido", "factura generada"

        except (CambiarNavegador, SesionAgotada):
            raise
        except navegador.corte(nav, res) as e:
            raise SesionAgotada(type(e).__name__) from None
        except RequiereUsuario as e:
            res.estado, res.mensaje = "requiere_usuario", str(e)
        except YaFacturado as e:
            res.estado, res.mensaje = "emitido", str(e)
        except DatosNoCoinciden as e:
            res.estado, res.mensaje = "no_coincide", str(e)
        except PortalError as e:
            res.estado, res.mensaje = "rechazado", str(e)
            res.datos["rechazo_portal"] = isinstance(e, PortalRechazo)
        except RecetaIncompleta as e:
            res.estado, res.mensaje = "incompleta", str(e)
        except NoEmitida as e:
            res.estado, res.mensaje = "error", f"el portal no generó la factura («{e}»); lo reintentamos solos"
            res.datos["no_emitida"] = True   # lo dijo el portal: no es falla de la receta (no entra el agente)
        except PWTimeout as e:
            res.estado, res.mensaje = "error", ("el portal del comercio está muy lento o caído; "
                                                f"lo reintentamos solos ({str(e).splitlines()[0][:120]})")
        except Exception as e:   # error del navegador o de un paso js: nunca dejar el resultado sin estado
            res.estado, res.mensaje = "error", f"{type(e).__name__}: {str(e)[:300]}"
        finally:
            if res.estado not in ("simulado", "emitido"):
                # Para diagnosticar desde cualquier lado (se guarda en Supabase): qué decía la página al fallar
                try:
                    res.datos["texto_pagina"] = texto_pagina(page)[:3000]
                    res.datos["url_final"] = page.url
                except Exception:
                    pass
            if res.estado not in ("simulado", "emitido") and not (res.estado == "requiere_usuario" and res.captura):
                cap = salida / f"error_{nombre}_{int(time.time())}.png"
                try:
                    page.screenshot(path=str(cap), full_page=True)
                    res.captura = str(cap)
                except Exception:
                    pass
            nav.close()
    return res


def recuperar(receta: dict, ticket: dict, perfil: dict, *, salida: Path, variables: dict | None = None,
              headless: bool = True) -> Resultado:
    """Baja (o pide que reenvíen al correo) una factura que YA se emitió, con el bloque `recuperar` de la receta.
    Nunca corre `pasos` ni `emitir`: no puede generar otra factura."""
    salida.mkdir(parents=True, exist_ok=True)
    res = Resultado(estado="error", receta=receta.get("nombre", "receta"))
    if not receta.get("recuperar"):
        res.estado, res.mensaje = "incompleta", "la receta no sabe recuperar facturas"
        return res
    ctx = {"ticket": ticket, "perfil": separar_nombre(perfil), **receta.get("variables", {}),
           **variables_del_ticket(variables, ticket), "hoy": datetime.now().strftime("%Y-%m-%d"), "_timeout_carga": 60}
    with sync_playwright() as p:
        nav, contexto = navegador.abrir(p, receta, headless=headless)
        page = contexto.new_page()
        page.set_default_timeout(20_000)
        escuchar_dialogos(page, ctx)
        try:
            for paso in receta["recuperar"]:
                ejecutar_paso(page, paso, ctx, res, salida)
            res.estado, res.mensaje = "recuperado", "listo"
        except Exception as e:
            res.estado, res.mensaje = "error", f"{type(e).__name__}: {str(e).splitlines()[0][:200] if str(e) else ''}"
            try:
                res.datos["texto_pagina"], res.datos["url_final"] = texto_pagina(page)[:3000], page.url
            except Exception:
                pass
        finally:
            nav.close()
    return res


def _unicos(valores) -> list:
    vistos, salida = set(), []
    for v in valores:
        if v not in (None, "") and str(v) not in vistos:
            vistos.add(str(v))
            salida.append(v)
    return salida


# Confusiones típicas del OCR entre letra y número (OXXO 18/dic: «50DZO3» se leyó «50DZ03»)
CONFUSIONES_OCR = {"0": "O", "O": "0", "1": "I", "I": "1", "5": "S", "S": "5", "8": "B", "B": "8",
                   "2": "Z", "Z": "2"}
# Otras lecturas de letra para un 0 (OXXO 18/dic: «DZ03» era «DZD3»)
CONFUSIONES_EXTRA = {"0": "DQ"}


def variantes_formato(valor, formato: str, maximo: int = 3) -> list[str]:
    """
    Lecturas alternativas de `valor` que sí cumplen `formato` (regex de todo el valor), cambiando solo
    caracteres que el OCR suele confundir (0/O, 1/I, 5/S, 8/B, 2/Z). Si el valor ya cumple, no hay variantes.
    Ordenadas de menos a más cambios.
    """
    v = str(valor or "").strip().upper()
    if not v or re.fullmatch(formato, v):
        return []
    dudosos = [i for i, ch in enumerate(v) if ch in CONFUSIONES_OCR][:10]
    salida: list[tuple[int, str]] = []
    for combo in itertools.product((False, True), repeat=len(dudosos)):
        if not any(combo):
            continue
        chars = list(v)
        for i, cambia in zip(dudosos, combo):
            if cambia:
                chars[i] = CONFUSIONES_OCR[chars[i]]
        alt = "".join(chars)
        if re.fullmatch(formato, alt):
            salida.append((sum(combo), alt))
    # 0 leído donde va una letra: además de O, puede ser D o Q
    for i, ch in enumerate(v):
        for otra in CONFUSIONES_EXTRA.get(ch, ""):
            alt = v[:i] + otra + v[i + 1:]
            if re.fullmatch(formato, alt):
                salida.append((1.5, alt))
    vistos, final = set(), []
    for _, alt in sorted(salida):
        if alt not in vistos:
            vistos.add(alt); final.append(alt)
    return final[:maximo]


# Letras y números que se parecen a la vista (misma clase: letra por letra, número por número). Sirven cuando
# la lectura ya tiene la forma correcta pero el portal la rechaza (OXXO 18/dic: «DZO3» rechazado).
PARECIDOS = {"O": "QDCG", "Q": "OD", "D": "OB", "C": "GO", "G": "CO", "M": "NH", "N": "MH", "H": "NM",
             "U": "V", "V": "U", "E": "F", "F": "E", "I": "LT", "L": "I", "T": "I", "K": "X", "X": "K",
             "P": "R", "R": "P", "B": "D",
             "0": "86", "8": "03", "6": "0", "9": "0", "1": "7", "7": "1", "3": "8", "5": "6"}


def parecidos_formato(valor, formato: str, maximo: int = 6) -> list[str]:
    """Variantes de un valor que YA cumple el formato, cambiando un solo carácter por uno parecido a la vista.
    Empieza por el final (la parte de tienda/caja es la que más se borra)."""
    v = str(valor or "").strip().upper()
    if not v or not re.fullmatch(formato, v):
        return []
    salida = []
    for i in range(len(v) - 1, -1, -1):
        for otro in PARECIDOS.get(v[i], ""):
            alt = v[:i] + otro + v[i + 1:]
            if re.fullmatch(formato, alt) and alt not in salida:
                salida.append(alt)
    return salida[:maximo]


def facturar_probando(receta: dict, ticket: dict, perfil: dict, *, max_intentos: int = 4, **kw) -> Resultado:
    """
    Como `facturar`, pero si el portal no reconoce el ticket prueba los demás valores candidatos
    (otros números impresos, otra lectura del total). El portal es el validador: la búsqueda es de solo
    lectura y ocurre antes del punto de no retorno, así que reintentar con otro valor es seguro.

    La receta activa esto con `rechazo_candidato: "<texto del error del portal>"`.
    Los candidatos viven en ticket["candidatos"] = {"folio": [...], "total": [...]} (ver cruce.py).
    Con `formato_campos: {campo: regex}` la receta además prueba lecturas alternativas del OCR (0/O, 1/I...)
    de los campos que no cumplen el formato del comercio (p. ej. el ID de venta de OXXO).
    """
    # Farmacia San Pablo (24/dic): el portal pide el total SIN propina («Monto a facturar» del ticket, 550.00) y
    # rechaza el total con propina (570.00). Si el ticket trae ese monto y es menor, se usa como total.
    monto_prop = None
    try:
        m = float(str((ticket or {}).get("monto_a_facturar") or "").replace(",", "").replace("$", "").replace("S", ""))
        t = float((ticket or {}).get("total"))
        if 0 < m < t:
            monto_prop = m
            ticket = {**ticket, "total": m}
    except (TypeError, ValueError):
        pass
    res = facturar(receta, ticket, perfil, **kw)
    if monto_prop is not None:
        res.datos.setdefault("total_usado", f"{monto_prop:.2f}")
    patron = receta.get("rechazo_candidato")
    cands = (ticket or {}).get("candidatos") or {}
    variantes = {campo: variantes_formato((ticket or {}).get(campo), fmt)
                 for campo, fmt in (receta.get("formato_campos") or {}).items()}
    # Candidatos de otros campos (p. ej. los que propuso el doctor al ver la foto) van primero
    for campo, vs in cands.items():
        if campo in ("folio", "total") or not isinstance(vs, list):
            continue
        actual = str((ticket or {}).get(campo) or "")
        variantes[campo] = _unicos([v for v in vs if str(v) != actual] + (variantes.get(campo) or []))
    # Si la lectura ya tiene la forma correcta y aun así el portal la rechaza: caracteres parecidos
    for campo, fmt in (receta.get("formato_campos") or {}).items():
        if not variantes.get(campo):
            variantes[campo] = parecidos_formato((ticket or {}).get(campo), fmt)
    variantes = {c: vs for c, vs in variantes.items() if vs}
    if variantes:   # la validación es de solo lectura: con candidatos de un campo se permiten más intentos
        max_intentos = max(max_intentos, 1 + min(8, sum(len(v) for v in variantes.values())))

    def no_reconocido(r: Resultado) -> bool:
        return bool(patron) and r.estado == "rechazado" and r.fase == "preparar" \
            and re.search(patron, r.mensaje or "", re.I) is not None

    if not no_reconocido(res) or not (cands or variantes):
        return res

    # Primero las otras lecturas de los campos con formato conocido; luego las combinaciones de folio y total
    pruebas: list[dict] = [{campo: alt} for campo, vs in variantes.items() for alt in vs]
    folios = _unicos([ticket.get("folio"), *cands.get("folio", [])])
    totales = _unicos([ticket.get("total"), *cands.get("total", [])])
    base = (str(folios[0]) if folios else "", str(totales[0]) if totales else "")
    for total in totales:
        for folio in folios:
            if (str(folio), str(total)) != base:
                pruebas.append({"folio": folio, "total": total})

    intentos, ultimo = 1, res
    for cambio in pruebas:
        if intentos >= max_intentos:
            ultimo.bitacora.append(f"se probaron {intentos} combinaciones sin que el portal reconociera el ticket")
            return ultimo
        intentos += 1
        r = facturar(receta, {**ticket, **cambio}, perfil, **kw)
        r.bitacora.insert(0, "candidato: " + " ".join(f"{k}={v}" for k, v in cambio.items()))
        if not no_reconocido(r):
            if monto_prop is not None:
                r.datos.setdefault("total_usado", f"{monto_prop:.2f}")
            if "folio" in cambio:
                r.datos["folio_usado"] = str(cambio["folio"])
                r.datos["total_usado"] = str(cambio["total"])
            otros = {k: v for k, v in cambio.items() if k not in ("folio", "total")}
            if otros:
                r.datos["campos_usados"] = otros
            return r
        ultimo = r
    return ultimo
