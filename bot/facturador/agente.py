"""
Agente para portales que el bot todavía no conoce.

Claude (API de Anthropic) mira la página como texto, decide qué llenar y en qué hacer clic.
Cada acción se convierte en un paso de receta del motor y se ejecuta con el motor, así que lo
que el agente hace una vez queda grabado como receta y la siguiente vez se repite SIN IA.

Reglas de seguridad (las mismas del motor):
  - En modo simulación el agente se detiene justo antes del botón que genera la factura.
  - Solo emite cuando el usuario ya autorizó (emitir=True).
  - Los datos del cliente se escriben con plantillas ({perfil.rfc}, {ticket.total}...), nunca a mano,
    para que la receta aprendida sirva para cualquier usuario y no filtre datos de uno a otro.
  - Los CAPTCHA de imagen los resuelve el usuario en la app; los de casilla (reCAPTCHA) → manual.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from playwright.sync_api import sync_playwright, Error as PWError, TimeoutError as PWTimeout

from . import motor, navegador
from .motor import Resultado, PortalError, RequiereUsuario, RecetaIncompleta

MODELO = os.environ.get("AGENTE_MODELO", "claude-sonnet-5-5")
MAX_PASOS = int(os.environ.get("AGENTE_MAX_PASOS", "40"))

# --------------------------------------------------------------------------- lo que ve el agente

OBSERVAR_JS = r"""
() => {
  const visible = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const limpio = t => (t || '').replace(/\s+/g, ' ').trim().slice(0, 80);
  const etiqueta = el => {
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return limpio(l.innerText); }
    const l = el.closest('label'); if (l) return limpio(l.innerText);
    if (el.getAttribute('aria-label')) return limpio(el.getAttribute('aria-label'));
    // texto inmediatamente anterior (muchos portales ponen la etiqueta en un <td> o <span> vecino)
    let p = el.previousElementSibling, n = 0;
    while (p && n < 3) { if (limpio(p.innerText)) return limpio(p.innerText); p = p.previousElementSibling; n++; }
    const padre = el.parentElement && el.parentElement.previousElementSibling;
    return padre ? limpio(padre.innerText) : '';
  };
  const unico = sel => { try { return document.querySelectorAll(sel).length === 1; } catch (e) { return false; } };
  const selector = el => {
    if (el.id && !/\d{4,}|^[0-9]/.test(el.id) && unico('#' + CSS.escape(el.id))) return '#' + CSS.escape(el.id);
    const nm = el.getAttribute('name');
    if (nm && unico(`[name="${nm}"]`)) return `name=${nm}`;
    const tag = el.tagName.toLowerCase();
    const txt = limpio(el.innerText || el.value);
    if (['button', 'a'].includes(tag) || el.type === 'button' || el.type === 'submit') {
      if (txt && txt.length < 40) return `texto=${txt}`;
    }
    // ruta CSS con nth-of-type
    const partes = [];
    let e = el;
    while (e && e.nodeType === 1 && e !== document.body) {
      let p = e.tagName.toLowerCase();
      if (e.id && unico('#' + CSS.escape(e.id))) { partes.unshift('#' + CSS.escape(e.id)); break; }
      const hermanos = [...(e.parentElement ? e.parentElement.children : [])].filter(x => x.tagName === e.tagName);
      if (hermanos.length > 1) p += `:nth-of-type(${hermanos.indexOf(e) + 1})`;
      partes.unshift(p);
      e = e.parentElement;
    }
    return partes.join(' > ');
  };
  const els = [...document.querySelectorAll(
    'input, select, textarea, button, a[href], [role=button], [onclick], img[src*="captcha" i], img[id*="captcha" i], img[src^="data:image"], iframe')]
    .filter(visible).filter(el => !(el.tagName === 'INPUT' && el.type === 'hidden'));
  const lista = [];
  els.slice(0, 150).forEach((el, i) => {
    const tag = el.tagName.toLowerCase();
    const d = {ref: 'e' + i, sel: selector(el), tag};
    if (el.type) d.type = el.type;
    const et = etiqueta(el); if (et) d.label = et;
    if (el.placeholder) d.placeholder = limpio(el.placeholder);
    if (tag === 'select') d.opciones = [...el.options].slice(0, 40).map(o => limpio(o.text) + ' [' + o.value + ']');
    else if (['input', 'textarea'].includes(tag) && !['button', 'submit'].includes(el.type)) {
      if (el.type === 'checkbox' || el.type === 'radio') d.marcado = el.checked; else d.valor = limpio(el.value);
    } else if (tag === 'img') d.src = (el.getAttribute('src') || '').slice(0, 60);
    else if (tag === 'iframe') d.src = (el.getAttribute('src') || '').slice(0, 80);
    else d.texto = limpio(el.innerText || el.value || el.title);
    if (tag === 'a') d.href = (el.getAttribute('href') || '').slice(0, 100);
    if (el.disabled) d.deshabilitado = true;
    lista.push(d);
  });
  return {url: location.href, titulo: document.title, texto: (document.body.innerText || '').replace(/\n{3,}/g, '\n\n').slice(0, 3500), elementos: lista};
}
"""


def observar(page) -> dict:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=30_000)
    except PWTimeout:
        pass
    for intento in range(3):
        try:
            return page.evaluate(OBSERVAR_JS)
        except PWError as e:
            # La página siguió navegando (p. ej. a la página de error de Chrome tras una URL que no abre, o un
            # redireccionamiento por JS): se espera a que asiente y se vuelve a leer
            if intento == 2 or "context was destroyed" not in str(e):
                raise
            time.sleep(1)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=10_000)
            except PWTimeout:
                pass


def describir(obs: dict) -> str:
    lineas = [f"URL: {obs['url']}", f"Título: {obs['titulo']}", "", "TEXTO DE LA PÁGINA:", obs["texto"], "",
              "ELEMENTOS (usa el ref):"]
    for e in obs["elementos"]:
        d = {k: v for k, v in e.items() if k not in ("ref", "sel")}
        lineas.append(f"[{e['ref']}] " + json.dumps(d, ensure_ascii=False))
    return "\n".join(lineas)


# --------------------------------------------------------------------------- herramientas

HERRAMIENTAS = [
    {"name": "ir", "description": "Abre una URL.",
     "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
    {"name": "llenar", "description": "Escribe en un campo de texto. 'valor' debe ser una plantilla de los DATOS "
     "(p. ej. '{perfil.rfc}', '{ticket.total|monto2}', '{ticket.fecha|fecha_dmy}') o una constante que sería igual "
     "para cualquier cliente. Usa teclear=true si el campo ignora el texto pegado.",
     "input_schema": {"type": "object", "properties": {
         "ref": {"type": "string"}, "valor": {"type": "string"}, "teclear": {"type": "boolean"}},
         "required": ["ref", "valor"]}},
    {"name": "seleccionar", "description": "Elige una opción de un <select> o de un menú desplegable hecho con JS (role=combobox; el motor lo abre y elige la opción). 'valor' es una plantilla de los DATOS "
     "(p. ej. '{perfil.regimen}', '{perfil.uso_cfdi}', '{ticket.forma_pago_sat|forma_pago_texto}') o una constante "
     "(el value o el texto de la opción). El motor acepta la opción cuyo value sea igual o cuyo texto contenga el valor.",
     "input_schema": {"type": "object", "properties": {"ref": {"type": "string"}, "valor": {"type": "string"}},
                      "required": ["ref", "valor"]}},
    {"name": "marcar", "description": "Marca una casilla o un radio (p. ej. aceptar términos, 'Persona física').",
     "input_schema": {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]}},
    {"name": "clic", "description": "Hace clic en un botón o enlace que NO genera la factura (buscar, validar, "
     "siguiente, continuar, cerrar aviso). Para el botón que genera/timbra la factura usa antes_de_emitir.",
     "input_schema": {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]}},
    {"name": "esperar", "description": "Espera unos segundos a que la página cargue.",
     "input_schema": {"type": "object", "properties": {"segundos": {"type": "number"}}, "required": ["segundos"]}},
    {"name": "dato_del_ticket", "description": "Registra un dato que el portal pide y que está en el TEXTO DEL TICKET "
     "pero no en los DATOS (p. ej. número de tienda, transacción, código de facturación). Da un nombre corto y una "
     "expresión regular (Python) con UN grupo que lo saque del texto del ticket. Después úsalo como '{ticket.nombre}'.",
     "input_schema": {"type": "object", "properties": {
         "nombre": {"type": "string"}, "patron": {"type": "string"}}, "required": ["nombre", "patron"]}},
    {"name": "captcha", "description": "La página muestra un CAPTCHA de imagen (letras/números): se le muestra al "
     "usuario y él escribe el código. ref_imagen = la imagen, ref_campo = donde va el código.",
     "input_schema": {"type": "object", "properties": {
         "ref_imagen": {"type": "string"}, "ref_campo": {"type": "string"}}, "required": ["ref_imagen", "ref_campo"]}},
    {"name": "preguntar_usuario", "description": "El portal pide un dato del CLIENTE que no está en los DATOS ni en el "
     "ticket (p. ej. domicilio fiscal, colonia, número exterior, giro, una opción de lista que no sabes cuál es). "
     "Se le pregunta al cliente en la app y el motor llena los campos con su respuesta; si es un <select>, el cliente "
     "elige de las mismas opciones del portal. refs = los campos a preguntar; motivo = una frase para el cliente.",
     "input_schema": {"type": "object", "properties": {
         "refs": {"type": "array", "items": {"type": "string"}}, "motivo": {"type": "string"}},
         "required": ["refs", "motivo"]}},
    {"name": "ver_pantalla", "description": "Devuelve una captura de la página si el texto no basta para entenderla.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "antes_de_emitir", "description": "Llámalo cuando el portal ya aceptó el ticket y el SIGUIENTE clic "
     "genera/timbra la factura (botón Facturar, Generar factura, Timbrar, Confirmar). ref = ese botón. "
     "resumen = lo que muestra el portal (comercio, total, datos fiscales) para confirmar que todo cuadra.",
     "input_schema": {"type": "object", "properties": {
         "ref": {"type": "string"}, "resumen": {"type": "string"}, "nombre_comercio": {"type": "string"}},
         "required": ["ref", "resumen", "nombre_comercio"]}},
    {"name": "descargar", "description": "Descarga el XML o el PDF de la factura ya emitida.",
     "input_schema": {"type": "object", "properties": {
         "ref": {"type": "string"}, "tipo": {"type": "string", "enum": ["xml", "pdf", "zip"]}},
         "required": ["ref", "tipo"]}},
    {"name": "terminar", "description": "Termina. estado: 'listo' (factura emitida y descargada, o enviada al correo), "
     "'rechazado' (el portal no reconoce el ticket, ya fue facturado o venció; pon el mensaje del portal), "
     "'no_puedo' (falta un dato que no se puede preguntar, reCAPTCHA de casilla, pide crear cuenta, no hay portal...).",
     "input_schema": {"type": "object", "properties": {
         "estado": {"type": "string", "enum": ["listo", "rechazado", "no_puedo"]}, "mensaje": {"type": "string"}},
         "required": ["estado", "mensaje"]}},
]

SISTEMA = """Eres el bot de autofacturación de una app mexicana. Tu trabajo: en el portal de facturación del comercio, \
pedir la factura CFDI 4.0 de un ticket a nombre del cliente y descargar el XML y el PDF.

