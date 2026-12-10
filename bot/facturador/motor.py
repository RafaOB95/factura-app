"""
Motor de recetas: ejecuta en un navegador los pasos de una receta YAML para pedir una factura.

No usa IA. Una receta describe, para un proveedor de portal, qué campos llenar,
en qué orden y con qué datos del ticket y del perfil fiscal.

Por seguridad, nada dentro del bloque `emitir` se ejecuta salvo que se pida
explícitamente (emitir=True): una factura emitida no se puede corregir ni cancelar.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from playwright.sync_api import Page, sync_playwright, TimeoutError as PWTimeout

# --------------------------------------------------------------------------- resultados


class PortalError(Exception):
    """El portal rechazó algo (ticket no encontrado, datos inválidos...)."""


class RequiereUsuario(Exception):
    """El portal pide algo que solo una persona puede hacer (CAPTCHA, verificación)."""


class RecetaIncompleta(Exception):
    """La receta llegó a un paso que todavía no conocemos."""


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

FILTROS = {
    "sin_diagonal": lambda v: str(v).replace("/", ""),
    "sin_espacios": lambda v: re.sub(r"\s+", "", str(v)),
    "sin_guiones": lambda v: str(v).replace("-", ""),
    "mayus": lambda v: str(v).upper(),
    "monto2": lambda v: f"{float(v):.2f}",
    "entero_si_cabe": lambda v: (str(int(float(v))) if float(v).is_integer() else f"{float(v):.2f}"),
    "fecha_dmy": lambda v: datetime.strptime(str(v), "%Y-%m-%d").strftime("%d/%m/%Y"),
    "fecha_ymd_diagonal": lambda v: datetime.strptime(str(v), "%Y-%m-%d").strftime("%Y/%m/%d"),
    "fecha_iso": lambda v: str(v),
    "dia": lambda v: str(datetime.strptime(str(v), "%Y-%m-%d").day),   # para calendarios: "10"
    "sin_ceros": lambda v: str(v).lstrip("0") or "0",                  # folio 000000031019 → 31019
    "ultimos7": lambda v: re.sub(r"\D", "", str(v))[-7:],
    "rfc_base": lambda v: str(v)[:-3],        # Chedraui pide el RFC en dos campos
    "homoclave": lambda v: str(v)[-3:],
    # Para portales que muestran la descripción en vez de la clave del SAT
    "forma_pago_texto": lambda v: {"01": "Efectivo", "02": "Cheque", "03": "Transferencia",
                                   "04": "Tarjeta de crédito", "05": "Monedero electrónico",
                                   "28": "Tarjeta de débito"}.get(str(v), str(v)),
    "regimen_nombre": lambda v: REGIMENES.get(str(v), str(v)),
    "uso_nombre": lambda v: USOS_CFDI.get(str(v), str(v)),
}

REGIMENES = {
    "601": "General de Ley Personas Morales", "603": "Personas Morales con Fines no Lucrativos",
    "605": "Sueldos y Salarios", "606": "Arrendamiento", "608": "Demás ingresos",
    "612": "Actividades Empresariales y Profesionales", "616": "Sin obligaciones fiscales",
    "621": "Incorporación Fiscal", "625": "Plataformas Tecnológicas", "626": "Simplificado de Confianza",
    "607": "Enajenación o Adquisición de Bienes", "610": "Residentes en el Extranjero sin Establecimiento Permanente",
    "611": "Ingresos por Dividendos", "614": "Ingresos por intereses", "615": "Ingresos por obtención de premios",
    "622": "Actividades Agrícolas, Ganaderas, Silvícolas y Pesqueras", "624": "Coordinados",
}
USOS_CFDI = {"G01": "Adquisición de mercancias", "G03": "Gastos en general", "S01": "Sin efectos fiscales",
             "D01": "Honorarios médicos"}

PLANTILLA = re.compile(r"\{([^{}]+)\}")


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
        loc = page.get_by_text(valor, exact=False)
    elif tipo == "placeholder":
        loc = page.get_by_placeholder(valor)
    else:
        loc = page.locator(selector)

    limite = time.time() + timeout
    while time.time() < limite:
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
    return page.inner_text("body")


# --------------------------------------------------------------------------- pasos


def ejecutar_paso(page: Page, paso: dict, ctx: dict, res: Resultado, salida: Path) -> None:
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
        return
    _ejecutar_accion(page, paso, ctx, res, salida)


def _js_seguro(page: Page, codigo: str):
    """Evalúa JS; si la página está a media navegación (postback) cuenta como 'todavía no'."""
    try:
        return page.evaluate(codigo)
    except Exception as e:
        if "context was destroyed" in str(e) or "navigat" in str(e).lower():
            return False
        raise


def _ejecutar_accion(page: Page, paso: dict, ctx: dict, res: Resultado, salida: Path, espera: float = 10) -> None:
    (accion, arg), = paso.items()
    if accion == "clic" and espera != 10:
        localizar(page, resolver(arg, ctx), timeout=espera).click()
        res.bitacora.append("ok clic")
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
            el = localizar(page, sel)
            el.fill(resolver(val, ctx))
            el.dispatch_event("change")
            el.blur()   # muchos portales cargan opciones al salir del campo (p. ej. régimen tras el RFC)

    elif accion == "seleccionar":
        for sel, val in arg.items():
            v = resolver(val, ctx)
            el = localizar(page, sel)
            # Algunos portales llenan el combo después de buscar al cliente: se espera a que aparezca la opción
            limite, elegida = time.time() + 15, None
            while True:
                opciones = el.evaluate("s => [...s.options].map(o => [o.value, o.text])")
                elegida = elegir_opcion(opciones, v)
                if elegida is not None or time.time() > limite:
                    break
                time.sleep(0.5)
            if elegida is None:
                visibles = ", ".join(o[1].strip()[:30] for o in opciones[:6]) or "sin opciones"
                raise PortalError(f"el portal no ofrece la opción '{v}' en {sel} (ofrece: {visibles})")
            el.select_option(elegida)

    elif accion == "marcar":
        localizar(page, arg).check()

    elif accion == "clic":
        localizar(page, resolver(arg, ctx)).click()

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

    elif accion == "esperar_js":
        # Espera hasta que la condición sea verdadera (p. ej. que cargue el siguiente formulario)
        codigo, limite = resolver(arg["codigo"], ctx), time.time() + float(arg.get("segundos", 60))
        while not _js_seguro(page, codigo):
            if time.time() >= limite:
                raise PortalError(resolver(arg.get("mensaje", "el portal no terminó de cargar"), ctx))
            time.sleep(1)

    elif accion == "esperar":
        time.sleep(float(arg))

    elif accion == "esperar_texto":
        textos = arg if isinstance(arg, list) else [arg]
        limite = time.time() + 30
        while time.time() < limite:
            t = texto_pagina(page)
            if any(x in t for x in textos):
                return
            time.sleep(0.5)
        raise PortalError(f"el portal no mostró: {textos}")

    elif accion == "error_si_texto":
        t = texto_pagina(page)
        for patron in arg:
            m = re.search(patron, t, re.I)
            if m:
                raise PortalError(m.group(0))

    elif accion == "verificar_texto":
        esperado = resolver(arg, ctx)
        if esperado not in texto_pagina(page):
            raise PortalError(f"el portal no muestra '{esperado}': los datos no cuadran con el ticket")

    elif accion == "verificar_total":
        # El portal debe mostrar el total del ticket en alguna de sus formas (1047.69 / 1,047.69 / 1047,69)
        t = float(resolver("{ticket.total}", ctx))
        formas = {f"{t:.2f}", f"{t:,.2f}", f"{t:.2f}".replace(".", ","),
                  f"{t:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")}
        if t.is_integer():
            formas.add(str(int(t)))
        if not any(f in texto_pagina(page).replace("\u00a0", " ") for f in formas):
            raise PortalError(f"el portal no muestra el total {t:.2f}: los datos no cuadran con el ticket")

    elif accion == "leer":
        # Guarda un dato visible del portal: {folio: "con folio (\\d+) y serie (\\w+)"}
        t = texto_pagina(page)
        for nombre, patron in arg.items():
            m = re.search(patron, t)
            if m:
                res.datos[nombre] = " ".join(m.groups()) if m.groups() else m.group(0)

    elif accion == "captcha":
        # Si aparece un CAPTCHA visible, el motor se detiene y la app se lo muestra al usuario.
        for sel in (arg if isinstance(arg, list) else [arg]):
            try:
                localizar(page, sel, timeout=1)
            except RecetaIncompleta:
                continue
            raise RequiereUsuario("el portal pide un CAPTCHA: lo debe resolver el usuario")

    elif accion == "captcha_usuario":
        # CAPTCHA de imagen que resuelve una PERSONA: se le muestra la imagen en la app y escribe el código.
        # El motor no intenta leerlo. Sin quien responda (o si no responde a tiempo), se detiene.
        img = localizar(page, arg["imagen"])
        png = img.screenshot()
        imagen_path = salida / "captcha.png"
        imagen_path.write_bytes(png)
        res.captura = str(imagen_path)
        pedir = ctx.get("_pedir_captcha")
        codigo = pedir(png) if pedir else None
        if not codigo:
            raise RequiereUsuario("el portal pide un código de seguridad: lo debe escribir el usuario")
        localizar(page, arg["campo"]).fill(codigo.strip())

    elif accion == "pendiente":
        raise RecetaIncompleta(arg)

    elif accion == "descargar":
        for nombre, spec in arg.items():
            destino = salida / resolver(nombre, ctx)
            modo = spec.get("modo", "enlace")
            el = localizar(page, spec["selector"])
            if modo == "enlace":
                # Descarga con la misma sesión del navegador, sin abrir el visor de PDF.
                href = el.get_attribute("href")
                r = page.request.get(_url_abs(page, href))
                if not r.ok:
                    raise PortalError(f"descarga fallida ({r.status}) de {nombre}")
                destino.write_bytes(r.body())
            elif modo == "popup":
                # El botón abre una ventana nueva con el archivo (p. ej. enlace firmado de S3)
                with page.context.expect_page(timeout=30_000) as nueva:
                    el.click()
                url = nueva.value.url
                nueva.value.close()
                r = page.request.get(url)
                if not r.ok:
                    raise PortalError(f"descarga fallida ({r.status}) de {nombre}")
                destino.write_bytes(r.body())
            elif modo == "src":
                # El archivo ya está en la página: iframe/embed con src blob: o data: (p. ej. PDF en pantalla)
                b64 = page.evaluate("""async el => {
                    const src = el.src || el.data || el.href;
                    const b = await (await fetch(src)).blob();
                    const u = new Uint8Array(await b.arrayBuffer());
                    let s = ''; for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode(...u.subarray(i, i + 0x8000));
                    return btoa(s);
                }""", el.element_handle())
                import base64
                destino.write_bytes(base64.b64decode(b64))
            else:
                with page.expect_download(timeout=60_000) as d:
                    el.click()
                d.value.save_as(destino)
            res.archivos.append(str(destino))

    else:
        raise RecetaIncompleta(f"acción desconocida en la receta: {accion}")

    res.bitacora.append(f"ok {accion}")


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


def _url_abs(page: Page, href: str) -> str:
    return page.evaluate("h => new URL(h, location.href).href", href)


# --------------------------------------------------------------------------- receta completa


def cargar_receta(ruta: Path) -> dict:
    return yaml.safe_load(Path(ruta).read_text(encoding="utf-8"))


def facturar(receta: dict, ticket: dict, perfil: dict, *, emitir: bool = False,
             salida: Path = Path("facturas"), headless: bool = True,
             variables: dict | None = None, pedir_captcha=None, permitir_borrador: bool = False,
             paciencia: float = 1) -> Resultado:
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
    ctx = {"ticket": ticket, "perfil": perfil, **receta.get("variables", {}), **(variables or {}),
           "_pedir_captcha": pedir_captcha, "hoy": datetime.now().strftime("%Y-%m-%d"),
           "_timeout_carga": min(receta.get("timeout_carga", 60) * paciencia, 180)}

    if receta.get("estado") == "borrador" and emitir and not permitir_borrador:
        res.estado, res.mensaje = "incompleta", "receta en borrador: no se permite emitir"
        return res


    with sync_playwright() as p:
        nav = p.chromium.launch(headless=headless)
        contexto = nav.new_context(accept_downloads=True, locale="es-MX")
        page = contexto.new_page()
        page.set_default_timeout(min(receta.get("timeout", 20) * paciencia, 90) * 1000)
        try:
            for paso in receta["pasos"]:
                ejecutar_paso(page, paso, ctx, res, salida)

            if not emitir:
                res.estado = "simulado"
                res.mensaje = "todo listo; se detuvo antes de emitir (usa emitir=True para generar la factura)"
                return res

            res.fase = "emitir"
            for paso in receta.get("emitir", []):
                ejecutar_paso(page, paso, ctx, res, salida)
            res.estado, res.mensaje = "emitido", "factura generada"

        except RequiereUsuario as e:
            res.estado, res.mensaje = "requiere_usuario", str(e)
        except PortalError as e:
            res.estado, res.mensaje = "rechazado", str(e)
        except RecetaIncompleta as e:
            res.estado, res.mensaje = "incompleta", str(e)
        except PWTimeout as e:
            res.estado, res.mensaje = "error", ("el portal del comercio está muy lento o caído; "
                                                f"lo reintentamos solos ({str(e).splitlines()[0][:120]})")
        except Exception as e:   # error del navegador o de un paso js: nunca dejar el resultado sin estado
            res.estado, res.mensaje = "error", f"{type(e).__name__}: {str(e)[:300]}"
        finally:
            if res.estado not in ("simulado", "emitido") and not (res.estado == "requiere_usuario" and res.captura):
                cap = salida / f"error_{nombre}_{int(time.time())}.png"
                try:
                    page.screenshot(path=str(cap), full_page=True)
                    res.captura = str(cap)
                except Exception:
                    pass
            nav.close()
    return res


def _unicos(valores) -> list:
    vistos, salida = set(), []
    for v in valores:
        if v not in (None, "") and str(v) not in vistos:
            vistos.add(str(v))
            salida.append(v)
    return salida


def facturar_probando(receta: dict, ticket: dict, perfil: dict, *, max_intentos: int = 4, **kw) -> Resultado:
    """
    Como `facturar`, pero si el portal no reconoce el ticket prueba los demás valores candidatos
    (otros números impresos, otra lectura del total). El portal es el validador: la búsqueda es de solo
    lectura y ocurre antes del punto de no retorno, así que reintentar con otro valor es seguro.

    La receta activa esto con `rechazo_candidato: "<texto del error del portal>"`.
    Los candidatos viven en ticket["candidatos"] = {"folio": [...], "total": [...]} (ver cruce.py).
    """
    res = facturar(receta, ticket, perfil, **kw)
    patron = receta.get("rechazo_candidato")
    cands = (ticket or {}).get("candidatos") or {}

    def no_reconocido(r: Resultado) -> bool:
        return bool(patron) and r.estado == "rechazado" and r.fase == "preparar" \
            and re.search(patron, r.mensaje or "", re.I) is not None

    if not no_reconocido(res) or not cands:
        return res

    folios = _unicos([ticket.get("folio"), *cands.get("folio", [])])
    totales = _unicos([ticket.get("total"), *cands.get("total", [])])
    intentados = {(str(folios[0]) if folios else "", str(totales[0]) if totales else "")}
    intentos, ultimo = 1, res
    for total in totales:
        for folio in folios:
            clave = (str(folio), str(total))
            if clave in intentados:
                continue
            if intentos >= max_intentos:
                ultimo.bitacora.append(f"se probaron {intentos} combinaciones sin que el portal reconociera el ticket")
                return ultimo
            intentados.add(clave)
            intentos += 1
            r = facturar(receta, {**ticket, "folio": folio, "total": total}, perfil, **kw)
            r.bitacora.insert(0, f"candidato: folio={folio} total={total}")
            if not no_reconocido(r):
                r.datos["folio_usado"] = str(folio)
                r.datos["total_usado"] = str(total)
                return r
            ultimo = r
    return ultimo
