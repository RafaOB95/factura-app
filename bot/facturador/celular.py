"""
Facturar DESDE EL CELULAR DEL CLIENTE los portales que bloquean bots.

Algunos portales tienen un firewall que rechaza siempre al navegador automatizado del servidor (pruebas 17/dic/2026,
5 de 5 cada uno): Autopista Chamapa (FortiWeb «Web Page Blocked», Attack ID 20000051 = Known Bots), La Comer
(Cloudflare «Attention Required») y Farmacias Guadalajara (Akamai «Access Denied»). Desde el navegador de una persona
abren normal. No se intenta saltar ese bloqueo: el ticket se le pasa al cliente y la app abre el portal en un
navegador DENTRO de su celular, llena todo con un «guion» y el cliente da el último toque («Facturar»).

- `guion(nombre, ticket, perfil)`: arma los pasos concretos (con los valores ya puestos) desde facturador/celular/*.yaml.
- `firma_antibot(...)`: reconoce las páginas de bloqueo de Cloudflare, Akamai, Imperva, FortiWeb y F5.
- `sonda(url)`: abre el portal UNA vez con el mismo navegador del bot y dice si lo bloquea un firewall (para saber,
  cuando algo falla, si es un bloqueo firme o un error nuestro).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from facturador import motor

DIR = Path(__file__).resolve().parent / "celular"

# Texto de las páginas de bloqueo (y su firma en las cabeceras). Sin falsos positivos de palabras comunes.
FIRMA_TEXTO = re.compile(r"web page blocked|attack id\s*:?\s*\d|attention required!?\s*\|?\s*cloudflare|"
                         r"access denied.{0,200}reference\s*#|request unsuccessful\. incapsula|"
                         r"incapsula incident id|pardon our interruption|"
                         r"the requested url was rejected\..{0,80}your support id is|"
                         r"verifying that you are not a robot|verify you are human|checking if the site connection is secure",
                         re.I | re.S)
FIRMA_TITULO = re.compile(r"^(attention required|access denied|just a moment\.\.\.|"
                          r"the url you requested has been blocked|web page blocked)", re.I)


def firma_antibot(texto: str = "", titulo: str = "", status: int | None = None, cabeceras: dict | None = None) -> str | None:
    """Nombre del firewall si la respuesta es una página de bloqueo anti-bots; None si no lo parece."""
    h = {k.lower(): str(v) for k, v in (cabeceras or {}).items()}
    servidor = h.get("server", "").lower()
    fw = ("Cloudflare" if "cf-ray" in h or servidor == "cloudflare" else
          "Akamai" if "akamai" in servidor or "akamai-grn" in h else
          "Imperva" if "x-iinfo" in h or "incap" in h.get("set-cookie", "").lower() else
          "FortiWeb" if re.search(r"attack id", texto or "", re.I) else
          "F5" if re.search(r"requested url was rejected", texto or "", re.I) else
          "hCaptcha" if re.search(r"hcaptcha|not a robot", texto or "", re.I) else None)
    pagina = bool(FIRMA_TEXTO.search(texto or "") or FIRMA_TITULO.search((titulo or "").strip()))
    if pagina:
        return fw or "firewall"
    if status in (403, 429) and fw:
        return fw
    return None


def sonda(url: str, intentos: int = 2, timeout_ms: int = 30000) -> str | None:
    """Abre `url` con el navegador del bot (sesión nueva cada vez). Devuelve el firewall si TODOS los intentos salen
    bloqueados (Farmacias del Ahorro bloqueó 1 de 5: un bloqueo intermitente no cuenta). None si abre o no se sabe."""
    from playwright.sync_api import sync_playwright
    vistos = []
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        try:
            for _ in range(intentos):
                ctx = b.new_context()
                p = ctx.new_page()
                try:
                    r = p.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
                    p.wait_for_timeout(2000)
                    texto = p.inner_text("body")[:4000] if p.query_selector("body") else ""
                    if p.query_selector("iframe[src*='hcaptcha.com']"):   # reto de imágenes antes del formulario
                        texto += "\nhcaptcha not a robot"
                    fw = firma_antibot(texto, p.title(), r.status if r else None, r.headers if r else None)
                except Exception:
                    fw = None
                finally:
                    ctx.close()
                if not fw:
                    return None
                vistos.append(fw)
        finally:
            b.close()
    return vistos[-1] if vistos else None


def existe(nombre: str | None) -> bool:
    return bool(nombre) and (DIR / f"{nombre}.yaml").exists()


def cargar(nombre: str) -> dict:
    return yaml.safe_load((DIR / f"{nombre}.yaml").read_text(encoding="utf-8"))


def _ticket(datos: dict) -> dict:
    t = dict(datos or {})
    # El lector a veces lo guarda como «plaza de cobro» y no como «entronque»
    t.setdefault("entronque", t.get("plaza_de_cobro") or t.get("plaza"))
    return t


def guion(nombre: str, datos: dict, perfil: dict) -> dict:
    """Pasos concretos para el navegador del celular. Lanza motor.RecetaIncompleta si falta un dato."""
    r = cargar(nombre)
    ctx = {"ticket": _ticket(datos), "perfil": perfil}
    pasos = []
    for p in r["pasos"]:
        q = dict(p)
        if "valor" in q:
            q["valor"] = motor.resolver(q["valor"], ctx)
        pasos.append(q)
    return {"receta": nombre, "portal": r["portal"], "pasos": pasos, "parcial": bool(r.get("parcial")),
            "exito": r.get("exito", []), "errores": r.get("errores", [])}


def datos_para_copiar(datos: dict, perfil: dict, receta: str | None = None) -> list[list[str]]:
    """Lo que el cliente tendría que escribir si el llenado automático no funciona (o en la versión web).
    Si la receta del comercio dice cómo pide el portal cada dato (`copiar`), eso va primero y tal como lo pide."""
    d = _ticket(datos)
    propias = []
    ruta = Path(__file__).resolve().parent / "recetas" / f"{receta}.yaml"
    if receta and ruta.exists():
        for k, v in (motor.cargar_receta(ruta).get("copiar") or {}).items():
            try:
                propias.append([k, motor.resolver(str(v), {"ticket": d, "perfil": perfil})])
            except motor.RecetaIncompleta:
                continue      # ese dato no se leyó
    if propias:
        d = {**d, "folio": None}      # el portal no pide el folio completo: ya va como lo pide
    # Sin saber qué número pide el portal, van todos los que trae el ticket (estacionamientos: folio, ticket y cobro)
    otros = [] if propias else [["Ticket", d.get("ticket")], ["Cobro", d.get("cobro")]]
    filas = [["Folio", d.get("folio")], *otros, ["ID de tránsito", d.get("id_transito")], ["Entronque", d.get("entronque")],
             ["Carril", d.get("carril")], ["Fecha", d.get("fecha")], ["Hora", d.get("hora")],
             ["Total", d.get("total")], ["RFC", perfil.get("rfc")], ["Nombre", perfil.get("nombre")],
             ["Código postal", perfil.get("cp")], ["Régimen", perfil.get("regimen")],
             ["Uso del CFDI", perfil.get("uso_cfdi")], ["Correo", perfil.get("correo")]]
    ya = {k for k, _ in propias} | {"Total" for k, _ in propias if k.lower().startswith("total")}
    return propias + [[k, str(v)] for k, v in filas if v not in (None, "") and k not in ya]