Cómo trabajar:
- Usa SOLO los DATOS que te doy. Escribe los datos del cliente y del ticket con plantillas ({perfil.rfc}, {ticket.total}...), \
nunca escribiendo el valor a mano: lo que hagas se guarda como receta para otros clientes.
- Filtros disponibles en plantillas: monto2 (2 decimales), entero_si_cabe, fecha_dmy (dd/mm/aaaa), fecha_ymd_diagonal, \
sin_espacios, sin_diagonal, sin_guiones, sin_ceros, mayus, rfc_base, homoclave, regimen_nombre, uso_nombre, forma_pago_texto, dia.
- Si el portal pide un dato del ticket que no está en los DATOS, búscalo en el TEXTO DEL TICKET y regístralo con dato_del_ticket. \
Si no está y es un dato del CLIENTE (domicilio, colonia, una opción que no sabes cuál elegir), usa preguntar_usuario: \
el cliente lo escribe o lo elige en la app. Solo si tampoco se puede preguntar, termina con no_puedo diciendo qué falta.
- Persona física si el RFC del cliente tiene 13 caracteres; moral si tiene 12.
- Cierra avisos de cookies o promociones si estorban. No crees cuentas ni inicies sesión: si el portal lo exige, termina con no_puedo.
- Nunca intentes leer ni saltar un CAPTCHA tú mismo: usa la herramienta captcha (imagen) o termina con no_puedo (casilla reCAPTCHA).
- Antes del clic que genera la factura, revisa que el total del portal sea el del ticket y llama antes_de_emitir.
- Si el portal dice que el ticket no existe, ya se facturó o venció, termina con rechazado y el mensaje del portal.
- Los mensajes de 'terminar' y 'resumen' los lee el cliente final: escríbelos en español sencillo, en una frase, \
como si fueras el servicio de facturación. Nunca menciones IA, modelos, agentes, Claude ni Anthropic.
- Si un clic o un campo no responde, o la página no cambia después de un clic, usa ver_pantalla antes de rendirte \
(puede haber un aviso encima, una lista por elegir o un botón distinto).
- Sé breve: una herramienta por turno, sin explicaciones largas."""


# --------------------------------------------------------------------------- utilidades

def _sin_acentos(s: str) -> str:
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()


def valores_sensibles(ticket: dict, perfil: dict) -> list[str]:
    """Valores del cliente/ticket que NO deben quedar escritos literalmente en una receta."""
    vals = [perfil.get(k) for k in ("rfc", "nombre", "nombres", "apellidos", "cp", "correo")]
    vals += [ticket.get(k) for k in ("folio", "id_venta", "codigo_facturacion", "tc", "tr")]
    if ticket.get("total") not in (None, ""):
        t = float(ticket["total"])
        vals += [f"{t:.2f}", str(t)]
    return [str(v) for v in vals if v not in (None, "") and len(str(v)) >= 3]


def _tiene_literal_sensible(valor: str, sensibles: list[str]) -> str | None:
    if "{" in valor:
        return None
    for s in sensibles:
        if s and s.lower() in valor.lower():
            return s
    return None


def _dominio(url: str | None) -> str | None:
    if not url:
        return None
    m = re.search(r"(?:https?://)?(?:www\.)?([a-z0-9\-\.]+\.[a-z]{2,})", url.lower())
    return m.group(1) if m else None


def aplicar_extraer(receta: dict, ticket: dict) -> dict:
    """Llena datos del ticket que la receta sabe sacar del texto (OCR) del ticket."""
    t = dict(ticket)
    for nombre, patron in (receta.get("extraer") or {}).items():
        if t.get(nombre):
            continue
        m = re.search(patron, t.get("texto", ""), re.I | re.M)
        if m:
            t[nombre] = (m.group(1) if m.groups() else m.group(0)).strip()
    return t


# --------------------------------------------------------------------------- el agente

class Agente:
    """
    cliente: objeto con .messages.create(...) (anthropic.Anthropic o uno falso para pruebas).
    """

    def __init__(self, cliente, *, ticket: dict, perfil: dict, salida: Path,
                 pedir_captcha: Callable[[bytes], str | None] | None = None,
                 log: Callable[[str], None] = print, modelo: str = MODELO, max_pasos: int = MAX_PASOS):
        self.cliente, self.modelo, self.max_pasos = cliente, modelo, max_pasos
        self.ticket, self.perfil, self.salida = dict(ticket), perfil, salida
        self.pedir_captcha, self.log = pedir_captcha, log
        self.sensibles = valores_sensibles(ticket, perfil)
        self.pasos: list[dict] = []        # lo que se grabará como receta (antes de emitir)
        self.pasos_emitir: list[dict] = []  # clic de emitir + descargas
        self.extraer: dict[str, str] = {}
        self.nombre_comercio: str | None = None
        self.sin_total = False      # el portal no enseña ningún importe (ver no_muestra_importes)
        self.ctx = {"ticket": self.ticket, "perfil": perfil, "_pedir_captcha": pedir_captcha,
                    "hoy": time.strftime("%Y-%m-%d")}

    # -- datos que ve el modelo
    def _datos(self) -> str:
        visibles = {k: v for k, v in self.ticket.items() if k not in ("texto", "faltan", "lector", "capturado_por")}
        p = {k: self.perfil.get(k) for k in ("rfc", "nombre", "nombres", "apellidos", "cp", "regimen", "uso_cfdi", "correo")}
        return ("DATOS (plantilla = valor):\n"
                + "\n".join(f"{{perfil.{k}}} = {v}" for k, v in p.items() if v)
                + "\n" + "\n".join(f"{{ticket.{k}}} = {v}" for k, v in visibles.items() if v not in (None, ""))
                + "\n\nTEXTO DEL TICKET (OCR, puede tener errores de lectura):\n" + (self.ticket.get("texto") or "(no disponible)"))

    # -- ejecutar una acción del modelo como paso de receta
    def _paso(self, page, paso: dict, res: Resultado, fase: str):
        motor.ejecutar_paso(page, paso, self.ctx, res, self.salida)
        (self.pasos if fase == "preparar" else self.pasos_emitir).append(paso)

    def _herramienta(self, page, nombre: str, a: dict, refs: dict, res: Resultado, fase: str):
        """Devuelve (texto_para_el_modelo, fin) donde fin es None o ('simulado'|'listo'|'rechazado'|'no_puedo', msg)."""
        def sel(r):
            if r not in refs:
                raise ValueError(f"no existe el ref {r}; vuelve a mirar la página")
            return refs[r]

        if nombre == "ir":
            try:
                self._paso(page, {"ir": a["url"]}, res, fase)
            except PWTimeout:
                raise
            except PWError as e:
                # Una URL adivinada que no existe (DNS, conexión rechazada, certificado) no es el fin: se le dice
                # al modelo para que pruebe otra. Antes tumbaba toda la corrida (14/dic, Santa Teresa).
                raise PortalError(f"esa URL no abre ({str(e).splitlines()[0][:150]}); prueba otra URL "
                                  "de facturación del comercio o termina con no_puedo si no la conoces") from e
        elif nombre in ("llenar", "seleccionar"):
            valor = str(a["valor"])
            lit = _tiene_literal_sensible(valor, self.sensibles)
            if lit:
                return (f"No escribas '{lit}' a mano: usa la plantilla de los DATOS que corresponda.", None)
            motor.resolver(valor, self.ctx)   # valida la plantilla antes de tocar la página
            if nombre == "seleccionar":
                self._paso(page, {"seleccionar": {sel(a["ref"]): valor}}, res, fase)
            elif a.get("teclear"):
                self._paso(page, {"escribir": {sel(a["ref"]): valor}}, res, fase)
            else:
                self._paso(page, {"llenar": {sel(a["ref"]): valor}}, res, fase)
        elif nombre == "marcar":
            el = motor.localizar(page, sel(a["ref"]))
            if el.get_attribute("type") in ("checkbox", "radio"):
                self._paso(page, {"marcar": sel(a["ref"])}, res, fase)
            else:
                self._paso(page, {"clic": sel(a["ref"])}, res, fase)
        elif nombre == "clic":
            self._paso(page, {"clic": sel(a["ref"])}, res, fase)
            time.sleep(1.5)
        elif nombre == "esperar":
            s = min(float(a.get("segundos", 2)), 10)
            self._paso(page, {"esperar": s}, res, fase)
        elif nombre == "dato_del_ticket":
            m = re.search(a["patron"], self.ticket.get("texto", ""), re.I | re.M)
            if not m:
                return ("Ese patrón no encuentra nada en el texto del ticket.", None)
            v = (m.group(1) if m.groups() else m.group(0)).strip()
            self.ticket[a["nombre"]] = v
            self.extraer[a["nombre"]] = a["patron"]
            self.sensibles.append(v) if len(v) >= 3 else None
            return (f"Registrado {{ticket.{a['nombre']}}} = {v}", None)
        elif nombre == "captcha":
            self._paso(page, {"captcha_usuario": {"imagen": sel(a["ref_imagen"]), "campo": sel(a["ref_campo"])}}, res, fase)
        elif nombre == "preguntar_usuario":
            sels = [sel(r) for r in a["refs"]]
            self._paso(page, {"completar_vacios": {"campos": sels, "motivo": a.get("motivo") or "El portal pide estos datos"}},
                       res, fase)
            return ("Listo: el cliente respondió y los campos quedaron llenos.", None)
        elif nombre == "ver_pantalla":
            return ("__captura__", None)
        elif nombre == "antes_de_emitir":
            self.nombre_comercio = a.get("nombre_comercio")
            boton = sel(a["ref"])
            if fase == "preparar":
                res.datos["resumen_portal"] = a.get("resumen", "")
                self.pasos_emitir = [{"clic": boton}]
                return ("", ("simulado", a.get("resumen", "")))
            return ("Ya estás en la fase de emisión: descarga los archivos o termina.", None)
        elif nombre == "descargar":
            if fase != "emitir":
                return ("Todavía no se ha emitido la factura.", None)
            destino = f"factura.{a['tipo']}"
            r = sel(a["ref"])
            el = motor.localizar(page, r)
            href = el.get_attribute("href") or ""
            modo = "enlace" if href and not href.startswith(("javascript", "#")) else "clic"
            # Enlace: se baja con la sesión del navegador; si falla, con fetch dentro de la página;
            # si no es enlace, se espera la descarga al hacer clic.
            modos = ["enlace", "src", "clic"] if modo == "enlace" else ["clic", "popup"]
            for i, m in enumerate(modos):
                try:
                    self._paso(page, {"descargar": {destino: {"selector": r, "modo": m}}}, res, fase)
                    break
                except Exception:
                    if i == len(modos) - 1:
                        raise
            return (f"Descargado {destino}.", None)
        elif nombre == "terminar":
            return ("", (a["estado"], a.get("mensaje", "")))
        else:
            return (f"Herramienta desconocida: {nombre}", None)
        return ("ok", None)

    # -- bucle principal
    def correr(self, page, *, fase: str, url_inicial: str | None, res: Resultado) -> tuple[str, str]:
        if fase == "preparar":
            instruccion = (self.pista + "\n\n" if getattr(self, "pista", None) else "") + (f"Factura este ticket. Portal impreso en el ticket: {url_inicial or '(no viene o no abre; usa ir con la URL de facturación oficial del comercio que conozcas)'}.\n"
                           "Llega hasta justo antes de generar la factura y llama antes_de_emitir.")
        else:
            instruccion = ("El cliente autorizó la factura y ya se hizo clic en el botón para generarla. "
                           "Confirma en la página que se generó, descarga el PDF con descargar (es lo más importante) y, si hay un botón "
                           "claro para el XML, descárgalo también; si el XML no sale a la primera, no insistas. Termina con listo. "
                           "Si el portal solo la envía por correo, termina con listo y dilo en el mensaje.")
        mensajes: list[dict] = [{"role": "user", "content": self._datos() + "\n\n" + instruccion + "\n\n" + describir(obs := observar(page))}]
        refs = {e["ref"]: e["sel"] for e in obs["elementos"]}

        for n in range(self.max_pasos):
            r = self.cliente.messages.create(
                model=self.modelo, max_tokens=1024, tools=HERRAMIENTAS,
                system=[{"type": "text", "text": SISTEMA, "cache_control": {"type": "ephemeral"}}],
                messages=mensajes)
            from . import uso_ia
            uso_ia.de_usage_api("agente", self.modelo, getattr(r, "usage", None))
            mensajes.append({"role": "assistant", "content": r.content})
            usos = [b for b in r.content if getattr(b, "type", None) == "tool_use"]
            if not usos:
                mensajes.append({"role": "user", "content": "Usa una herramienta."})
                continue
            resultados, fin = [], None
            for u in usos:
                self.log(f"[agente] {u.name} {json.dumps(u.input, ensure_ascii=False)[:160]}")
                try:
                    texto, fin = self._herramienta(page, u.name, u.input, refs, res, fase)
                except motor.CaptchaIncorrecto:
                    self.captcha_fallos = getattr(self, "captcha_fallos", 0) + 1
                    self.ctx["_captcha_fallos"] = self.captcha_fallos
                    if self.captcha_fallos >= 3:
                        return ("requiere_usuario", "el código de seguridad no coincidió 3 veces: toca «Resolver código» "
                                                    "para intentarlo con una imagen nueva")
                    texto, fin = ("El portal dijo que el código de seguridad es incorrecto. Si muestra una imagen nueva, "
                                  "vuelve a usar la herramienta captcha; si regresó al inicio, repite los pasos."), None
                except (PortalError, RecetaIncompleta, ValueError, PWTimeout) as e:
                    texto, fin = f"Falló: {str(e)[:300]}", None
                except RequiereUsuario as e:
                    return ("requiere_usuario", str(e))
                if fin:
                    return fin
                if texto == "__captura__":
                    img = base64.b64encode(page.screenshot()).decode()
                    contenido = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img}}]
                else:
                    obs = observar(page)
                    refs = {e["ref"]: e["sel"] for e in obs["elementos"]}
                    contenido = (texto + "\n\n" if texto and texto != "ok" else "") + describir(obs)
                resultados.append({"type": "tool_result", "tool_use_id": u.id, "content": contenido})
            # Solo la observación más reciente va completa: las anteriores se resumen para ahorrar tokens
            for m in mensajes:
                if m["role"] == "user" and isinstance(m["content"], list):
                    for b in m["content"]:
                        c = b.get("content") if isinstance(b, dict) else None
                        if b.get("type") == "tool_result" and (not isinstance(c, str) or len(c) > 400):
                            b["content"] = "(página anterior omitida)"
            mensajes.append({"role": "user", "content": resultados})
        return ("no_puedo", "no pudimos completar la factura en el portal del comercio")

    # -- receta grabada
    def receta(self, estado: str, url_inicial: str | None) -> dict:
        pasos = list(self.pasos)
        if url_inicial and not (pasos and "ir" in pasos[0]):
            pasos.insert(0, {"ir": url_inicial})
        if self.sin_total:   # exigir un total que el portal nunca enseña haría fallar la receta siempre
            pasos = [x for x in pasos if "verificar_total" not in x]
        elif not any("verificar_total" in x for x in pasos):
            pasos.append({"verificar_total": True})   # candado antes de emitir al repetir la receta
        return {**({"total_no_se_muestra": True} if self.sin_total else {}), "nombre": f"aprendida_{_dominio(url_inicial) or 'portal'}", "estado": estado,
                "origen": "agente", "portal": url_inicial, "extraer": dict(self.extraer),
                "pasos": pasos, "emitir": list(self.pasos_emitir)}


_PALABRAS_INTERNAS = re.compile(r"\b(claude|anthropic|ia|inteligencia artificial|agente|modelo|llm|bot)\b", re.I)


def mensaje_para_cliente(msg: str, estado: str) -> str:
    """El cliente nunca ve cómo está hecho el servicio por dentro."""
    msg = (msg or "").strip()
    if not msg or _PALABRAS_INTERNAS.search(msg):
        return {"rechazado": "el portal del comercio no aceptó el ticket",
                "requiere_usuario": "el portal pide un dato que debes escribir tú"}.get(
            estado, "no pudimos completar la factura en el portal del comercio; la revisaremos")
    return msg[:300]


# Portales de facturación de cadenas conocidas, por si la URL del ticket se leyó mal o no viene impresa.
PORTALES = {
    "san pablo": "https://www.farmaciasanpablo.com.mx/electronic-billing",
    "farmacias guadalajara": "https://www.farmaciasguadalajara.com/facturacion",
    "farmacia del ahorro": "https://www.fahorro.com/facturacion",
    "soriana": "https://www.soriana.com/facturacion",
    "home depot": "https://www.homedepot.com.mx/facturacion",
    "costco": "https://www3.costco.com.mx/facturacion",
    "7-eleven": "https://www.7-eleven.com.mx/facturacion",
    "liverpool": "https://facturacion.liverpool.com.mx",
}


def portal_conocido(ticket: dict) -> str | None:
    nombre = (ticket.get("comercio") or "").lower() + " " + (ticket.get("texto") or "")[:300].lower()
    return next((u for k, u in PORTALES.items() if k in nombre), None)


def _dominio_base(host: str) -> str:
    """El dominio registrado, sin subdominios: webportal.edicomgroup.com → edicomgroup.com; cw.pos.mx → pos.mx."""
    p = host.lower().split(".")
    return ".".join(p[-3:] if len(p) > 2 and p[-2] in ("com", "org", "net", "gob", "edu") and len(p[-1]) == 2 else p[-2:])


@lru_cache(maxsize=1)
def hosts_conocidos() -> frozenset[str]:
    """Direcciones de portales que nuestras recetas ya usan."""
    base = Path(__file__).resolve().parent
    textos = [f.read_text(encoding="utf-8") for f in [*base.glob("recetas/*.yaml"), *base.glob("celular/*.yaml"),
                                                       base / "comercios.yaml"]]
    return frozenset(re.findall(r"https?://([a-z0-9][a-z0-9.\-]*\.[a-z]{2,})", "\n".join([*textos, *PORTALES.values()]).lower()))


def direcciones_parecidas(url: str | None) -> list[str]:
    """La dirección del ticket no abre: ¿cuál pudo ser? Primero los servidores que ya conocemos de esa misma
    plataforma y luego el mismo sin los dígitos que sobran (Six Flags, 30/dic/2026: «webportal01» en vez de
    «webportal», la que ya usábamos con Cinemex y American Eagle).
    Solo cambia el subdominio: nunca otro dominio, porque ahí se escriben los datos fiscales del cliente."""
    u = urlsplit(url or "")
    host = (u.hostname or "").lower()
    if "." not in host or re.fullmatch(r"[\d.]+", host):
        return []
    base = _dominio_base(host)
    sub = host[:-len(base)].rstrip(".")
    conocidos = sorted((h for h in hosts_conocidos() if _dominio_base(h) == base),
                       key=lambda h: (-SequenceMatcher(None, h, host).ratio(), h))
    limpios = [re.sub(r"\d+(?=\.|$)", "", sub), re.sub(r"(?:^|(?<=\.))\d+", "", sub)] if sub else []
    hosts = [*conocidos, *(f"{s}.{base}" for s in limpios if s.strip("."))]
    return [urlunsplit((u.scheme or "https", h, u.path, u.query, "")) for h in dict.fromkeys(hosts) if h != host][:4]


# Lo que el lector confunde en una foto (en una dirección casi siempre la buena es la letra)
CONFUSIONES = (("1", "l"), ("1", "i"), ("0", "o"), ("5", "s"), ("8", "b"), ("rn", "m"), ("vv", "w"))
SUBDOMINIOS = ("facturacion", "factura", "facturas", "facturacionelectronica", "facturaelectronica", "cfdi")
MAX_DIRECCIONES, SEGUNDOS_DIRECCIONES = 24, 90


def _lecturas(s: str) -> list[str]:
    """Otras formas de leer el mismo texto: 0xx0 → oxxo, webporta1 → webportal."""
    todas = s
    for a, b in (("1", "l"), ("0", "o"), ("5", "s"), ("8", "b"), ("rn", "m"), ("vv", "w")):
        todas = todas.replace(a, b)
    return [x for x in dict.fromkeys([*(s.replace(a, b) for a, b in CONFUSIONES), todas]) if x != s]


def direcciones_probables(url: str | None) -> list[str]:
    """Combinaciones para un portal que no conocemos, de la más a la menos probable: otra lectura de las letras, con y
    sin «www», la carpeta de arriba o la portada, y los subdominios que se usan para facturar. Al final, otra lectura
    del dominio mismo (esas solo se aceptan si la página nombra al comercio)."""
    u = urlsplit(url or "")
    host = (u.hostname or "").lower()
    if "." not in host or re.fullmatch(r"[\d.]+", host):
        return []
    base = _dominio_base(host)
    sub = host[:-len(base)].rstrip(".")

    def arma(h, ruta=u.path, query=u.query, esquema=None):
        return urlunsplit((esquema or u.scheme or "https", h, ruta, query, ""))
    partes = [x for x in u.path.split("/") if x]
    carpetas = ["/" + "/".join(partes[:n]) + "/" for n in range(len(partes) - 1, 0, -1)] + ["/"]
    salida = [arma(f"{x}.{base}") for x in _lecturas(sub)]
    salida.append(arma(base if sub == "www" else f"www.{base}" if not sub else f"{sub}.{base}",
                       esquema=None if sub in ("", "www") else "http" if u.scheme == "https" else "https"))
    salida += [arma(host, r, "") for r in carpetas]
    salida += [arma(f"{x}.{base}", "/", "") for x in SUBDOMINIOS]
    salida += [arma(f"www.{base}", "/facturacion", ""), arma(f"www.{base}", "/", "")]
    nombre, _, fin = base.partition(".")
    otros = [f"{x}.{fin}" for x in _lecturas(nombre)]
    otros += [f"{nombre}.{f}" for f in ("com.mx", "mx", "com") if f != fin]
    sub = (_lecturas(sub) or [sub])[-1]      # si el dominio se leyó mal, el subdominio también pudo leerse mal
    salida += [arma(f"{sub}.{o}" if sub else o) for o in otros]
    return [x for x in dict.fromkeys(salida) if x != url]


def _texto_cargado(page, segundos: float = 4) -> str:
    """El texto y el título de la página; espera un poco porque muchos portales lo pintan después de abrir."""
    limite = time.time() + segundos
    while True:
        try:
            t = f"{page.title()}\n{motor.texto_pagina(page)}"
        except Exception:
            t = ""
        if ES_FACTURACION.search(t) or time.time() > limite:
            return t
        time.sleep(0.5)


ES_FACTURACION = re.compile(r"factura|cfdi|\brfc\b|n[uú]mero de ticket", re.I)
NO_ES_PAGINA = re.compile(r"\b404\b|not found|p[aá]gina no (encontrada|existe)|no se encontr[oó] la p[aá]gina|"
                          r"dominio .{0,20}(en|a la) venta|domain .{0,20}for sale", re.I)
GENERICAS = {"estacion", "servicio", "servicios", "tienda", "tiendas", "restaurante", "cafeteria", "farmacia", "farmacias",
             "estacionamiento", "centro", "comercial", "plaza", "mexico", "grupo", "sucursal", "hotel", "super"}


def nombra_al_comercio(texto: str, ticket: dict) -> bool:
    """La página dice el RFC del emisor o el nombre del comercio (sin contar palabras comunes como «tienda»)."""
    def limpio(x):
        return unicodedata.normalize("NFKD", str(x or "")).encode("ascii", "ignore").decode().lower()
    t, rfc = limpio(texto), limpio(ticket.get("rfc_emisor"))
    if len(rfc) >= 12 and rfc in t:
        return True
    palabras = [w for w in re.findall(r"[a-z0-9]{3,}", limpio(ticket.get("comercio"))) if w not in GENERICAS]
    return any(len(w) > 3 for w in palabras) and all(re.search(rf"\b{w}\b", t) for w in palabras)


def corregir_direccion(page, url: str, ticket: dict | None = None, log=print, releer=None) -> str | None:
    """La dirección del ticket no abrió: busca la correcta. Primero se vuelve a leer en la foto (`releer`), luego las que
    ya conocemos (de esa plataforma o de la cadena) y al final combinaciones probables de lo que dice la foto, hasta dar
    con una que sea de facturación; None si ninguna."""
    from .celular import firma_antibot
    # Si lo que salió fue un bloqueo del portal no se anda buscando por dónde entrar: solo se revisa si la dirección
    # estaba mal escrita contra las que ya usamos.
    try:
        bloqueo = firma_antibot(motor.texto_pagina(page), page.title())
    except Exception:
        bloqueo = None
    en_la_foto = []
    if releer:
        try:
            en_la_foto = [x for x in releer(url) or [] if x]
        except Exception as e:
            log(f"[agente] no se pudo releer la dirección en la foto: {type(e).__name__}: {str(e)[:150]}")
    leidas = [*en_la_foto, url]      # manda lo que se ve en la foto; la primera lectura queda al final
    impresos = {_dominio_base((urlsplit(x).hostname or "").lower()) for x in leidas}
    parecidas = [y for x in leidas for y in direcciones_parecidas(x)]
    probables = [] if bloqueo else [y for x in leidas for y in direcciones_probables(x)]
    candidatas = [*en_la_foto, *parecidas, portal_conocido(ticket or {}), *probables]
    limite, respaldo = time.time() + SEGUNDOS_DIRECCIONES, None
    for otra in [x for x in dict.fromkeys(candidatas) if x and x != url][:MAX_DIRECCIONES]:
        if time.time() > limite:
            break
        try:
            if not url_responde(page, otra, espera=12):
                continue
        except PortalLento:
            continue
        host = urlsplit(otra).hostname
        if host in hosts_conocidos():
            log(f"[agente] {url} no abre; la buena es {otra}")
            return otra
        texto = _texto_cargado(page)
        if NO_ES_PAGINA.search(texto[:600]) or firma_antibot(texto):
            continue
        if _dominio_base(host) not in impresos and not nombra_al_comercio(texto, ticket or {}):
            continue      # otro dominio que no dice ser del comercio: ahí no se escriben los datos del cliente
        if ES_FACTURACION.search(texto):
            log(f"[agente] {url} no abre; se encontró {otra}")
            return otra
        respaldo = respaldo or otra      # abre, pero no habla de facturas (la portada): sirve para buscar desde ahí
    if respaldo:
        log(f"[agente] {url} no abre; se busca desde {respaldo}")
    return respaldo


class PortalLento(Exception):
    """El portal existe pero no terminó de cargar: se reintenta más tarde, nunca se descarta la URL."""


def url_responde(page, url: str, espera: float = 60) -> bool:
    """True si abre; False si no existe o da error (URL mal leída). Si solo tarda, lanza PortalLento."""
    for intento in range(2):
        try:
            r = page.goto(url, wait_until="domcontentloaded", timeout=espera * 1000)
            return r is None or r.status < 400
        except PWTimeout:
            continue          # lento, no inexistente: segundo intento
        except Exception:
            return False      # DNS, conexión rechazada, certificado...
    raise PortalLento(f"el portal {_dominio(url) or url} está muy lento o caído; lo reintentamos solos")


def total_cuadra(page, ticket: dict) -> bool:
    """¿El portal muestra el total del ticket? (1047.69, 1,047.69 o 1047,69)"""
    if ticket.get("total") in (None, ""):
        return False
    texto = page.inner_text("body").replace("\u00a0", " ")
    formas = set().union(*(motor.formas_importe(v) for v in motor.totales_aceptables(ticket)))
    return any(f in texto for f in formas)


# $12, 1,047.69 o 1047,69; no cuenta «regla 2.7.1.21» ni fechas
IMPORTE = re.compile(r"\$\s*\d|(?<![\d.,])\d{1,3}(?:,?\d{3})*[.,]\d{2}(?![\d]|[.,]\d)")
# Datos del ticket que no bastan para saber CUÁL ticket es
NO_IDENTIFICAN = {"total", "total_facturable", "monto_a_facturar", "fecha", "hora", "comercio", "sucursal", "tienda",
                  "sucursal_codigo", "caja", "reg", "forma_pago_sat", "portal", "rfc_emisor"}


def no_muestra_importes(page, ag: "Agente") -> bool:
    """El portal ya aceptó el ticket por su número pero no enseña NINGÚN importe (McDonald's, Starbucks, Domino's,
    Ferrioni): no hay total que comparar. Es la misma excepción que las recetas declaran con total_no_se_muestra.
    Si aparece cualquier importe y no es el del ticket, NO aplica: no se emite."""
    if not ag.ctx.get("_rfc_capturado"):
        return False
    campos = set(re.findall(r"\{\s*ticket\.([A-Za-z_]\w*)", json.dumps(ag.pasos, ensure_ascii=False)))
    if not campos - NO_IDENTIFICAN:
        return False
    return not IMPORTE.search(motor.texto_pagina(page))


SIN_IA = re.compile(r"usage limit|hit your .{0,20}limit|limit reached|rate.?limit|overloaded|credit balance|"
                    r"oauth token has expired|invalid api key", re.I)


def facturar_con_agente(cliente, ticket: dict, perfil: dict, *, pista: str | None = None, vivo=None,
                        **kw) -> tuple[Resultado, dict | None, str | None]:
    """Ver `_facturar_con_agente`. Si sale una verificación para una persona, puede cambiar de navegador; ahí vuelve a
    empezar, y se le dice lo que ya había hecho para que no lo tenga que descubrir otra vez."""
    hechos: list[dict] = []

    def correr(remoto: bool, cambiar: bool):
        ya = ("La página se volvió a abrir en otro navegador, sin nada lleno. Antes ya habías hecho esto y funcionó, "
              f"repítelo: {json.dumps(hechos, ensure_ascii=False, default=str)[:3000]}") if hechos else None
        return _facturar_con_agente(cliente, ticket, perfil, pista="\n".join(x for x in (pista, ya) if x) or None,
                                    vivo=vivo, remoto=remoto, cambiar=cambiar, hechos=hechos, **kw)
    if not navegador.cambio_listo(con_ia=True):
        return correr(remoto=False, cambiar=False)
    return motor.con_cambio_de_navegador(correr, vivo)


def _facturar_con_agente(cliente, ticket: dict, perfil: dict, *, emitir: bool, salida: Path,
                         receta_previa: dict | None = None, headless: bool = True,
                         pedir_captcha=None, log=print,
                         autorizar: Callable[[], bool] | None = None, paciencia: float = 1,
                         preguntar=None, respuestas: dict | None = None, guardar_perfil=None,
                         verificado: bool = False, pista: str | None = None,
                         vivo=None, releer_direccion=None, remoto: bool = False, cambiar: bool = False,
                         hechos: list | None = None) -> tuple[Resultado, dict | None, str | None]:
    """
    Devuelve (resultado, receta_aprendida, nombre_comercio).

    emitir=False: el agente navega y se detiene antes de emitir → estado 'simulado' + receta con pasos.
    emitir=True:  repite los pasos de receta_previa con el motor (sin IA), hace clic en emitir y el agente
                  descarga los archivos → estado 'emitido' + receta completa.
    """
    salida.mkdir(parents=True, exist_ok=True)
    res = Resultado(estado="error", receta="agente")
    url = ticket.get("portal")
    if url and not url.startswith("http"):
        url = "https://" + url.lstrip("/")
    ag = Agente(cliente, ticket=aplicar_extraer(receta_previa or {}, ticket), perfil=perfil, salida=salida,
                pedir_captcha=pedir_captcha, log=log)
    ag.extraer.update((receta_previa or {}).get("extraer") or {})
    nombre = None
    with sync_playwright() as p:
        nav, contexto = navegador.abrir(p, {}, headless=headless, remoto=remoto)
        navegador.poner_limite(nav, vivo)
        page = contexto.new_page()
        page.set_default_timeout(min(45 * paciencia, 90) * 1000)
        ag.ctx["_timeout_carga"] = min(60 * paciencia, 180)
        ag.ctx["_preguntar"], ag.ctx["_respuestas"] = preguntar, dict(respuestas or {})
        ag.ctx["_guardar_perfil"] = guardar_perfil
        ag.ctx["_verificado"] = verificado
        ag.ctx["_vivo"] = vivo
        ag.ctx["_cambiar_navegador"] = cambiar
        ag.pista = pista   # receta que falló / intentos anteriores: para no repetir lo mismo
        motor.escuchar_dialogos(page, ag.ctx)
        try:
            if not emitir:
                # La URL impresa puede venir mal leída: si no abre, se vuelve a leer en la foto y se busca la correcta
                # (las que ya conocemos de esa plataforma o de la cadena, y combinaciones probables)
                if url and not url_responde(page, url, espera=min(60 * paciencia, 180)):
                    otra = corregir_direccion(page, url, ag.ticket, log, releer_direccion)
                    if otra:
                        res.bitacora.append(f"la dirección del ticket no abre ({url}); se usó {otra}")
                        ag.ticket["portal"] = res.datos["portal_corregido"] = otra
                    else:
                        log(f"[agente] {url} no abre; se busca el portal de la cadena")
                    url = otra
                if not url:
                    url = portal_conocido(ticket)
                if url:
                    ag._paso(page, {"ir": url}, res, "preparar")
                estado, msg = ag.correr(page, fase="preparar", url_inicial=url, res=res)
                nombre = ag.nombre_comercio
                if estado == "simulado":
                    url_rec = url or (ag.pasos[0].get("ir") if ag.pasos else None)
                    res.estado, res.mensaje = "simulado", "el portal reconoce el ticket: listo para facturar"
                    cuadra = total_cuadra(page, ticket)
                    if not cuadra and no_muestra_importes(page, ag):
                        ag.sin_total = ag.ctx["_total_no_se_muestra"] = True
                        log("[agente] el portal no muestra importes; el ticket ya fue localizado por su número")
                    # Emisión automática en la MISMA sesión (sin repetir CAPTCHA), solo si el total cuadra
                    if autorizar and (cuadra or ag.sin_total) and autorizar():
                        motor.verificar_antes_de_emitir(page, ag.ctx, res)
                        motor.antes_de_emitir_en(nav, ag.ctx)
                        res.fase = "emitir"
                        ag._paso(page, ag.pasos_emitir[0], res, "emitir")
                        ag.pasos_emitir = ag.pasos_emitir[:1]
                        time.sleep(3)
                        estado, msg = ag.correr(page, fase="emitir", url_inicial=url, res=res)
                        if estado == "listo":
                            res.estado, res.mensaje = "emitido", mensaje_para_cliente(msg, "emitido") if msg else "factura generada"
                            rec = ag.receta("aprendida", url_rec)
                            rec["nombre_comercio"] = nombre
                            return res, rec, nombre
                        res.estado = "rechazado" if estado == "rechazado" else "incompleta"
                        res.mensaje = mensaje_para_cliente(msg, res.estado)
                        return res, None, nombre
                    return res, ag.receta("simulada", url_rec), nombre
                res.estado = {"rechazado": "rechazado", "requiere_usuario": "requiere_usuario"}.get(estado, "incompleta")
                res.mensaje = mensaje_para_cliente(msg, res.estado)
                return res, None, nombre

            # Emisión: repetir lo aprendido sin IA y dar el clic de emitir
            if not receta_previa:
                res.estado, res.mensaje = "incompleta", "no hay pasos aprendidos para emitir"
                return res, None, None
            ag.ctx["ticket"] = ag.ticket
            boton = list(receta_previa.get("emitir", [])[:1])
            try:
                for paso in receta_previa["pasos"]:
                    if "verificar_total" in paso:   # se revisa abajo, junto con los portales que no enseñan importes
                        continue
                    motor.ejecutar_paso(page, paso, ag.ctx, res, salida)
                    ag.pasos.append(paso)
            except motor.PortalRechazo:
                raise
            except (PortalError, RecetaIncompleta, PWError) as e:
                if isinstance(e, PWTimeout) and "ir" in paso:
                    raise          # el portal ni siquiera abrió: está lento, se reintenta más tarde
                # Todavía no se emite nada: en vez de rendirse, el agente sigue EN VIVO desde donde se quedó
                detalle = str(e).splitlines()[0][:200] if str(e) else type(e).__name__
                res.bitacora.append(f"repitiendo lo aprendido falló {json.dumps(paso, ensure_ascii=False)[:150]}: {detalle}")
                log(f"[agente] lo aprendido falló ({detalle}); sigue en vivo")
                ag.pista = ((pista + "\n") if pista else "") + (
                    f"Ya repetimos los pasos aprendidos y falló {json.dumps(paso, ensure_ascii=False)[:200]} con: {detalle}. "
                    "La página está abierta donde se quedó: continúa desde ahí (o vuelve a empezar si hace falta).")
                estado, msg = ag.correr(page, fase="preparar", url_inicial=url, res=res)
                if estado != "simulado":
                    res.estado = {"rechazado": "rechazado", "requiere_usuario": "requiere_usuario"}.get(estado, "incompleta")
                    res.mensaje = mensaje_para_cliente(msg, res.estado)
                    return res, None, None
                boton = ag.pasos_emitir[:1]
                ag.pasos_emitir = []
            if not total_cuadra(page, ag.ticket):
                if not no_muestra_importes(page, ag):
                    res.estado, res.mensaje = "rechazado", "el portal no muestra el total del ticket: revisa los datos"
                    return res, None, None
                ag.sin_total = ag.ctx["_total_no_se_muestra"] = True
            motor.verificar_antes_de_emitir(page, ag.ctx, res)
            motor.antes_de_emitir_en(nav, ag.ctx)
            res.fase = "emitir"
            for paso in boton:
                ag._paso(page, paso, res, "emitir")
            time.sleep(3)
            estado, msg = ag.correr(page, fase="emitir", url_inicial=url, res=res)
            if estado == "listo":
                res.estado, res.mensaje = "emitido", mensaje_para_cliente(msg, "emitido") if msg else "factura generada"
                return res, ag.receta("aprendida", receta_previa.get("portal") or url), receta_previa.get("nombre_comercio")
            res.estado = "rechazado" if estado == "rechazado" else "incompleta"
            res.mensaje = mensaje_para_cliente(msg, res.estado)
            return res, None, None
        except (motor.CambiarNavegador, motor.SesionAgotada):
            if hechos is not None:
                ultimo = res.datos.get("ultimo_paso")
                hechos[:] = ag.pasos + ([ultimo] if ultimo and ultimo not in ag.pasos else [])
            raise
        except navegador.corte(nav, res) as e:
            raise motor.SesionAgotada(type(e).__name__) from None
        except RequiereUsuario as e:
            res.estado, res.mensaje = "requiere_usuario", str(e)
            return res, None, nombre
        except motor.DatosNoCoinciden as e:
            res.estado, res.mensaje = "no_coincide", str(e)
            return res, None, nombre
        except (PortalLento, PWTimeout) as e:
            log(f"[agente] portal lento: {str(e)[:200]}")
            res.estado = "error"
            res.mensaje = str(e) if isinstance(e, PortalLento) else \
                "el portal del comercio está muy lento o caído; lo reintentamos solos"
            return res, None, nombre
        except motor.PortalRechazo as e:
            res.estado, res.mensaje = "rechazado", str(e)
            res.datos["rechazo_portal"] = True
            return res, None, nombre
        except Exception as e:
            log(f"[agente] error: {type(e).__name__}: {str(e)[:300]}")
            res.estado, res.mensaje = "error", "no pudimos completar la factura en el portal del comercio"
            # La causa real queda en el diagnóstico: antes solo salía en la consola del servidor y el doctor
            # tenía que adivinar (McDonald's, Remolkito y Starbucks, dic/2026)
            res.bitacora.append(f"FALLÓ {type(e).__name__}: {str(e)[:300]}")
            res.datos["sin_ia"] = bool(SIN_IA.search(str(e)))
            return res, None, nombre
        finally:
            if res.estado not in ("simulado", "emitido"):
                # Para el diagnóstico (Supabase) y el doctor: qué decía la página cuando el agente se rindió
                try:
                    res.datos["texto_pagina"] = motor.texto_pagina(page)[:3000]
                    res.datos["url_final"] = page.url
                    if ag.pasos and not receta_previa:   # al repetir, el motor ya dejó el paso que falló
                        res.datos["ultimo_paso"] = ag.pasos[-1]
                    res.datos.setdefault("pasos_agente", ag.pasos[-15:])
                except Exception:
                    pass
                try:
                    cap = salida / f"error_agente_{int(time.time())}.png"
                    page.screenshot(path=str(cap), full_page=True)
                    res.captura = res.captura or str(cap)
                except Exception:
                    pass
            nav.close()
