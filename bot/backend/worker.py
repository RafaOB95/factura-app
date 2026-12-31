"""
Worker: toma tickets de la cola y los lleva hasta la factura. No usa IA salvo para leer la foto.

    subido      → lee la foto (lector)                       → leido
    en_cola     → rutea al comercio y SIMULA en el portal    → listo | requiere_usuario | rechazado | manual
    por_emitir  → EMITE en el portal, valida el CFDI, guarda → facturado | manual

Correr:
    DATABASE_URL=postgres://... python -m backend.worker            # bucle continuo
    DATABASE_URL=postgres://... python -m backend.worker --una-vez  # procesa lo que haya y termina

Se pueden correr varios workers a la vez: la base de datos reparte los tickets sin repetir.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

import httpx
import psycopg
from psycopg.rows import dict_row

from facturador import motor, agente, cruce, celular, navegador
from . import avisos, cfdi, correo, doctor, prueba_captcha, revision
from .almacen import desde_entorno
from .sembrar_comercios import limpiar_nombre, mismo_comercio

RAIZ = Path(__file__).resolve().parents[1]
RECETAS = RAIZ / "facturador" / "recetas"
MAX_INTENTOS = 5          # tomar_trabajo deja de reintentar errores en 5: antes de eso pasa a revisión humana


# --------------------------------------------------------------------------- utilidades de la cola

def guardar_uso_ia(conn, ticket_id) -> None:
    from facturador import uso_ia
    for u in uso_ia.tomar():
        try:
            conn.execute("""insert into uso_ia (ticket_id, tipo, modelo, tokens_entrada, tokens_salida, tokens_cache, costo_usd)
                            values (%s, %s, %s, %s, %s, %s, %s)""",
                         (ticket_id, u["tipo"], u["modelo"], u["entrada"], u["salida"], u["cache"], u["costo"]))
        except Exception as e:
            print(f"[uso_ia] no se guardó: {e}", flush=True)


# Lo que ve el cliente (avisos al celular): sin detalles internos del bot. Igual que mensajeCliente() en app.js.
TECNICO = re.compile(r"clic|selector|receta|agente|doctor|ajustando|revisamos|revisando|portal no mostr|no encontr[ée] '|"
                     r"timeout|error:|[\[\]{}<>]|#[a-z_]", re.I)


def mensaje_cliente(m: str | None) -> str:
    if not m:
        return ""
    return "El portal no aceptó el ticket. Revisa que los datos coincidan con tu ticket." if TECNICO.search(m) else m


def terminar(conn, t: dict, worker: str, estado: str, mensaje: str | None = None,
             captura: str | None = None, reintentar_en: int | None = None) -> str:
    guardar_uso_ia(conn, t["id"])
    conn.execute("select terminar_trabajo(%s, %s, %s, %s, %s, %s)",
                 (t["id"], worker, estado, mensaje, captura, reintentar_en))
    nombre = (t.get("datos") or {}).get("comercio") or "Tu ticket"
    if estado == "facturado":
        avisos.avisar_usuario(conn, t.get("user_id"), f"Factura lista: {nombre}", mensaje or "Ya está en la app.",
                              t["id"], urgente=False)
    elif estado == "rechazado":
        avisos.avisar_usuario(conn, t.get("user_id"), f"No se pudo facturar: {nombre}", mensaje_cliente(mensaje), t["id"],
                              urgente=False)
    elif estado == "leido" and mensaje and mensaje.startswith("No pudimos leer"):
        avisos.avisar_usuario(conn, t.get("user_id"), f"Revisa tu ticket: {nombre}", mensaje, t["id"])
    return estado


def terminar_simulado(conn, t: dict, worker: str, perfil: dict, emitiendo: bool) -> str:
    """El portal reconoció el ticket pero no se emitió (p. ej. lo terminó el agente de IA en modo prueba, o el portal no
    mostró el total al final). Si el perfil factura sin confirmar —lo que Rafa pidió—, NO se le pregunta: se autoriza
    solo y vuelve a la fila para emitir en la siguiente vuelta. Solo se queda en «listo» si el perfil pide confirmar,
    o si ya venía autorizado y aun así no emitió (para no dar vueltas sin fin)."""
    if (perfil or {}).get("emitir_sin_confirmar") and not emitiendo:
        conn.execute("update tickets set datos = datos || '{\"intento_emitir\": true}'::jsonb where id = %s", (t["id"],))
        estado = terminar(conn, t, worker, "por_emitir", "el portal reconoce el ticket; facturando")
        # terminar_trabajo borra la autorización al cambiar de estado: se pone después
        conn.execute("""update tickets set autorizado_en = now(), proximo_intento = now()
                        where id = %s and estado = 'por_emitir'""", (t["id"],))
        return estado
    return terminar(conn, t, worker, "listo", "el portal reconoce el ticket: listo para facturar")


MENSAJE_EN_PROCESO = "estamos generando tu factura; te avisamos en cuanto esté lista"

MENSAJE_YA_FACTURADO = ("El portal indica que este ticket ya fue facturado antes. Si lo facturaste tú, no hace falta "
                        "hacer nada más; si no, revisa con el comercio.")

# El comercio ya reportó el ticket en su factura del público en general: el portal no lo va a facturar aunque se reintente
EN_FACTURA_GLOBAL = re.compile(r"(en|dentro de) (una|la|su) factura global", re.I)
MENSAJE_FACTURA_GLOBAL = ("El comercio ya incluyó este ticket en su factura global y su portal ya no deja facturarlo. "
                          "Pídeles la factura directamente, con tu ticket a la mano, antes de que termine el mes.")

MENSAJE_CELULAR = ("Este portal solo deja facturar desde tu celular. Toca «Facturar desde mi celular»: "
                   "llenamos todo y tú solo confirmas.")


MENSAJE_CELULAR_PARCIAL = ("Este portal solo deja facturar desde tu celular. Ábrelo con el botón de abajo: llenamos la primera "
                           "pantalla y tú completas lo que siga.")


MENSAJE_CELULAR_O_ESPERA = ("El portal no nos dejó pasar esta vez; lo volvemos a intentar solos. Si tienes prisa, factúralo "
                            "desde tu celular con el botón de abajo.")


MENSAJE_CELULAR_COPIAR = ("Este portal solo deja facturar desde tu celular. Toca «Abrir el portal» y copia los datos de "
                          "abajo; la factura te llega a tu correo y la guardamos aquí.")


def pasar_a_celular(conn, t: dict, worker: str, c: dict | None, perfil: dict, firewall: str | None = None,
                    portal: str | None = None, reintentar_en: int | None = None) -> str:
    """El portal bloquea bots (firewall de ellos): no se intenta saltar. El ticket pasa al cliente, que lo factura
    desde la app con el portal abierto en su celular (facturador/celular.py). Si hay guion, la app llena todo sola.
    Con `reintentar_en` el botón queda a la mano pero el bot lo vuelve a intentar solo a los tantos segundos."""
    from facturador import celular
    d = t.get("datos") or {}
    receta = (c or {}).get("receta")
    g, falta = None, None
    if celular.existe(receta):
        try:
            g = celular.guion(receta, d, perfil)
        except motor.RecetaIncompleta as e:
            falta = str(e)
    url = (g or {}).get("portal") or portal or d.get("portal") or ((c or {}).get("variables") or {}).get("url")
    en_celular = {"portal": url, "guion": g, "copiar": celular.datos_para_copiar(d, perfil, (c or {}).get("receta")),
                  "firewall": firewall, "falta": falta}
    # Ya no se le pide la verificación en la pantalla del bot: la app mostraría ese botón antes que el portal
    conn.execute("update tickets set falta_codigo = false, datos = (datos - 'vivo') || %s::jsonb where id = %s",
                 (json.dumps({"en_celular": en_celular}, ensure_ascii=False, default=str), t["id"]))
    t = {**t, "datos": {**d, "en_celular": en_celular}}
    nombre = d.get("comercio") or (c or {}).get("nombre") or "Tu ticket"
    if reintentar_en:
        return terminar(conn, t, worker, "error", MENSAJE_CELULAR_O_ESPERA, reintentar_en=reintentar_en)
    avisos.avisar_usuario(conn, t.get("user_id"), f"{nombre}: factúralo desde tu celular",
                          "Llenamos la primera pantalla y tú completas lo que siga." if (g or {}).get("parcial") else
                          "Llenamos todo; tú solo tocas «Facturar»." if g else
                          "Ábrelo desde la app; ahí están tus datos listos para copiar.", t["id"])
    return terminar(conn, t, worker, "requiere_usuario", MENSAJE_CELULAR_COPIAR if not g else
                    MENSAJE_CELULAR_PARCIAL if g["parcial"] else MENSAJE_CELULAR)


# El portal usa la verificación invisible (sin casilla) y no le dio el visto bueno al navegador del servidor: no hay nada
# que una persona pueda marcar en la pantalla del bot (Costco, 30/dic/2026)
CAPTCHA_NO_VALIDADO = re.compile(r"no se pudo (?:validar|verificar) el (?:re)?captcha|"
                                 r"recaptcha[^.\n]{0,40}(?:no (?:es |fue )?v[aá]lid|inv[aá]lid|fall[oó]|expir)", re.I)


def captcha_invisible_rechazado(res, c: dict | None) -> bool:
    return (res.estado not in ("emitido", "simulado") and res.fase != "emitir" and (c or {}).get("modo") != "asistido"
            and bool(CAPTCHA_NO_VALIDADO.search(res.datos.get("texto_pagina") or "")))


# El portal contesta «intenta de nuevo» y a veces sí valida al servidor (Costco lo dejó pasar el 17/dic y no el 30): se
# vuelve a intentar pocas veces y espaciado, siempre igual, sin tratar de engañar a la verificación
ESPERAS_CAPTCHA = [1800, 2 * 3600, 6 * 3600, 6 * 3600]


def verificacion_al_celular(conn, t: dict, worker: str, c: dict | None, perfil: dict, tipo: str, fijo: bool = True):
    """Una persona intentó la verificación en la pantalla del bot y el portal no la dio por buena: al navegador del
    servidor le ponen fotos sin fin, aunque se contesten bien (La Mexicana, 30/dic/2026: 5 rondas en 44 segundos). En su
    celular sí pasa: se le da el portal con sus datos, y los próximos tickets de ese comercio van directo ahí.
    `fijo=False`: a veces sí deja pasar al servidor, así que el siguiente ticket se vuelve a intentar solo."""
    d = t.get("datos") or {}
    url = d.get("portal") or ((c or {}).get("variables") or {}).get("url")
    if url and not str(url).startswith("http"):
        url = f"https://{url}"
    if fijo and c and c.get("clave"):
        conn.execute("update comercios set modo = 'celular' where clave = %s and modo is distinct from 'manual'", (c["clave"],))
    n = int((d.get("reintentos_captcha") or {}).get("n") or 0)
    if fijo or n >= len(ESPERAS_CAPTCHA):
        return pasar_a_celular(conn, t, worker, c, perfil, f"verificación ({tipo})", url)
    # Como objeto: la app instalada muestra los datos sueltos que no conoce
    # `intentos` no cuenta esta vuelta: con 5 la fila ya no vuelve a tomar el ticket y los reintentos no llegarían
    conn.execute("update tickets set intentos = greatest(intentos - 1, 0), datos = datos || "
                 "jsonb_build_object('reintentos_captcha', jsonb_build_object('n', %s::int)) where id = %s", (n + 1, t["id"]))
    return pasar_a_celular(conn, t, worker, c, perfil, f"verificación ({tipo})", url, reintentar_en=ESPERAS_CAPTCHA[n])


def bloqueo_de_firewall(t: dict, c: dict | None) -> tuple[str | None, str | None]:
    """¿El portal rechaza al servidor con un firewall anti-bots? (firewall, url). Se prueba 2 veces con sesión nueva:
    un bloqueo intermitente (Farmacias del Ahorro, 1 de 5) no cuenta."""
    from facturador import celular
    url = (t.get("datos") or {}).get("portal") or (((c or {}).get("variables") or {}).get("url"))
    if not url or not str(url).startswith("http"):
        return None, None
    try:
        fw = celular.sonda(url)
        # Un reto «humano» (hCaptcha, «verifying you are not a robot»…) no manda al celular: se resuelve en vivo
        return (None if fw == "hCaptcha" else fw), url
    except Exception as e:
        print(f"[celular] la sonda falló: {type(e).__name__}: {str(e)[:200]}", flush=True)
        return None, url


def dominio_coincide(host: str, dominio: str) -> bool:
    host, dominio = (host or "").lower(), (dominio or "").lower()
    return bool(dominio) and (host == dominio or host.endswith("." + dominio))


def comercio_por_portal_impreso(conn, t: dict) -> dict | None:
    """Ticket cuyo RFC del emisor se leyó mal (lectura_conflictos) y quedó atado a otro comercio (Ferrioni → Centro
    Santa Fe, 24/dic/2026): manda el portal impreso en el papel si es el dominio de un comercio registrado."""
    datos = t.get("datos") or {}
    if "rfc_emisor" not in (datos.get("lectura_conflictos") or []) and not datos.get("corregido_por_doctor"):
        return None
    dominio = agente._dominio(datos.get("portal"))
    if not dominio:
        return None
    for c in conn.execute("select * from comercios where activo and dominio is not null").fetchall():
        if dominio_coincide(dominio, c["dominio"]):
            return c
    return None


def contradice(c: dict | None, t: dict) -> bool:
    """El comercio no puede ser el del ticket: los dos tienen RFC y no coinciden, o el ticket imprime otro portal.
    (El Huequito «Parque La Mexicana» caía en Power Sphere por el alias «la mexicana», 25/dic/2026.)"""
    if not c:
        return False
    rfc = (t["datos"].get("rfc_emisor") or "").upper().replace("-", "").replace(" ", "")
    if rfc and c.get("rfcs") and rfc not in [r.upper() for r in c["rfcs"]]:
        return True
    dominio = agente._dominio(t["datos"].get("portal"))
    return bool(dominio and c.get("dominio") and not dominio_coincide(dominio, c["dominio"])
                and not dominio_coincide(c["dominio"], dominio))


def rutear(conn, t: dict) -> dict | None:
    if t.get("comercio_clave"):
        c = comercio_por_portal_impreso(conn, t)
        if c and c["clave"] != t["comercio_clave"]:
            return c
        c = conn.execute("select * from comercios where clave = %s", (t["comercio_clave"],)).fetchone()
        if not contradice(c, t):
            return c
        t = {**t, "comercio_clave": None}   # se buscó por nombre y no es: se vuelve a rutear por RFC/portal
    rfc = (t["datos"].get("rfc_emisor") or "").upper().replace("-", "").replace(" ", "")
    if rfc:
        c = conn.execute("select * from comercios where activo and %s = any(rfcs)", (rfc,)).fetchone()
        if c:
            return c
    dominio = agente._dominio(t["datos"].get("portal"))
    if dominio:
        # Coincide el dominio o un subdominio; el OCR suele pegar un dígito («0cdn.parcoapp.com», Parco 20/dic/2026)
        for c in conn.execute("select * from comercios where activo and dominio is not null").fetchall():
            if dominio_coincide(dominio, c["dominio"]):
                return c
    # Nombres comparados ya limpios: «McDonald's», «MCDONALDS» y «Mcdonalds S.A. de C.V.» son lo mismo
    nombre = " " + limpiar_nombre(t["datos"].get("comercio")) + " "
    mejor = None
    for c in conn.execute("select * from comercios where activo").fetchall():
        for alias in {limpiar_nombre(a) for a in c["alias"]} - {""}:
            if (f" {alias} " in nombre or (len(alias) > 4 and alias in nombre)) and not contradice(c, t):
                if not mejor or len(alias) > mejor[0]:
                    mejor = (len(alias), c)
    return mejor[1] if mejor else None


NOMBRE_CAMPO = {"comercio_clave": "el comercio", "fecha": "la fecha", "total": "el total", "folio": "el folio",
                "id_venta": "el ID de venta", "sucursal_codigo": "la tienda", "tc": "el TC#", "tr": "el TR#",
                "folio_largo": "el folio", "codigo_facturacion": "el código de facturación"}


def lector_por_defecto(foto: bytes) -> tuple[dict, list[str]]:
    """Lee la foto con nuestro lector (OCR abierto + reglas por comercio). Sin APIs externas."""
    import lector
    datos = lector.leer_bytes(foto)
    datos["texto"] = "\n".join(datos.pop("_texto", []))[:4000]
    alertas = [NOMBRE_CAMPO.get(k, k.replace("_", " ")) for k in datos.get("faltan", [])]
    return datos, alertas


def agente_disponible() -> bool:
    """API key (producción) o la suscripción del dueño vía Claude Code (solo piloto personal)."""
    if os.environ.get("AGENTE", "1") == "0":
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))


def cliente_ia():
    if os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic
        return anthropic.Anthropic()
    from facturador.cliente_pro import ClienteClaudeCode
    return ClienteClaudeCode()


def _slug(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:40] or "comercio"


def guardar_aprendida(conn, t: dict, c: dict, receta: dict, nombre: str | None) -> dict:
    """Crea o actualiza el comercio con la receta que aprendió el agente y le asigna el ticket."""
    dominio = agente._dominio(receta.get("portal"))
    nombre = nombre or receta.get("nombre_comercio") or c.get("nombre") or dominio or "Comercio"
    receta["nombre_comercio"] = nombre
    clave = c.get("clave")
    if not clave:
        # Mismo negocio ya registrado con otro nombre (mismo RFC o mismo portal propio): se reusa ese comercio
        rfc = (t["datos"].get("rfc_emisor") or "").upper().replace("-", "").replace(" ", "")
        yo = {"rfcs": [rfc] if rfc else [], "dominio": dominio}
        for otro in conn.execute("select clave, rfcs, dominio from comercios where activo").fetchall():
            if mismo_comercio(yo, otro):
                clave = otro["clave"]
                break
    clave = clave or _slug(dominio or nombre)
    alias = sorted({a for a in (nombre.lower(), dominio) if a})
    conn.execute("""insert into comercios (clave, nombre, alias, modo, receta_json, origen, dominio)
                    values (%s, %s, %s, 'auto', %s, 'agente', %s)
                    on conflict (clave) do update set receta_json = excluded.receta_json,
                        dominio = coalesce(comercios.dominio, excluded.dominio)""",
                 (clave, nombre, alias, json.dumps(receta, ensure_ascii=False), dominio))
    datos = {**t["datos"], "comercio": t["datos"].get("comercio") or nombre}
    conn.execute("update tickets set comercio_clave = %s, datos = %s where id = %s",
                 (clave, json.dumps(datos, ensure_ascii=False, default=str), t["id"]))
    t["datos"] = datos
    return conn.execute("select * from comercios where clave = %s", (clave,)).fetchone()


def total_de_nota(nota) -> float | None:
    """'Son 321 del total', 'total 1,047.69' → el total que dice el usuario."""
    if not nota or not re.search(r"total|pagu|fue|son", str(nota), re.I):
        return None
    m = re.search(r"\$?\s*(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)", str(nota))
    return float(m.group(1).replace(",", "")) if m else None


IDENTIFICADORES = ("folio", "codigo_facturacion", "folio_largo", "id_venta")


def ids_del_ticket(datos: dict) -> list[str]:
    """Números que identifican al ticket en el portal (folio, código de facturación, folio largo, códigos de barras)."""
    vals = [str(datos.get(k) or "").replace(" ", "") for k in IDENTIFICADORES]
    vals += [b for b in (datos.get("codigos_barras") or []) if str(b).isdigit()]
    return sorted({v for v in vals if len(v) >= 5})


def buscar_repetido(conn, t: dict, datos: dict, clave: str | None):
    """Otro ticket del mismo usuario y comercio con alguno de los mismos números (y el mismo total si ambos lo
    tienen). Primero el que ya está facturado."""
    ids = ids_del_ticket(datos)
    rfc = (datos.get("rfc_emisor") or "").upper() or None
    if not ids or not (clave or rfc):
        return None
    try:
        total = float(datos.get("total")) if datos.get("total") not in (None, "") else None
    except (TypeError, ValueError):
        total = None
    return conn.execute("""
        select o.*, f.serie fserie, f.folio ffolio, f.fecha_emision ffecha
          from tickets o left join facturas f on f.ticket_id = o.id
         where o.user_id = %s and o.id <> %s
           and ((%s::text is not null and o.comercio_clave = %s) or (%s::text is not null and o.rfc_emisor = %s))
           and (array[o.datos->>'folio', o.datos->>'codigo_facturacion', o.datos->>'folio_largo', o.datos->>'id_venta']
                || coalesce(array(select jsonb_array_elements_text(case when jsonb_typeof(o.datos->'codigos_barras') = 'array'
                                                                        then o.datos->'codigos_barras' end)), '{}'))
               && %s::text[]
           and (o.total is null or %s::numeric is null or abs(o.total - %s::numeric) < 1)
         order by (o.estado = 'facturado') desc, o.creado
         limit 1""", (t["user_id"], t["id"], clave, clave, rfc, rfc, ids, total, total)).fetchone()


def marcar_ya_facturado(conn, t: dict, datos: dict, orig: dict, worker: str) -> str:
    """El ticket ya se facturó antes: no se borra en silencio, se avisa cuál es la factura."""
    fecha = orig.get("ffecha")
    cual = ((orig.get("fserie") or "") + (orig.get("ffolio") or "")).strip()
    msj = ("Este ticket ya está facturado" + (f": factura {cual}" if cual else "")
           + (f" del {fecha:%d/%m/%Y}" if hasattr(fecha, "strftime") else "") + ". Puedes borrar este.")
    nuevos = {k: v for k, v in datos.items() if k != "folio"}   # sin el folio: no choca con el original
    nuevos["duplicado_de"] = str(orig["id"])
    conn.execute("update tickets set datos = %s where id = %s", (json.dumps(nuevos, ensure_ascii=False, default=str), t["id"]))
    print(f"[{worker}] ticket {t['id']} ya estaba facturado en {orig['id']}", flush=True)
    return terminar(conn, {**t, "datos": nuevos}, worker, "rechazado", msj)


def unir_duplicado(conn, t: dict, datos: dict, worker: str, orig: dict | None = None) -> str:
    """El usuario subió otra vez el mismo ticket: su nota pasa al original (que se reintenta) y este se borra."""
    orig = orig or conn.execute("""select o.*, f.serie fserie, f.folio ffolio, f.fecha_emision ffecha
                           from tickets o left join facturas f on f.ticket_id = o.id
                           where o.user_id = %s and o.id <> %s
                           and o.rfc_emisor is not distinct from %s and o.folio is not distinct from %s
                           and o.fecha_compra is not distinct from %s::date limit 1""",
                        (t["user_id"], t["id"], datos.get("rfc_emisor"), datos.get("folio"), datos.get("fecha"))).fetchone()
    if not orig:
        return terminar(conn, t, worker, "manual", "este ticket ya lo habías subido")
    if orig["estado"] == "facturado":
        return marcar_ya_facturado(conn, t, datos, orig, worker)
    nuevos = {**orig["datos"]}
    if datos.get("nota"):
        nuevos["nota"] = datos["nota"]
        if total_de_nota(datos["nota"]):
            nuevos["total"] = total_de_nota(datos["nota"])
    conn.execute("update tickets set datos = %s where id = %s", (json.dumps(nuevos, ensure_ascii=False, default=str), orig["id"]))
    if orig["estado"] not in ("facturado", "procesando", "por_emitir"):
        conn.execute("""update tickets set estado = 'en_cola', intentos = 0, proximo_intento = now(),
                        mensaje = 'reintentando con los datos nuevos' where id = %s""", (orig["id"],))
    conn.execute("delete from tickets where id = %s", (t["id"],))
    print(f"[{worker}] ticket {t['id']} era duplicado de {orig['id']}: unido", flush=True)
    return "duplicado"


def fotos_del_ticket(almacen, t: dict) -> list[bytes]:
    """La foto del ticket y, si es largo y se tomó en partes, las demás en orden (datos.fotos_extra)."""
    extra = (t.get("datos") or {}).get("fotos_extra") or []
    return [almacen.bajar(t["foto_path"])] + [almacen.bajar(r) for r in extra]


def releer_direccion_en_foto(almacen, t: dict, antes: str) -> list[str]:
    """La página para facturar que leímos no abre: qué dirección se ve en la foto (la más segura primero)."""
    if not t.get("foto_path"):
        return []
    from facturador import lector_ia
    fotos = fotos_del_ticket(almacen, t)
    return lector_ia.releer_direccion(fotos if len(fotos) > 1 else fotos[0], antes)


def hay_que_leer(t: dict) -> bool:
    d = t["datos"] or {}
    # Sin datos, o la app dijo que solo mandó la foto (capturado_por = foto)
    return bool(t.get("foto_path")) and "lector" not in d and (not d or d.get("capturado_por") == "foto")


def usuario_presente(t: dict, minutos: int = 5) -> bool:
    """¿El usuario está en la app ahora? Acaba de subir el ticket o tocó «Resolver código»."""
    from datetime import datetime, timedelta, timezone
    limite = datetime.now(timezone.utc) - timedelta(minutes=minutos)
    return any(v and v > limite for v in (t.get("usuario_presente"), t.get("creado")))


def operadores(conn) -> list:
    """Quienes resuelven los códigos de seguridad en lugar del cliente (tabla operadores). Vacío = el cliente."""
    try:
        return [f["user_id"] for f in conn.execute("select user_id from operadores").fetchall()]
    except Exception:
        return []


def a_quien_avisar(conn, t: dict) -> tuple[list, bool]:
    """(usuarios a los que se avisa del código, ¿lo resuelve un operador?). El cliente no hace nada si hay operador."""
    ops = operadores(conn)
    if ops and t.get("user_id") not in ops:
        return ops, True
    return [t.get("user_id")], False


def pedir_captcha_factory(conn, almacen, t: dict, espera_max: int = 180, cada: float = 2.0):
    """
    Devuelve la función que el motor llama cuando un portal muestra un código de seguridad:
    sube la imagen, marca el ticket para que la app se la muestre a quien lo resuelve y espera su respuesta.
    La resuelve una PERSONA (el operador si hay; si no, el dueño del ticket); el bot nunca intenta leerla.
    """
    destinatarios, por_operador = a_quien_avisar(conn, t)
    if por_operador:
        # Que el cliente acabe de subir el ticket no cuenta: solo cuenta que el operador tocó «Resolver»
        presente = usuario_presente({"usuario_presente": t.get("usuario_presente")})
    else:
        presente = usuario_presente(t)

    def avisar(titulo: str, cuerpo: str, accion: str) -> None:
        for uid in destinatarios:
            avisos.avisar_usuario(conn, uid, titulo, cuerpo, t["id"], accion=accion)

    vuelta = [0]

    def pedir(png: bytes, aviso: str | None = None, opciones: dict | None = None,
              audio: bytes | None = None) -> str | None:
        nombre = (t.get("datos") or {}).get("comercio") or "El portal"
        if not presente:
            # Nadie en la app: no se muestra un código que caducaría sin que nadie lo vea. Se le avisa al
            # celular; al tocar el aviso la app abre el ticket y vuelve a pedir el código (con imagen nueva)
            conn.execute("update tickets set falta_codigo = true where id = %s", (t["id"],))
            if vuelta[0] == 0:
                vuelta[0] = -1   # un solo aviso por intento
                avisar(f"{nombre} necesita un código" if por_operador else f"{nombre} necesita tu código",
                       "Toca aquí y escribe el código de seguridad para terminar la factura.", "resolver")
            return None
        vuelta[0] += 1
        # Nombre distinto en cada imagen, también entre un intento y otro: la app guarda la dirección casi una hora y
        # enseñaba las letras del intento anterior (Chedraui, 31/dic/2026: la persona escribía bien un código ya vencido)
        base = f"tickets/{t['user_id']}/captcha/{t['id']}_{time.time_ns() // 1_000_000}_{vuelta[0]}"
        ruta = almacen.subir(f"{base}.png", png, "image/png")
        ruta_audio = None
        if audio:
            es_wav = audio[:4] == b"RIFF"
            ruta_audio = almacen.subir(f"{base}.{'wav' if es_wav else 'mp3'}", audio,
                                       "audio/wav" if es_wav else "audio/mpeg")
        conn.execute("""update tickets set captcha_path = %s, captcha_audio_path = %s, captcha_opciones = %s::jsonb,
                        captcha_pedido = now(), captcha_respuesta = null, captcha_accion = null, mensaje = %s
                        where id = %s""",
                     (ruta, ruta_audio, json.dumps(opciones or {}),
                      aviso or "escribe el código que aparece en la imagen", t["id"]))
        if vuelta[0] == 1:   # la app pudo quedar en segundo plano: aviso con el primer código del intento
            avisar(f"{nombre}: escribe el código", f"Tienes {tiempo_para_contestar(espera_max)}.", "codigo")
        limite = time.time() + espera_max
        accion = None
        try:
            while time.time() < limite:
                fila = conn.execute("select captcha_respuesta, captcha_accion from tickets where id = %s",
                                    (t["id"],)).fetchone()
                if fila and fila["captcha_respuesta"]:
                    conn.execute("update tickets set falta_codigo = false where id = %s", (t["id"],))
                    return fila["captcha_respuesta"]
                if fila and fila["captcha_accion"] in ("otra", "audio"):
                    # «Otra imagen» o «Escuchar»: el motor lo hace en el portal y vuelve a preguntar
                    accion = fila["captcha_accion"]
                    return motor.PEDIR_OTRA if accion == "otra" else motor.PEDIR_AUDIO
                time.sleep(cada)
            conn.execute("update tickets set falta_codigo = true where id = %s", (t["id"],))
            return None
        finally:
            if accion:
                conn.execute("update tickets set captcha_accion = null, captcha_respuesta = null where id = %s",
                             (t["id"],))
            else:
                conn.execute("""update tickets set captcha_pedido = null, captcha_respuesta = null,
                                captcha_accion = null, captcha_audio_path = null where id = %s""", (t["id"],))
    return pedir


TOQUES_SIN_PASAR = 20      # una verificación normal se pasa con menos de 10


def tiempo_para_contestar(segundos: float) -> str:
    return f"{round(segundos / 60)} min" if segundos >= 90 else f"{max(10, int(segundos // 10) * 10)} segundos"


def vivo_factory(conn, almacen, t: dict, espera_max: int = 300, cada: float = 1.0):
    """
    Verificación en vivo (cualquier captcha «humano»): el bot se pausa con el navegador abierto, sube cada segundo
    una foto de su pantalla y aplica en la página los toques/teclas que la persona hace en la app
    (tickets.vivo_eventos, vía la función enviar_evento_vivo). Cuando la página deja de pedir verificación, sigue.
    Si nadie está en la app: un aviso al operador y el ticket espera (falta_codigo → «Resolver»).
    Con Browserless puesto, la verificación se contesta allá (motor.con_cambio_de_navegador): solo si la persona está en
    la app, y hasta 3 veces por ticket para no gastar sesiones. Si ya se sabía que iba a salir, se abre allá desde el principio.
    """
    from facturador import vivo as V
    destinatarios, por_operador = a_quien_avisar(conn, t)
    presente = usuario_presente({"usuario_presente": t.get("usuario_presente")} if por_operador else t)
    nombre = (t.get("datos") or {}).get("comercio") or "El portal"

    def avisar(titulo, cuerpo, accion):
        for uid in destinatarios:
            avisos.avisar_usuario(conn, uid, titulo, cuerpo, t["id"], accion=accion)

    def estado(**v):
        conn.execute("update tickets set datos = jsonb_set(datos, '{vivo}', %s::jsonb) where id = %s",
                     (json.dumps(v, ensure_ascii=False, default=str), t["id"]))

    def resolver(page, info: dict) -> bool:
        if not presente:
            conn.execute("update tickets set falta_codigo = true where id = %s", (t["id"],))
            estado(estado="pendiente", tipo=info.get("tipo"))
            avisar(f"{nombre} necesita una verificación", "Toca aquí y resuélvela en la app para terminar la factura.",
                   "resolver")
            return False
        ruta = f"tickets/{t['user_id']}/captcha/{t['id']}_vivo.jpg"
        limite = min(time.time() + espera_max, resolver.hasta)   # la sesión rentada puede acabarse antes
        conn.execute("update tickets set vivo_eventos = '[]'::jsonb, captcha_pedido = now(), captcha_path = %s, "
                     "mensaje = 'resuelve la verificación del portal' where id = %s", (ruta, t["id"]))
        avisar(f"{nombre}: verificación en vivo", f"Ábrela en la app y resuélvela (tienes {tiempo_para_contestar(limite - time.time())}).",
               "codigo")
        vp = page.viewport_size or {"width": 1280, "height": 800}
        inicio, n, vuelta, toques = time.time(), 0, 0, 0
        try:
            while time.time() < limite:
                if toques >= TOQUES_SIN_PASAR and time.time() - inicio > 90:
                    break      # la persona ya contestó varias rondas y le siguen poniendo más: así no va a pasar
                # Revisar si ya pasó cuesta (recorre los marcos): cada 3 vueltas, o justo después de un toque
                if vuelta % 3 == 0:
                    nueva = V.detectar(page)
                    if not nueva:
                        estado(estado="resuelto")
                        conn.execute("update tickets set falta_codigo = false where id = %s", (t["id"],))
                        return True
                    info = nueva
                vuelta += 1
                # Solo la zona del captcha (con margen): pesa menos, llega más rápido y se ve grande en el celular
                cj = info["caja"]
                m = 40
                x0, y0 = max(0, cj["x"] - m), max(0, cj["y"] - m)
                x1, y1 = min(vp["width"], cj["x"] + cj["width"] + m), min(vp["height"], cj["y"] + cj["height"] + m)
                if x1 - x0 < 200 or y1 - y0 < 150:
                    x0, y0, x1, y1 = 0, 0, vp["width"], vp["height"]
                recorte = {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}
                try:
                    almacen.subir(ruta, page.screenshot(type="jpeg", quality=70, clip=recorte), "image/jpeg")
                except Exception as e:
                    print(f"[vivo] captura: {e}", flush=True)
                n += 1
                botones = info["botones"] + (["listo"] if time.time() - inicio > 20 else [])
                # Un solo UPDATE con datos y captcha_pedido: así el aviso en vivo a la app trae los dos juntos
                conn.execute("update tickets set datos = jsonb_set(datos, '{vivo}', %s::jsonb), captcha_pedido = now() "
                             "where id = %s", (json.dumps(dict(estado="activo", ts=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                                    n=n, ruta=ruta, ancho=recorte["width"], alto=recorte["height"],
                                                    x0=x0, y0=y0, caja=info["caja"], botones=botones, tipo=info["tipo"]),
                                               ensure_ascii=False), t["id"]))
                hubo = False
                for _ in range(6):   # ~0.6 s esperando toques; en cuanto llega uno se aplica y se manda cuadro nuevo
                    fila = conn.execute("""update tickets x set vivo_eventos = '[]'::jsonb from
                                           (select id, vivo_eventos from tickets where id = %s for update) v
                                           where x.id = v.id and jsonb_array_length(v.vivo_eventos) > 0
                                           returning v.vivo_eventos""", (t["id"],)).fetchone()
                    evs = (fila or {}).get("vivo_eventos") or []
                    for ev in evs:
                        if ev.get("tipo") in ("clic", "arrastrar"):   # de la imagen recortada a la pantalla del bot
                            for kx, ky in (("x", "y"), ("x2", "y2")):
                                if kx in ev:
                                    ev[kx], ev[ky] = float(ev[kx]) + x0, float(ev[ky]) + y0
                        try:
                            fin = V.aplicar(page, ev)
                        except Exception as e:
                            print(f"[vivo] evento {ev.get('tipo')}: {e}", flush=True)
                            continue
                        toques += ev.get("tipo") in ("clic", "arrastrar", "tecla")
                        if fin == "no_se_puede":
                            resolver.no_paso = info["tipo"]
                            estado(estado="sin_resolver")
                            return False
                        if fin == "listo":
                            page.wait_for_timeout(1500)
                            if not V.detectar(page):
                                estado(estado="resuelto")
                                return True
                    if evs:
                        hubo = True
                        page.wait_for_timeout(400)   # que la página reaccione antes de la foto
                        vuelta = 0                  # y revisar enseguida si ya pasó
                        break
                    time.sleep(0.1)
            # sí lo intentó (abrir y no hacer nada no cuenta), y no fue que se le acabó el tiempo a la sesión rentada
            if toques >= 5 and limite >= inicio + espera_max - 1:
                resolver.no_paso = info["tipo"]
            estado(estado="vencido")
            conn.execute("update tickets set falta_codigo = true where id = %s", (t["id"],))
            return False
        finally:
            conn.execute("update tickets set captcha_pedido = null, vivo_eventos = '[]'::jsonb where id = %s",
                         (t["id"],))

    def al_remoto() -> None:
        if resolver.marcado:
            return
        resolver.marcado = True
        print(f"[browserless] {nombre}: la verificación se contesta allá", flush=True)
        # Se vuelve a empezar: se aparta el ticket otros 10 min para que ningún otro trabajador lo tome mientras
        conn.execute("""update tickets set mensaje = 'preparando la verificación del portal',
                          tomado_hasta = greatest(tomado_hasta, now() + interval '10 minutes'),
                          datos = datos || jsonb_build_object('browserless', jsonb_build_object('n', %s::int, 'cuando', now()::text))
                        where id = %s and estado = 'procesando'""", (usadas + 1, t["id"]))

    d = t.get("datos") or {}
    usadas = int((d.get("browserless") or {}).get("n") or 0)
    ya_se_sabia = (d.get("vivo") or {}).get("estado") in ("pendiente", "vencido", "sin_resolver")
    resolver.no_paso, resolver.hasta, resolver.marcado, resolver.al_remoto = None, float("inf"), False, al_remoto
    resolver.cambio = None if not (presente and navegador.cambio_listo() and usadas < 3) else "ya" if ya_se_sabia else "si_sale"
    return resolver


# Etiquetas del portal que ya sabemos contestar con los datos del ticket
CAMPOS_CONOCIDOS = [
    (r"ticket|folio|n[uú]m(ero)?\.?\s*(de\s*)?(ticket|venta|operaci)|transacci", ("folio", "folio_largo", "ticket")),
    (r"c[oó]digo.*factur|efactura|token", ("codigo_facturacion",)),
    (r"total|importe|monto", ("total",)),
    (r"fecha", ("fecha",)),
    (r"sucursal|tienda", ("sucursal",)),
    (r"rfc.*emisor", ("rfc_emisor",)),
]


def respuesta_por_etiqueta(campos: list[dict], datos: dict) -> dict:
    out = {}
    for c in campos:
        et = (c.get("etiqueta") or c.get("sel") or "").lower()
        for patron, llaves in CAMPOS_CONOCIDOS:
            if re.search(patron, et):
                v = next((datos.get(k) for k in llaves if datos.get(k) not in (None, "")), None)
                if v is not None and not c.get("opciones"):
                    out[c.get("sel") or c.get("etiqueta")] = str(v).replace(" ", "")
                break
    return out


def preguntar_factory(conn, almacen, t: dict, espera_max: int = 300, cada: float = 2.0):
    """
    Devuelve la función que el motor llama cuando el portal pide un dato que no tenemos.
    El cliente NUNCA contesta (lo pidió Rafa): primero se contesta con los datos del ticket, luego la IA mira la
    foto y la pantalla del portal; si aun así no se sabe, se manda al doctor (entra al portal y aprende) y el
    cliente solo ve «En proceso».
    """
    def preguntar(motivo: str, campos: list[dict], png: bytes | None) -> dict | None:
        datos = {**(t.get("datos") or {}), **((t.get("datos") or {}).get("respuestas") or {})}
        r = respuesta_por_etiqueta(campos, datos)
        faltan = [c for c in campos if (c.get("sel") or c.get("etiqueta")) not in r]
        if faltan:
            try:
                from facturador import lector_ia
                r.update(lector_ia.responder_pregunta(fotos_del_ticket(almacen, t), motivo, faltan, datos, png))
            except Exception as e:
                print(f"[pregunta] IA: {e}", flush=True)
        if all((c.get("sel") or c.get("etiqueta")) in r for c in campos):
            conn.execute("""update tickets set datos = jsonb_set(datos, '{respuestas}',
                              coalesce(datos->'respuestas', '{}'::jsonb) || %s::jsonb) where id = %s""",
                         (json.dumps(r, ensure_ascii=False), t["id"]))
            t["datos"] = {**(t.get("datos") or {}), "respuestas": {**((t.get("datos") or {}).get("respuestas") or {}), **r}}
            print(f"[pregunta] {str(t['id'])[:8]} contestada sola: {list(r)}", flush=True)
            return r
        t["_pregunta_al_doctor"] = True   # el ticket queda «en proceso», no le pide nada al cliente
        llamar_doctor(t, f"el portal pide «{motivo}» ({[c.get('etiqueta') for c in campos]}) y no supimos contestarlo; "
                         "entra al portal, averigua el dato y enséñale a la receta")
        return None
    return preguntar


# --------------------------------------------------------------------------- un trabajo

def lector_respaldo_por_defecto(foto: bytes) -> dict:
    from facturador import lector_ia
    return lector_ia.leer(foto)


def perfil_para_portal(perfil: dict, t: dict) -> dict:
    """Los datos fiscales como los usan las recetas."""
    # Datos extra que el cliente ya nos dio (domicilio, teléfono...): disponibles como {perfil.colonia} etc.
    p = {**(perfil.get("datos_extra") or {}),
         **{k: perfil.get(k) for k in ("rfc", "nombre", "nombres", "apellidos", "cp", "regimen", "correo")}}
    p["uso_cfdi"] = t["uso_cfdi"]   # el que eligió el usuario para este ticket, no el del perfil
    # En los portales va la dirección de recepción de la app: la factura llega al buzón, se guarda y se le
    # reenvía al cliente a su correo real (backend/correo.py)
    p["correo"] = correo.direccion_recepcion(perfil["id"]) or perfil.get("correo")
    return p


def procesar_uno(conn, almacen, worker: str, *, lector: Callable = lector_por_defecto,
                 lector_respaldo: Callable = lector_respaldo_por_defecto,
                 headless: bool = True, recetas: Path = RECETAS) -> str | None:
    t = conn.execute("select * from tomar_trabajo(%s, %s)", (worker, 600)).fetchone()
    if not t:
        return None
    emitiendo = t["autorizado_en"] is not None
    # Cada reintento espera más al portal (x1, x1.5, x2 ... hasta x3): un portal lento acaba entrando
    paciencia = min(1 + 0.5 * max((t.get("intentos") or 0) - 2, 0), 3)

    try:
        # 1. Leer la foto. Lo que el usuario escribió a mano gana sobre lo leído.
        if hay_que_leer(t):
            fotos = fotos_del_ticket(almacen, t)
            foto = fotos[0]
            if len(fotos) > 1:   # ticket largo en partes: el OCR las lee juntas; la IA, una por una en orden
                import lector as lector_mod
                foto = lector_mod.apilar(fotos)
            leidos, alertas = lector(foto)
            if agente_disponible():
                # Claude lee la foto completa: en lo importante (total, fecha, comercio, portal, pago) manda la IA,
                # que ve el ticket entero; el OCR solo completa lo que la IA no traiga.
                try:
                    ia = lector_respaldo(fotos if len(fotos) > 1 else fotos[0])
                    # Cruce: si OCR e IA no coinciden, los valores alternativos quedan como candidatos y el
                    # motor los prueba en el portal (que valida el ticket). Ver facturador/cruce.py
                    leidos, conflictos = cruce.cruzar(leidos, ia)
                    leidos["lector"] = "ocr-v1+ia"
                    print(f"[{worker}] lectura cruzada: conflictos={conflictos} candidatos="
                          f"{ {k: len(v) for k, v in (leidos.get('candidatos') or {}).items()} } IA={sorted(ia)}", flush=True)
                except Exception as e:
                    print(f"[{worker}] lector de respaldo falló: {type(e).__name__}: {str(e)[:200]}", flush=True)
                # Con el agente disponible nunca se regresa el ticket al usuario por datos: sigue solo.
                # Lo que no se leyó queda registrado para medir la precisión del lector.
                leidos["lectura_faltan"] = list(leidos.get("faltan", []))
                leidos["faltan"] = []
                alertas = []
            # Nombres que usa la IA para un dato que la receta llama distinto
            for de, a in (("complejo", "sucursal_codigo"),):
                if leidos.get(de) and not leidos.get(a):
                    leidos[a] = leidos[de]
            clave = leidos.pop("comercio_clave", None)
            datos = {**leidos, **{k: v for k, v in (t["datos"] or {}).items() if v not in (None, "")}}
            total_nota = total_de_nota(datos.get("nota"))
            if total_nota:
                datos["total"] = total_nota      # lo que el usuario escribió en la nota manda
            datos.setdefault("lector", "externo")   # marca que la foto ya se leyó
            if clave and not datos.get("comercio"):
                fila = conn.execute("select nombre from comercios where clave = %s", (clave,)).fetchone()
                datos["comercio"] = fila["nombre"] if fila else clave
            repetido = buscar_repetido(conn, t, datos, clave)
            if repetido:
                return unir_duplicado(conn, t, datos, worker, repetido)
            try:
                with conn.transaction():
                    conn.execute("""update tickets set datos = %s, alertas = %s,
                                    comercio_clave = coalesce(comercio_clave, %s) where id = %s""",
                                 (json.dumps(datos, ensure_ascii=False, default=str), alertas, clave, t["id"]))
            except psycopg.errors.UniqueViolation:
                return unir_duplicado(conn, t, datos, worker)
            if alertas:
                return terminar(conn, t, worker, "leido",
                                "No pudimos leer " + " ni ".join(alertas) + ". Revísalo y confirma.")
            if not t["uso_cfdi"]:
                return terminar(conn, t, worker, "leido", "datos leídos; elige el uso del CFDI para facturar")
            # Todo leído: sigue solo, sin esperar confirmación
            return terminar(conn, t, worker, "en_cola", "ticket leído; buscando en el portal del comercio")

        # 1b. El usuario subió la factura que le llegó por correo: validarla y registrarla
        if (t["datos"] or {}).get("adjuntos"):
            return registrar_adjuntos(conn, almacen, t, worker)

        # 2. ¿A qué comercio y con qué receta?
        c = rutear(conn, t)
        if not c and t.get("comercio_clave"):   # el comercio que le asignó la lectura no era (RFC/portal distinto)
            conn.execute("update tickets set comercio_clave = null where id = %s", (t["id"],))
            t["comercio_clave"] = None
        usar_agente = agente_disponible()
        if not c and not usar_agente:
            return terminar(conn, t, worker, "manual", "comercio sin receta todavía")
        if c and t["comercio_clave"] != c["clave"]:
            conn.execute("update tickets set comercio_clave = %s where id = %s", (c["clave"], t["id"]))
        if (c and not c.get("receta_json") and not c["receta"] and usar_agente
                and c["modo"] not in ("manual", "celular")):
            c = None   # registrado pero todavía sin receta: lo intenta el agente (y aprende), no se queda en manual
        if sin_salida_automatica(c):
            return terminar(conn, t, worker, "manual", c["nota"] or MENSAJE_SIN_AUTOMATICA)
        if not t["uso_cfdi"]:
            return terminar(conn, t, worker, "rechazado", "falta elegir el uso del CFDI para este ticket")

        perfil = conn.execute("select * from perfiles_fiscales where id = %s", (t["perfil_id"],)).fetchone()
        p = perfil_para_portal(perfil, t)
        folio = motor.folio_del_patron(receta_completa(c, recetas), t["datos"] or {})
        if folio and folio != str(t["datos"].get("folio") or ""):
            t["datos"] = {**t["datos"], "folio": folio}
            conn.execute("update tickets set datos = datos || jsonb_build_object('folio', %s::text) where id = %s",
                         (folio, t["id"]))
        if (t["datos"] or {}).get("generada"):
            # El portal ya confirmó la factura en un intento anterior: solo se baja, nunca se vuelve a emitir
            return bajar_generada(conn, almacen, t, worker, perfil, p, c, recetas, headless)
        if c and c.get("modo") == "celular":
            # Portal con firewall anti-bots comprobado: se factura desde el celular del cliente
            return pasar_a_celular(conn, t, worker, c, p)
        aprendida = (c or {}).get("receta_json")
        # Receta escrita a medias: la lleva el agente desde el principio. Si se corría hasta donde llega, el portal
        # volvía a pedir la verificación al entrar el agente (y con «No soy un robot» ni siquiera llegaba)
        a_medias = None if (not c or aprendida or not usar_agente) else receta_a_medias(recetas / f"{c['receta']}.yaml")
        if a_medias and not (t["datos"] or {}).get("portal") and (a_medias.get("variables") or {}).get("url"):
            t["datos"] = {**(t["datos"] or {}), "portal": a_medias["variables"]["url"]}
        pedir = pedir_captcha_factory(conn, almacen, t) if (not c or aprendida or a_medias or c["modo"] == "asistido") else None
        vivo = vivo_factory(conn, almacen, t)
        preguntar = preguntar_factory(conn, almacen, t)
        respuestas = t["datos"].get("respuestas") or {}

        def guardar_perfil(extra: dict) -> None:
            conn.execute("update perfiles_fiscales set datos_extra = datos_extra || %s::jsonb where id = %s",
                         (json.dumps(extra, ensure_ascii=False), perfil["id"]))
            p.update(extra)

        with tempfile.TemporaryDirectory() as tmp:
            receta, auto = None, False
            sin_confirmar = bool(perfil["emitir_sin_confirmar"])
            if (aprendida and aprendida.get("estado") == "simulada" and not emitiendo and sin_confirmar):
                # Ya se aprendió hasta antes de emitir y el usuario factura sin confirmar: emitir directo
                conn.execute("update tickets set autorizado_en = now() where id = %s", (t["id"],))
                emitiendo = auto = True
            if not c or a_medias or (aprendida and aprendida.get("estado") == "simulada" and emitiendo):
                # Portal desconocido (o aprendido pero nunca emitido): lo maneja el agente con IA
                c = c or {"clave": None, "nombre": t["datos"].get("comercio") or "comercio", "rfcs": [], "variables": {}}
                nonlocal_auto = [False]

                def autorizar_auto() -> bool:
                    # El usuario pidió facturar sin confirmar: se marca autorizado justo antes de emitir
                    if not perfil["emitir_sin_confirmar"]:
                        return False
                    conn.execute("""update tickets set autorizado_en = now(),
                                    datos = datos || '{"intento_emitir": true}'::jsonb where id = %s""", (t["id"],))
                    nonlocal_auto[0] = True
                    return True
                if emitiendo:
                    conn.execute("update tickets set datos = datos || '{\"intento_emitir\": true}'::jsonb where id = %s",
                                 (t["id"],))
                res, receta_nueva, nombre = agente.facturar_con_agente(
                    cliente_ia(), t["datos"], p, emitir=emitiendo, salida=Path(tmp),
                    receta_previa=aprendida, headless=headless, pedir_captcha=pedir, vivo=vivo,
                    log=lambda m: print(f"[{worker}] {m}", flush=True), autorizar=autorizar_auto,
                    paciencia=paciencia, preguntar=preguntar, respuestas=respuestas,
                    guardar_perfil=guardar_perfil, verificado=bool((c or {}).get("verificado")),
                    releer_direccion=lambda antes: releer_direccion_en_foto(almacen, t, antes),
                    pista="\n".join(x for x in [
                        "Lo que ya sabemos de este portal: " + a_medias["notas"] if (a_medias or {}).get("notas") else "",
                        pista_para_agente(t, None, None)] if x) or None)
                origen = "agente"
                if res.estado == "emitido" or (nonlocal_auto[0] and res.fase == "emitir"):
                    emitiendo = True
                auto = (auto or nonlocal_auto[0]) and res.fase != "emitir"
                if receta_nueva:
                    c = guardar_aprendida(conn, t, c, receta_nueva, nombre)
            else:
                if aprendida:
                    receta = aprendida
                    ticket = agente.aplicar_extraer(receta, t["datos"])
                else:
                    receta = motor.cargar_receta(recetas / f"{c['receta']}.yaml")
                    ticket = dict(t["datos"])
                ticket["comercio"] = ticket.get("comercio") or c["nombre"]
                if "adjuntar" in json.dumps(receta):   # formularios que piden la foto del ticket
                    fotos = fotos_del_ticket(desde_entorno(), t)
                    if fotos:
                        (Path(tmp) / "ticket.jpg").write_bytes(fotos[0])
                        ticket["_foto"] = str(Path(tmp) / "ticket.jpg")
                # Facturar sin confirmar: con receta probada se emite en una sola pasada (un solo CAPTCHA)
                if (not emitiendo and perfil["emitir_sin_confirmar"]
                        and receta.get("estado") in ("verificada", "aprendida", "borrador")):
                    conn.execute("update tickets set autorizado_en = now() where id = %s", (t["id"],))
                    emitiendo = auto = True
                if emitiendo:   # queda constancia de que NOSOTROS intentamos emitir (ver «ya facturado» más abajo)
                    conn.execute("update tickets set datos = datos || '{\"intento_emitir\": true}'::jsonb where id = %s",
                                 (t["id"],))
                res = motor.facturar_probando(receta, ticket, p, emitir=emitiendo, salida=Path(tmp),
                                              headless=headless, variables=c["variables"], pedir_captcha=pedir, vivo=vivo,
                                              permitir_borrador=bool(perfil["emitir_sin_confirmar"]) or emitiendo,
                                              paciencia=paciencia, preguntar=preguntar, respuestas=respuestas,
                    guardar_perfil=guardar_perfil, verificado=bool((c or {}).get("verificado")))
                if res.datos.get("folio_usado") and res.datos["folio_usado"] != str(ticket.get("folio")):
                    # El portal reconoció otro número: se guarda para no volver a probar los demás
                    conn.execute("update tickets set datos = datos || %s::jsonb where id = %s",
                                 (json.dumps({"folio": res.datos["folio_usado"],
                                              "total": float(res.datos.get("total_usado", ticket.get("total")))}), t["id"]))
                    print(f"[{worker}] el portal reconoció el folio {res.datos['folio_usado']}", flush=True)
                if res.datos.get("campos_usados"):
                    # Otra lectura del OCR (p. ej. ID de venta de OXXO con O en vez de 0) que el portal sí aceptó
                    conn.execute("update tickets set datos = datos || %s::jsonb where id = %s",
                                 (json.dumps(res.datos["campos_usados"]), t["id"]))
                    print(f"[{worker}] el portal aceptó la otra lectura {res.datos['campos_usados']}", flush=True)

                origen = "receta"
                # Reparación automática: si la receta (aprendida o escrita) falla antes de emitir por algo que NO
                # es el ticket (el portal cambió, un menú distinto, un paso que ya no existe...), entra el agente
                # en ese momento con la receta y el error como guía, y termina la factura.
                # Walmart 13/dic: «EL TICKET NO PUDO SER FACTURADO» (no_emitida) no es falla de la receta; si entraba
                # el agente, se quedaba en «listo» y pedía confirmar aunque el perfil factura sin confirmar.
                falla_de_receta = ((res.estado in ("incompleta", "error") and not res.datos.get("no_emitida"))
                                   or (res.estado == "rechazado" and not res.datos.get("rechazo_portal")))
                if falla_de_receta and res.fase != "emitir" and usar_agente and (not emitiendo or auto) \
                        and "lento o caído" not in (res.mensaje or ""):
                    diagnosticar(conn, t, c, res, "receta", receta)
                    print(f"[{worker}] la receta {receta.get('nombre')} falló ({res.mensaje}); entra el agente", flush=True)
                    falla = res
                    nonlocal_auto2 = [False]

                    def autorizar_rep() -> bool:
                        if not perfil["emitir_sin_confirmar"]:
                            return False
                        conn.execute("update tickets set autorizado_en = now() where id = %s", (t["id"],))
                        nonlocal_auto2[0] = True
                        return True
                    res, receta_nueva, nombre = agente.facturar_con_agente(
                        cliente_ia(), t["datos"], p, emitir=False, salida=Path(tmp), headless=headless,
                        pedir_captcha=pedir, vivo=vivo, log=lambda m: print(f"[{worker}] {m}", flush=True),
                        autorizar=autorizar_rep if emitiendo else None,
                        paciencia=paciencia, preguntar=preguntar, respuestas=respuestas,
                        guardar_perfil=guardar_perfil, verificado=bool((c or {}).get("verificado")),
                        releer_direccion=lambda antes: releer_direccion_en_foto(almacen, t, antes),
                        pista=pista_para_agente(t, receta, falla))
                    origen = "reparacion"
                    if res.estado in ("simulado", "emitido") and receta_nueva:
                        if aprendida:
                            c = guardar_aprendida(conn, t, c, receta_nueva, nombre)
                        # Receta escrita (puede servir a varios comercios, p. ej. Parrot): no se sobrescribe sola;
                        # lo aprendido queda como aviso para incorporarlo
                        conn.execute("insert into avisos (comercio_clave, ticket_id, mensaje) values (%s, %s, %s)",
                                     (c.get("clave"), t["id"],
                                      f"REPARADA por IA: la receta {receta.get('nombre')} falló ({falla.mensaje}) y el "
                                      f"agente terminó el ticket. Pasos: "
                                      f"{json.dumps(receta_nueva.get('pasos'), ensure_ascii=False, default=str)[:3000]}"))
                        llamar_doctor(t, f"la receta {receta.get('nombre')} falló ({falla.mensaje}) y la IA lo resolvió: "
                                         "incorporar lo aprendido a la receta")
                    if nonlocal_auto2[0]:
                        auto = True
                    if res.fase == "emitir":
                        emitiendo = True


            captura = None
            if res.captura and Path(res.captura).exists():
                captura = almacen.subir(f"tickets/{t['user_id']}/{t['id']}_error.png",
                                        Path(res.captura).read_bytes(), "image/png")

            if res.datos.get("portal_corregido"):
                # La dirección del ticket no abría y se encontró la buena: queda guardada para los reintentos, y para
                # no tomar la mala por un portal que nos bloquea
                t["datos"] = {**(t["datos"] or {}), "portal": res.datos["portal_corregido"]}
                conn.execute("update tickets set datos = datos || %s::jsonb where id = %s",
                             (json.dumps({"portal": res.datos["portal_corregido"]}), t["id"]))

            if captcha_invisible_rechazado(res, c):
                diagnosticar(conn, t, c, res, origen, receta)
                return verificacion_al_celular(conn, t, worker, c, p, "reCAPTCHA invisible", fijo=False)
            if res.estado not in ("simulado", "emitido", "requiere_usuario"):
                diagnosticar(conn, t, c, res, origen, receta)
                # El agente (IA) ya tuvo su oportunidad y no pudo: entra el doctor en ese momento. No se espera
                # un segundo fallo (un ticket en revisión no se reintenta solo, así que nunca llegaría).
                es_ticket = res.datos.get("rechazo_portal") or "lento o caído" in (res.mensaje or "")
                if res.datos.get("sin_ia") and res.fase != "emitir":
                    # Se acabó el límite del plan de IA: ni el agente ni el doctor pueden ahora. No es falla del
                    # portal: espera una hora y no gasta sus intentos ni sus sesiones del doctor.
                    conn.execute("update tickets set intentos = greatest(intentos - 1, 0) where id = %s", (t["id"],))
                    return terminar(conn, t, worker, "error", MENSAJE_EN_PROCESO, captura, reintentar_en=3600)
                if origen in ("agente", "reparacion") and res.fase != "emitir" and not es_ticket:
                    registrar_intento_ia(conn, t, res)
                    comercio = (c or {}).get("nombre") or t["datos"].get("comercio") or "comercio nuevo"
                    # ¿Es un firewall anti-bots del portal? Entonces no es algo que arregle el doctor: lo factura el
                    # cliente desde su celular, y el comercio queda marcado para no volver a intentarlo en el servidor
                    firewall, url = bloqueo_de_firewall(t, c)
                    if firewall:
                        if (c or {}).get("clave"):
                            conn.execute("update comercios set modo = 'celular' where clave = %s", (c["clave"],))
                        conn.execute("insert into avisos (comercio_clave, ticket_id, mensaje) values (%s, %s, %s)",
                                     ((c or {}).get("clave"), t["id"],
                                      f"{comercio}: el portal {url} bloquea bots ({firewall}); se pasó al celular "
                                      "del cliente. Falta escribir su guion en facturador/celular/ para que se llene solo."))
                        return pasar_a_celular(conn, t, worker, c, p, firewall, url)
                    conn.execute("insert into avisos (comercio_clave, ticket_id, mensaje) values (%s, %s, %s)",
                                 ((c or {}).get("clave"), t["id"], f"el agente no pudo en {comercio}: {res.mensaje}"))
                    llamar_doctor(t, f"el agente no pudo facturar en {comercio}: {res.mensaje}")
                    return terminar(conn, t, worker, "manual",
                                    "estamos generando tu factura; te avisamos en cuanto esté lista",
                                    captura)

            if res.estado == "simulado":
                return terminar_simulado(conn, t, worker, perfil, emitiendo)
            _receta = locals().get("receta") or {}
            if res.estado == "emitido" and locals().get("origen") == "receta" and _receta.get("solicitud"):
                # Formulario de solicitud (el comercio manda la factura por correo después): queda esperando y
                # correo.revisar la registra cuando llegue (por RFC/total; responde_de ayuda a ligar respuestas)
                sol = {"via": "formulario", "estado": "enviada", "enviada": time.strftime("%Y-%m-%d %H:%M"),
                       "a": _receta.get("responde_de") or (c or {}).get("dominio") or ""}
                conn.execute("update tickets set datos = datos || jsonb_build_object('solicitud_correo', %s::jsonb) "
                             "where id = %s", (json.dumps(sol), t["id"]))
                plazo = _receta.get("plazo_respuesta") or "unos días"
                return terminar(conn, t, worker, "manual",
                                f"Ya pedimos tu factura a {ticket.get('comercio') or 'este comercio'}; la mandan por "
                                f"correo en {plazo}. En cuanto llegue, te llega a tu correo y la ves aquí.")
            if res.estado == "emitido":
                return guardar_factura(conn, almacen, t, worker, perfil, c, res)

            if res.estado == "no_coincide":
                # Candado antes de emitir: no se generó nada. El portal vuelve a revisión y se avisa.
                marcar_portal(conn, c, t, ok=False, mensaje=res.mensaje)
                # Puede ser un dato mal leído de la pantalla (p. ej. el CP de la sucursal): que lo revise el doctor
                llamar_doctor(t, f"el candado detuvo {(c or {}).get('nombre')} antes de emitir: {res.mensaje}")
                return terminar(conn, t, worker, "manual",
                                res.mensaje + " (estamos generando tu factura; te avisamos en cuanto esté lista)", captura)
            # Falta el código de seguridad ANTES de emitir: no se generó nada, aunque el ticket ya estuviera
            # autorizado de un intento anterior. Espera a que el usuario toque «Resolver código».
            if res.estado == "requiere_usuario" and res.fase != "emitir" and vivo.no_paso:
                return verificacion_al_celular(conn, t, worker, c, p, vivo.no_paso)
            if res.estado == "requiere_usuario" and res.fase != "emitir":
                fila = conn.execute("select falta_codigo from tickets where id = %s", (t["id"],)).fetchone()
                if "no coincidió 3 veces" in (res.mensaje or "") or (fila and fila["falta_codigo"]):
                    conn.execute("update tickets set falta_codigo = true where id = %s", (t["id"],))
                    return terminar(conn, t, worker, "requiere_usuario",
                                    "falta el código de seguridad del portal: toca «Resolver código» cuando puedas escribirlo")
                if t.get("_pregunta_al_doctor"):
                    return terminar(conn, t, worker, "manual", MENSAJE_EN_PROCESO, captura)
                return terminar(conn, t, worker, "requiere_usuario", res.mensaje, captura)
            # Cualquier falla DESPUÉS del punto de no retorno: revisión humana, nunca reintento solo
            # (si se autorizó solo y falló ANTES del clic de emitir, no es punto de no retorno)
            # Con receta el motor marca exactamente cuándo empieza a emitir (res.fase); con el agente no hay
            # esa certeza y un ticket autorizado se trata con cuidado
            if res.fase == "emitir" or (emitiendo and not auto and origen != "receta"):
                llamar_doctor(t, f"falló después de emitir en {(c or {}).get('nombre')}: {res.mensaje}")
                if factura_ya_generada(res.mensaje):
                    marcar_generada(conn, t["id"], res.mensaje)
                    return terminar(conn, t, worker, "manual", res.mensaje, captura)
                return terminar(conn, t, worker, "manual",
                                f"falló durante la emisión ({res.estado}): {res.mensaje}. "
                                "Revisar en el portal si la factura se generó.", captura)
            if res.estado == "requiere_usuario":
                if "no coincidió 3 veces" in (res.mensaje or ""):
                    conn.execute("update tickets set falta_codigo = true where id = %s", (t["id"],))
                    return terminar(conn, t, worker, "requiere_usuario", res.mensaje, captura)
                fila = conn.execute("select falta_codigo from tickets where id = %s", (t["id"],)).fetchone()
                if fila and fila["falta_codigo"]:
                    return terminar(conn, t, worker, "requiere_usuario",
                                    "falta el código de seguridad del portal: toca «Resolver código» cuando puedas escribirlo")
                if t.get("_pregunta_al_doctor"):
                    return terminar(conn, t, worker, "manual", MENSAJE_EN_PROCESO, captura)
                return terminar(conn, t, worker, "requiere_usuario", res.mensaje, captura)
            if res.estado == "rechazado":
                if (r := cerrar_en_factura_global(conn, t, worker, res, captura)) is not None:
                    return r
                if re.search(r"ya (fue|ha sido|se ha) factur|facturado previamente", res.mensaje or "", re.I) \
                        and not emitiendo and not (t["datos"] or {}).get("intento_emitir"):
                    # Nosotros nunca intentamos emitirlo: lo facturó el usuario (u otro) por fuera. No se pierde tiempo
                    # ni se llama al doctor: se avisa y se cierra.
                    datos_t = {**(t["datos"] or {}), "sin_factura": {"motivo": "ya_facturado", "mensaje": MENSAJE_YA_FACTURADO}}
                    conn.execute("update tickets set datos = %s where id = %s",
                                 (json.dumps(datos_t, ensure_ascii=False, default=str), t["id"]))
                    return terminar(conn, {**t, "datos": datos_t}, worker, "rechazado", MENSAJE_YA_FACTURADO, captura)
                if re.search(r"ya (fue|ha sido|se ha) factur|facturado previamente", res.mensaje or "", re.I):
                    # El ticket SÍ está facturado (quizá por un intento anterior): no es un rechazo
                    conn.execute("insert into avisos (comercio_clave, ticket_id, mensaje) values (%s, %s, %s)",
                                 ((c or {}).get("clave"), t["id"], "ya facturado en el portal pero sin XML/PDF en la app: "
                                  + (res.mensaje or "")))
                    marcar_generada(conn, t["id"], MENSAJE_RECUPERANDO)
                    if sabe_bajar_generada(receta_completa(c, recetas)):   # siguiente vuelta: solo la baja (bajar_generada)
                        return terminar(conn, t, worker, "en_cola", MENSAJE_RECUPERANDO, captura)
                    llamar_doctor(t, f"ya facturado en {(c or {}).get('nombre')} pero no se pudo bajar el XML/PDF")
                    return terminar(conn, t, worker, "manual", MENSAJE_RECUPERANDO, captura)
                if (r := reintento_por_falla_del_portal(conn, t, worker, res, captura)) is not None:
                    return r
                nuevos = releer_si_no_existe(conn, almacen, t, receta, res, worker)
                if nuevos:
                    return terminar(conn, t, worker, "en_cola",
                                    "el portal no reconoció un dato; lo volvimos a leer de la foto y reintentamos")
                return terminar(conn, t, worker, "rechazado", res.mensaje, captura)
            if res.estado == "incompleta":
                if (r := reintento_por_falla_del_portal(conn, t, worker, res, captura)) is not None:
                    return r
                falta_dato = "falta el dato" in res.mensaje
                # Es la receta, no el ticket: el doctor entra ya (antes esperaba 1 h a que pasara el vigilante)
                llamar_doctor(t, f"la receta de {(c or {}).get('nombre') or 'este comercio'} se atoró antes de emitir: {res.mensaje}")
                return terminar(conn, t, worker, "rechazado" if falta_dato else "manual", res.mensaje, captura)
            if t["intentos"] >= MAX_INTENTOS:
                # Ya no es lentitud pasajera: lo ve una persona en vez de reintentar para siempre
                return terminar(conn, t, worker, "manual",
                                f"lo intentamos {t['intentos']} veces y no pudimos terminar la factura en el portal; "
                                f"lo revisamos nosotros. Último error: {res.mensaje}", captura)
            return terminar(conn, t, worker, "error", res.mensaje, captura,
                            reintentar_en=60 * 2 ** min(t["intentos"], 6))

    except Exception as e:  # nunca dejar un ticket tomado
        estado = "manual" if emitiendo else "error"
        print(f"[{worker}] error en {t['id']}: {type(e).__name__}: {str(e)[:500]}", flush=True)
        return terminar(conn, t, worker, estado, "tuvimos un problema con este ticket; lo reintentamos solos",
                        reintentar_en=None if emitiendo else 60 * 2 ** min(t["intentos"], 6))


def cerrar_en_factura_global(conn, t, worker, res, captura):
    """El portal contestó que el ticket ya está en la factura global del comercio: no tiene arreglo en línea, así que se
    cierra con lo que puede hacer el cliente, sin agente ni doctor (Corceles, 30/dic/2026, gastó 5 minutos y una sesión
    del doctor para llegar a lo mismo)."""
    if not res.datos.get("rechazo_portal") or not EN_FACTURA_GLOBAL.search(res.mensaje or ""):
        return None
    cierre = {"sin_factura": {"motivo": "factura_global", "mensaje": MENSAJE_FACTURA_GLOBAL}}
    conn.execute("update tickets set datos = datos || %s::jsonb where id = %s",
                 (json.dumps(cierre, ensure_ascii=False), t["id"]))
    return terminar(conn, t, worker, "rechazado", MENSAJE_FACTURA_GLOBAL, captura)


# El portal tuvo una falla pasajera o pide esperar: no es un rechazo, se reintenta solo más tarde
FALLA_PASAJERA = re.compile(r"ha ocurrido un error|error (interno|inesperado|al procesar)|intent[ea]r?(lo)? (de nuevo |nuevamente )?"
                            r"(m[aá]s tarde|en (media|una) hora|en unos minutos)|en uso|siendo utilizado|"
                            r"no disponible|security violation|"
                            r"servicio no disponible|temporalmente|timeout|tiempo de espera", re.I)
ESPERAS_PORTAL = [30 * 60, 2 * 3600, 8 * 3600, 24 * 3600]
# Un tropiezo suelto del portal, que no pide esperar: primero un intento a los 5 min (uno solo, para no insistirle).
# Santa Fe, 30/dic/2026: un ticket recibió el error y el siguiente pasó dos segundos después; el primero esperó 30 min.
FALLA_SUELTA = re.compile(r"ha ocurrido un error|error (interno|inesperado)", re.I)
ESPERA_CORTA = 5 * 60


def reintento_por_falla_del_portal(conn, t, worker, res, captura):
    """Si el portal falló por su lado («ha ocurrido un error», «intente en media hora»), el ticket se reintenta
    solo con esperas crecientes (5 min si fue un tropiezo suelto, 30 min, 2 h, 8 h, 24 h) en vez de quedarse
    rechazado esperando a una persona."""
    if not FALLA_PASAJERA.search(res.mensaje or ""):
        return reintento_por_ticket_reciente(conn, t, worker, res, captura)
    n = int((t["datos"] or {}).get("reintentos_portal") or 0)
    if n == 0 and FALLA_SUELTA.search(res.mensaje or "") and not (t["datos"] or {}).get("reintento_corto"):
        conn.execute("update tickets set datos = datos || '{\"reintento_corto\": {\"n\": 1}}'::jsonb where id = %s", (t["id"],))
        return terminar(conn, t, worker, "error", MENSAJE_EN_PROCESO, captura, reintentar_en=ESPERA_CORTA)
    if n >= len(ESPERAS_PORTAL):
        return None
    conn.execute("update tickets set datos = datos || jsonb_build_object('reintentos_portal', %s::int) where id = %s",
                 (n + 1, t["id"]))
    return terminar(conn, t, worker, "error", MENSAJE_EN_PROCESO, captura, reintentar_en=ESPERAS_PORTAL[n])


ESPERAS_RECIENTE = [12 * 3600, 24 * 3600]   # muchos comercios suben sus tickets 24–48 h después de la compra


ESPERA_URGENTE, MAX_URGENTES = 4 * 3600, 8       # se vence hoy o mañana: esperar 24 h sería el último intento


def vence_ya(t: dict) -> bool:
    v = t.get("vence")
    v = v if isinstance(v, dt.date) or not v else dt.date.fromisoformat(str(v)[:10])
    return bool(v) and 0 <= (v - dt.date.today()).days <= 1


def adelantar_urgentes(conn) -> int:
    return conn.execute("""update tickets set proximo_intento = now() + interval '4 hours'
                           where estado = 'error' and datos ? 'reintentos_recientes'
                             and proximo_intento > now() + interval '4 hours'
                             and vence - (now() at time zone 'America/Mexico_City')::date between 0 and 1""").rowcount


def reintento_por_ticket_reciente(conn, t, worker, res, captura):
    """«No encontrado» / «datos no válidos» en un ticket de hace menos de 48 h: casi siempre el comercio aún no lo
    sube a su sistema (American Eagle, Sanborns, dic/2026). Se reintenta solo a las 12 y 24 h, sin doctor ni
    mensaje técnico para el cliente."""
    if NO_ES_DEL_PORTAL.search(res.mensaje or ""):
        return None
    if not NO_EXISTE.search(res.mensaje or "") and "compruebe que los datos" not in (res.mensaje or "").lower():
        return None
    fecha = t.get("fecha_compra")
    n = int((t["datos"] or {}).get("reintentos_recientes") or 0)
    urgente = vence_ya(t)
    limite = 5 if urgente and n else 2
    if not fecha or (dt.date.today() - (fecha if isinstance(fecha, dt.date) else dt.date.fromisoformat(str(fecha)[:10]))).days > limite:
        return None
    if n >= (MAX_URGENTES if urgente else len(ESPERAS_RECIENTE)):
        return None
    espera = ESPERA_URGENTE if urgente else ESPERAS_RECIENTE[n]
    # Sin contar la vuelta en `intentos`: la fila deja de tomar los tickets con 5 (Six Flags se habría quedado a las 4 a. m.
    # de su último día, 30/dic/2026)
    conn.execute("update tickets set intentos = greatest(intentos - 1, 0), datos = datos || "
                 "jsonb_build_object('reintentos_recientes', %s::int) where id = %s", (n + 1, t["id"]))
    comercio = (t["datos"] or {}).get("comercio") or "El comercio"
    return terminar(conn, t, worker, "error",
                    f"{comercio} todavía no tiene tu ticket en su sistema (suele tardar un día); lo volvemos a "
                    "intentar solos.", captura, reintentar_en=espera)


# El portal no encuentra el ticket o dice que un dato no es válido: casi siempre es una mala lectura de la foto
NO_EXISTE = re.compile(r"no (fue |se )?(encontr|localiz|exist)|no se encontr|no v[aá]lid|inv[aá]lid|incorrect|"
                       r"no coincid|no corresponde|debe tener \d+|d[ií]gitos|no es correct|verifi(ca|que) (el|los|su)",
                       re.I)


# Mensajes NUESTROS (la receta no encontró un botón o le falta un dato), no del portal. «no encontré '#persona'» se
# tomaba por «el comercio aún no tiene tu ticket» y la falla real esperaba 36 h (Starbucks, 30/dic/2026)
NO_ES_DEL_PORTAL = re.compile(r"no encontré '|falta el dato|faltan los pasos|el portal no mostró:", re.I)


def campos_de_receta(receta: dict | None) -> list[str]:
    """Los datos del ticket que la receta escribe en el portal ({ticket.folio}, {ticket.codigo_facturacion}...)."""
    if not receta:
        return []
    texto = json.dumps(receta.get("pasos", []), ensure_ascii=False, default=str)
    return sorted({m for m in re.findall(r"\{\s*ticket\.([A-Za-z_]\w*)", texto)}
                  - {"total", "fecha", "comercio", "forma_pago_sat", "portal"})


def releer_si_no_existe(conn, almacen, t: dict, receta: dict | None, res, worker: str) -> dict:
    """Antes de dar un ticket por rechazado: si el portal dice que no lo encuentra, se relee la foto (una vez)
    enfocada en los números que usa el portal. Si sale un valor distinto, se corrige y se reintenta."""
    d = t["datos"] or {}
    if d.get("relectura_hecha") or not t.get("foto_path") or not NO_EXISTE.search(res.mensaje or ""):
        return {}
    campos = {k: str(d.get(k) or "") for k in campos_de_receta(receta)}
    if not campos or not agente_disponible():
        return {}
    marca = {"relectura_hecha": res.mensaje[:200]}
    try:
        from facturador import lector_ia
        fotos = fotos_del_ticket(almacen, t)
        leidos = lector_ia.releer(fotos if len(fotos) > 1 else fotos[0], campos, res.mensaje)
    except Exception as e:
        print(f"[{worker}] relectura falló: {type(e).__name__}: {str(e)[:200]}", flush=True)
        leidos = {}
    nuevos = {k: v for k, v in leidos.items() if v and v != campos.get(k)}
    if nuevos:
        marca["relectura_antes"] = {k: campos.get(k) for k in nuevos}
        print(f"[{worker}] relectura: {marca['relectura_antes']} -> {nuevos}", flush=True)
    conn.execute("update tickets set datos = datos || %s::jsonb, intentos = 0, proximo_intento = now() where id = %s",
                 (json.dumps({**marca, **nuevos}, ensure_ascii=False), t["id"]))
    return nuevos


def receta_a_medias(ruta: Path) -> dict | None:
    """La receta si todavía le faltan pasos (`pendiente`); None si está completa."""
    try:
        r = motor.cargar_receta(ruta)
    except Exception:
        return None
    return r if any("pendiente" in p for p in [*(r.get("pasos") or []), *(r.get("emitir") or [])]) else None


MENSAJE_SIN_AUTOMATICA = "este comercio no tiene facturación automática"


def sin_salida_automatica(c: dict | None) -> bool:
    """Comercio que nadie puede facturar por ahora. Los que se facturan desde el celular no necesitan receta (Patio Santa
    Fe, 30/dic/2026: se quedaban aquí y el cliente nunca veía el portal ni sus datos)."""
    return bool(c and not c.get("receta_json") and (c["modo"] == "manual" or (not c["receta"] and c["modo"] != "celular")))


def rescatar_en_celular(conn) -> int:
    """Tickets de comercios que ya se facturan desde el celular: los que se quedaron en revisión vuelven a la fila (pasan
    por pasar_a_celular), y los que ya tienen su portal dejan de decir «estamos generando tu factura»."""
    n = conn.execute("""update tickets t set estado = 'en_cola', intentos = 0, proximo_intento = now(),
                          mensaje = 'preparando tus datos para el portal'
                        from comercios c where c.clave = t.comercio_clave and c.modo = 'celular' and t.estado = 'manual'
                          and t.mensaje = %s and coalesce(t.vence, current_date) >= current_date
                          and not exists (select 1 from facturas f where f.ticket_id = t.id)""",
                     (MENSAJE_SIN_AUTOMATICA,)).rowcount
    n += conn.execute("""update tickets set mensaje = %s where estado = 'requiere_usuario' and datos ? 'en_celular'
                           and mensaje = %s and datos->'en_celular'->>'portal' is not null""",
                      (MENSAJE_CELULAR_COPIAR, MENSAJE_EN_PROCESO)).rowcount
    return n


def receta_de(comercio) -> bool:
    return bool(comercio and (comercio.get("receta") or comercio.get("receta_json")))


def llamar_doctor(t: dict, motivo: str) -> None:
    """El bot no pudo solo: abre en ese momento una sesión de Claude Code que investiga y deja un PR."""
    if doctor.llamar(str(t["id"]), motivo):
        print(f"[doctor] llamado para {str(t['id'])[:8]}: {motivo}", flush=True)


def diagnosticar(conn, t: dict, c: dict | None, res, origen: str, receta: dict | None = None) -> None:
    """Deja en Supabase lo necesario para entender una falla sin entrar al servidor."""
    try:
        conn.execute("""insert into diagnosticos (ticket_id, comercio_clave, origen, receta, estado, mensaje,
                                                   ultimo_paso, bitacora, url_final, texto_pagina)
                        values (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s)""",
                     (t["id"], (c or {}).get("clave"), origen, (receta or {}).get("nombre"), res.estado,
                      (res.mensaje or "")[:1000], json.dumps(res.datos.get("ultimo_paso"), default=str),
                      json.dumps(res.bitacora[-25:], ensure_ascii=False, default=str),
                      res.datos.get("url_final"), res.datos.get("texto_pagina")))
    except Exception as e:
        print(f"[diagnóstico] no se guardó: {e}", flush=True)


def pista_para_agente(t: dict, receta: dict | None, res) -> str:
    """Contexto para que el agente no repita lo que ya falló."""
    partes = []
    if receta and res is not None:
        partes.append(f"Una receta conocida para este portal ({receta.get('nombre')}) FALLÓ en el paso "
                      f"{json.dumps(res.datos.get('ultimo_paso'), ensure_ascii=False, default=str)[:300]} con: "
                      f"{(res.mensaje or '')[:300]}. Úsala como guía de lo que pide el portal, pero resuelve tú ese paso "
                      f"de otra forma. Pasos de la receta: "
                      f"{json.dumps(receta.get('pasos', []), ensure_ascii=False, default=str)[:1500]}")
    previos = (t["datos"].get("intentos_ia") or [])[-3:]
    if previos:
        partes.append("Intentos anteriores tuyos que FALLARON con este ticket (no repitas lo mismo; prueba otro camino): "
                      + " | ".join(f"{i.get('mensaje')} (pasos: {i.get('pasos')})" for i in previos))
    return "\n".join(partes)


def registrar_intento_ia(conn, t: dict, res) -> bool:
    """Guarda el intento fallido del agente. True si ya falló dos veces igual (no tiene caso seguir)."""
    previos = t["datos"].get("intentos_ia") or []
    nuevo = {"mensaje": (res.mensaje or "")[:200],
             "pasos": "; ".join(str(b)[:60] for b in res.bitacora[-8:])}
    repetido = bool(previos) and previos[-1].get("mensaje") == nuevo["mensaje"]
    previos = (previos + [nuevo])[-5:]
    conn.execute("update tickets set datos = jsonb_set(datos, '{intentos_ia}', %s::jsonb) where id = %s",
                 (json.dumps(previos, ensure_ascii=False), t["id"]))
    t["datos"]["intentos_ia"] = previos
    return repetido


def marcar_portal(conn, comercio: dict | None, t: dict, *, ok: bool, mensaje: str | None = None) -> None:
    """
    Cada portal se verifica solo: su primera factura correcta lo marca como verificado (para todos los
    usuarios); una factura o una pantalla que no cuadra lo regresa a revisión y deja un aviso al administrador.
    """
    clave = (comercio or {}).get("clave")
    if ok:
        if clave:
            conn.execute("""update comercios set verificado = true, verificado_en = coalesce(verificado_en, now()),
                            ultima_falla = null where clave = %s and not verificado""", (clave,))
        return
    if clave:
        conn.execute("update comercios set verificado = false, ultima_falla = %s where clave = %s", (mensaje, clave))
    conn.execute("insert into avisos (comercio_clave, ticket_id, mensaje) values (%s, %s, %s)",
                 (clave, t["id"], mensaje))
    print(f"[aviso] {clave or 'comercio sin clave'}: {mensaje}", flush=True)


def factura_de_otro_ticket(conn, t: dict, worker: str, uuid: str) -> str:
    """El portal devolvió una factura que ya está en la app: si es del mismo usuario, este ticket es repetido."""
    orig = conn.execute("""select o.*, f.serie fserie, f.folio ffolio, f.fecha_emision ffecha
                             from facturas f join tickets o on o.id = f.ticket_id
                            where f.uuid_sat = %s and o.user_id = %s""", (uuid, t["user_id"])).fetchone()
    if orig:
        return marcar_ya_facturado(conn, t, t.get("datos") or {}, orig, worker)
    return terminar(conn, t, worker, "manual", f"el folio fiscal {uuid} ya estaba registrado en otro ticket: revisar")


def totales_facturables(t: dict) -> list[float]:
    """Importes correctos para la factura de este ticket además del pagado: sin la propina o sin el cargo por servicio
    (El Bajío, 30/dic/2026: pagó 940.50 con 85.50 de propina y la factura es de 855.00)."""
    return [v for v in correo.totales_de({**(t.get("datos") or {}), "total": t.get("total")})
            if t.get("total") is None or abs(v - float(t["total"])) > 0.01]


def guardar_factura(conn, almacen, t, worker, perfil, comercio, res) -> str:
    xml = next((Path(a) for a in res.archivos if a.lower().endswith((".xml", ".zip"))), None)
    pdf = next((Path(a) for a in res.archivos if a.lower().endswith(".pdf")), None)
    c = contenido = None
    if xml:
        try:
            contenido = cfdi.extraer_xml(xml.read_bytes())
            c = cfdi.leer(contenido)
        except Exception as e:   # el portal dio otra cosa en lugar del XML
            print(f"[{worker}] XML no válido ({type(e).__name__}): se usa el PDF", flush=True)
            conn.execute("insert into avisos (comercio_clave, ticket_id, mensaje) values (%s, %s, %s)",
                         ((comercio or {}).get("clave"), t["id"], f"el portal no dio el XML ({type(e).__name__}): "
                          + " | ".join(b for b in res.bitacora if "XML" in b)[:600]))
            c = contenido = None
    if c is None:
        if pdf:
            return guardar_solo_pdf(conn, almacen, t, worker, perfil, comercio, pdf)
        # El portal emitió y la manda por correo: no se deja pendiente para el usuario. Pero la receta no supo
        # bajar el XML/PDF: entra el doctor para completar la descarga (las siguientes ya llegan a la app)
        if receta_de(comercio) and not (comercio or {}).get("solo_correo"):
            llamar_doctor(t, f"se emitió en {(comercio or {}).get('nombre')} pero la receta no bajó el XML ni el PDF: "
                             "agregar la descarga después de emitir (o recuperar con si_ya_facturado)")
        return terminar(conn, t, worker, "facturado", "factura emitida; te llega por correo")

    # Portal de catálogo: el ticket se identifica por sus códigos y el total oficial es el del CFDI.
    # Portal aprendido por la IA (escribe el monto): el total del ticket debe coincidir.
    estricto = comercio.get("origen") == "agente"
    problemas = cfdi.validar(c, rfc_receptor=perfil["rfc"], uso_cfdi=t["uso_cfdi"],
                             nombre=perfil.get("nombre"), cp=perfil.get("cp"), regimen=perfil.get("regimen"),
                             total_ticket=float(t["total"]) if (t["total"] is not None and estricto) else None,
                             otros_totales=totales_facturables(t))
    if not estricto and c.total and (t["total"] is None or abs(float(t["total"]) - float(c.total)) > 0.01):
        datos = {**t["datos"], "total": float(c.total), "total_leido": t["total"] and float(t["total"])}
        conn.execute("update tickets set datos = %s where id = %s", (json.dumps(datos, ensure_ascii=False, default=str), t["id"]))
    if comercio["rfcs"] and c.emisor_rfc not in comercio["rfcs"]:
        problemas.append(f"emisor {c.emisor_rfc} no es {comercio['nombre']}")
    if comercio.get("clave") and comercio.get("origen") == "agente" and not comercio["rfcs"] and c.emisor_rfc:
        # Comercio aprendido: el RFC real sale de su primera factura (el del ticket puede venir mal leído)
        conn.execute("update comercios set rfcs = %s where clave = %s", ([c.emisor_rfc], comercio["clave"]))

    base = f"facturas/{t['user_id']}/{c.uuid}"
    xml_path = almacen.subir(f"{base}.xml", contenido, "application/xml")
    pdf_path = almacen.subir(f"{base}.pdf", pdf.read_bytes(), "application/pdf") if pdf else None

    # La factura existe ante el SAT aunque algo no cuadre: se guarda siempre
    conn.execute(
        """insert into facturas (ticket_id, user_id, uuid_sat, serie, folio, emisor_rfc, emisor_nombre,
                                 receptor_rfc, uso_cfdi, subtotal, total, fecha_emision, xml_path, pdf_path)
           values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (uuid_sat) do nothing""",
        (t["id"], t["user_id"], c.uuid, c.serie, c.folio, c.emisor_rfc, c.emisor_nombre, c.receptor_rfc,
         c.uso_cfdi, c.subtotal, c.total, c.fecha or None, xml_path, pdf_path))
    dueno = conn.execute("select ticket_id from facturas where uuid_sat = %s", (c.uuid,)).fetchone()
    if not dueno or dueno["ticket_id"] != t["id"]:
        return factura_de_otro_ticket(conn, t, worker, c.uuid)

    exportar_local(t, comercio, contenido, pdf.read_bytes() if pdf else None)

    if problemas:
        marcar_portal(conn, comercio, t, ok=False, mensaje="factura emitida que no cuadra: " + "; ".join(problemas))
        llamar_doctor(t, f"factura emitida en {(comercio or {}).get('nombre')} que no cuadra: " + "; ".join(problemas))
        return terminar(conn, t, worker, "manual", "factura emitida pero no cuadra: " + "; ".join(problemas)
                        + ". Revisa con el comercio si se puede cancelar y volver a facturar.")
    marcar_portal(conn, comercio, t, ok=True)
    return terminar(conn, t, worker, "facturado", f"factura {c.serie or ''}{c.folio or ''} UUID {c.uuid}")


GENERADA = re.compile(r"\b(?:se|fue|qued[oó]|est[aá])\s+(?:gener|emiti|timbr)\w+", re.I)
NO_GENERADA = re.compile(r"\bno\s+(?:se|fue|qued\w+|est\w+)\s+(?:gener|emiti|timbr)"
                         r"|\bsi\b[^.,;:]{0,40}\b(?:se|fue|qued\w+|est\w+)\s+(?:gener|emiti|timbr)", re.I)


MENSAJE_RECUPERANDO = "el portal dice que este ticket ya está facturado; estamos recuperando tu XML y PDF"


def factura_ya_generada(mensaje: str | None) -> bool:
    """El portal confirmó que la factura existe, aunque no se pudieron bajar los archivos («Tu factura ya se generó…»)."""
    return bool(GENERADA.search(mensaje or "")) and not NO_GENERADA.search(mensaje or "")


def marcar_generada(conn, ticket_id, mensaje: str) -> None:
    conn.execute("update tickets set datos = datos || jsonb_build_object('generada', %s::jsonb) where id = %s",
                 (json.dumps({"mensaje": mensaje, "cuando": time.strftime("%Y-%m-%d %H:%M")}, ensure_ascii=False), ticket_id))


def marcar_generadas_anteriores(conn) -> int:
    """Tickets de antes de este candado: el portal ya había confirmado su factura y podían volver a la fila para emitir."""
    n = 0
    for t in conn.execute("""select id, mensaje from tickets t where estado = 'manual' and not (datos ? 'generada')
                               and (mensaje like 'falló durante la emisión%%' or mensaje = %s)
                               and not exists (select 1 from facturas f where f.ticket_id = t.id)""",
                          (MENSAJE_RECUPERANDO,)).fetchall():
        m = re.sub(r"^falló durante la emisión \(\w+\): |\.?\s*Revisar en el portal si la factura se generó\.$", "", t["mensaje"])
        if m == MENSAJE_RECUPERANDO or factura_ya_generada(m):
            marcar_generada(conn, t["id"], m)
            conn.execute("update tickets set mensaje = %s where id = %s", (m, t["id"]))
            n += 1
    return n


def receta_completa(c: dict | None, recetas: Path = RECETAS) -> dict:
    if (c or {}).get("receta_json"):
        return c["receta_json"]
    if (c or {}).get("receta") and (recetas / f"{c['receta']}.yaml").exists():
        return motor.cargar_receta(recetas / f"{c['receta']}.yaml")
    return {}


def sabe_bajar_generada(receta: dict) -> bool:
    return bool(receta.get("recuperar")) or any("si_ya_facturado" in p for p in receta.get("pasos") or [])


def bajar_generada(conn, almacen, t: dict, worker: str, perfil: dict, p: dict, c: dict | None, recetas: Path,
                   headless: bool = True) -> str:
    """La factura ya existe en el portal: se intenta bajar con lo que sepa la receta (`recuperar` o `si_ya_facturado`).
    Aquí nunca se emite: un segundo clic en «Generar» podría dejar al cliente con dos facturas del mismo ticket
    (El Bajío, 30/dic/2026: se generó, no se bajaron los archivos y el ticket iba a volver a la fila completo)."""
    receta = receta_completa(c, recetas)
    aviso = t["datos"]["generada"].get("mensaje") or "Tu factura ya se generó en el portal; falta bajar el PDF y el XML."
    res = None
    with tempfile.TemporaryDirectory() as tmp:
        if receta.get("recuperar"):
            res = motor.recuperar(receta, dict(t["datos"]), p, salida=Path(tmp), headless=headless,
                                  variables=(c or {}).get("variables"))
            if res.estado == "recuperado":
                if not res.archivos:   # se pidió que la reenvíen: llega al buzón y se guarda sola
                    return terminar(conn, t, worker, "manual", aviso)
                res.estado = "emitido"
        elif sabe_bajar_generada(receta):
            res = motor.facturar(receta, dict(t["datos"]), p, emitir=False, salida=Path(tmp), headless=headless,
                                 variables=(c or {}).get("variables"), permitir_borrador=True)
        if res and res.estado == "emitido" and res.archivos:
            return guardar_factura(conn, almacen, t, worker, perfil, c, res)
        if res:
            diagnosticar(conn, t, c, res, "recuperar", receta)
            llamar_doctor(t, f"la factura ya está generada en {(c or {}).get('nombre')} y la receta no la pudo bajar "
                             f"({res.estado}: {res.mensaje}). No la vuelvas a emitir: arregla la descarga.")
    print(f"[{worker}] {str(t['id'])[:8]}: ya está generada en el portal; no se vuelve a emitir", flush=True)
    return terminar(conn, t, worker, "manual", aviso)


def registrar_adjuntos(conn, almacen, t: dict, worker: str) -> str:
    """Factura que el usuario subió desde la app (PDF y/o XML): misma validación que si la bajara el bot."""
    perfil = conn.execute("select * from perfiles_fiscales where id = %s", (t["perfil_id"],)).fetchone()
    sin_ruteo = {"clave": None, "nombre": t["datos"].get("comercio") or "comercio", "rfcs": []}
    # Factura que llegó por correo: elegir_ticket ya la casó con este ticket (RFC del cliente, total y fecha). Un
    # ruteo equivocado (Calzedonia en Centro Santa Fe, 29/dic) la rechazaba por "emisor distinto" aunque fuera la buena.
    c = sin_ruteo if t["datos"].get("por_correo") else (rutear(conn, t) or sin_ruteo)
    with tempfile.TemporaryDirectory() as tmp:
        res = motor.Resultado(estado="emitido", receta="adjunto")
        for ruta in t["datos"]["adjuntos"]:
            ext = ".xml" if ruta.lower().endswith(".xml") else ".pdf" if ruta.lower().endswith(".pdf") else ""
            if not ext:
                continue
            destino = Path(tmp) / f"adjunto{len(res.archivos)}{ext}"
            destino.write_bytes(almacen.bajar(ruta))
            res.archivos.append(str(destino))
        datos = {k: v for k, v in t["datos"].items() if k != "adjuntos"}
        conn.execute("update tickets set datos = %s where id = %s", (json.dumps(datos, ensure_ascii=False, default=str), t["id"]))
        t = {**t, "datos": datos}
        if not res.archivos:
            return terminar(conn, t, worker, "manual", "sube la factura en PDF o XML")
        return guardar_factura(conn, almacen, t, worker, perfil, c, res)


UUID_RE = re.compile(r"[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}", re.I)
RFC_RE = re.compile(r"\b[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}\b")


def texto_pdf(pdf: Path) -> str:
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(str(pdf)).pages)


def total_de_pdf(texto: str) -> float | None:
    """Total de la factura en el texto del PDF ("$132.99TOTAL", "TOTAL: $132.99"); ignora SUBTOTAL y TOTAL CON LETRA."""
    t = texto.upper()
    cands = [m.group(1) for m in re.finditer(r"\$\s*([\d,]+\.\d{2})\s*TOTAL(?!\s*CON)", t)]
    cands += [m.group(1) for m in re.finditer(r"(?<!SUB)TOTAL(?!\s*CON)\s*:?\s*\$\s*([\d,]+\.\d{2})", t)]
    vals = [float(c.replace(",", "")) for c in cands]
    return max(vals) if vals else None


def guardar_solo_pdf(conn, almacen, t, worker, perfil, comercio, pdf: Path) -> str:
    """Sin XML: se valida el PDF (folio fiscal, RFC del cliente y total) y se guarda la factura."""
    try:
        texto = texto_pdf(pdf).upper()
    except Exception as e:
        return terminar(conn, t, worker, "manual", f"se emitió la factura pero el PDF no se pudo leer ({type(e).__name__})")
    m = UUID_RE.search(texto)
    problemas = []
    if not m:
        return terminar(conn, t, worker, "manual", "se emitió la factura pero el PDF no trae folio fiscal: revisar")
    if perfil["rfc"].upper() not in texto.replace(" ", ""):
        problemas.append("el PDF no trae el RFC del cliente")
    # Mismo candado que antes de emitir: el PDF no debe mostrar otro CP, régimen o uso de CFDI
    otros, _ = motor.revisar_confirmacion(texto, {**perfil, "uso_cfdi": t["uso_cfdi"]}, {})
    problemas += otros
    total = float(t["total"]) if t["total"] is not None else None
    total_pdf = total_de_pdf(texto)
    sale = lambda v: f"{v:,.2f}" in texto or f"{v:.2f}" in texto
    if total is not None and not sale(total):
        total = next((v for v in totales_facturables(t) if sale(v)), total)      # sin la propina o el cargo por servicio
    if total is not None and not sale(total):
        if comercio.get("origen") != "agente" and total_pdf:
            # Portal de catálogo: identifica el ticket por sus códigos y cobra lo que dice su sistema.
            # El total oficial es el de la factura; el del ticket pudo leerse mal.
            datos = {**t["datos"], "total": total_pdf, "total_leido": total}
            conn.execute("update tickets set datos = %s where id = %s",
                         (json.dumps(datos, ensure_ascii=False, default=str), t["id"]))
            total = total_pdf
        else:
            problemas.append(f"el PDF no muestra el total {total:.2f}")
    elif total is None and total_pdf:
        total = total_pdf
    uuid = m.group(0).upper()
    emisores = [r for r in RFC_RE.findall(texto.replace(" ", "")) if r != perfil["rfc"].upper()]
    emisor = (comercio.get("rfcs") or [None])[0] or (emisores[0] if emisores else "DESCONOCIDO")

    pdf_path = almacen.subir(f"facturas/{t['user_id']}/{uuid}.pdf", pdf.read_bytes(), "application/pdf")
    conn.execute(
        """insert into facturas (ticket_id, user_id, uuid_sat, emisor_rfc, emisor_nombre, receptor_rfc, uso_cfdi,
                                 total, xml_path, pdf_path, fecha_emision)
           values (%s,%s,%s,%s,%s,%s,%s,%s,null,%s,now()) on conflict (uuid_sat) do nothing""",
        (t["id"], t["user_id"], uuid, emisor, comercio.get("nombre"), perfil["rfc"], t["uso_cfdi"],
         total or 0, pdf_path))
    dueno = conn.execute("select ticket_id from facturas where uuid_sat = %s", (uuid,)).fetchone()
    if not dueno or dueno["ticket_id"] != t["id"]:
        return factura_de_otro_ticket(conn, t, worker, uuid)
    if comercio.get("clave") and comercio.get("origen") == "agente" and not comercio.get("rfcs") and emisores:
        conn.execute("update comercios set rfcs = %s where clave = %s", ([emisores[0]], comercio["clave"]))
    try:
        exportar_local(t, comercio, None, pdf.read_bytes())
    except Exception:
        pass
    if problemas:
        marcar_portal(conn, comercio, t, ok=False, mensaje="factura emitida que no cuadra: " + "; ".join(problemas))
        llamar_doctor(t, f"factura emitida en {(comercio or {}).get('nombre')} que no cuadra: " + "; ".join(problemas))
        return terminar(conn, t, worker, "manual", "factura emitida pero no cuadra: " + "; ".join(problemas)
                        + ". Revisa con el comercio si se puede cancelar y volver a facturar.")
    marcar_portal(conn, comercio, t, ok=True)
    return terminar(conn, t, worker, "facturado", f"factura lista (PDF). Folio fiscal {uuid}")


def nombre_archivo(t: dict, comercio: dict) -> str:
    """'2026-11-16 Toks 855.00' — legible y ordenable por fecha."""
    nombre = t["datos"].get("comercio") or comercio["nombre"]
    nombre = re.sub(r'[\\/:*?"<>|]+', " ", nombre).strip()
    total = f"{float(t['total']):.2f}" if t.get("total") is not None else "sin total"
    return f"{t['fecha_compra'] or 'sin fecha'} {nombre} {total}"


def exportar_local(t: dict, comercio: dict, xml: bytes, pdf: bytes | None) -> list[Path]:
    """Mientras se prueba: además de la bóveda, deja una copia en una carpeta (p. ej. Escritorio/factura)."""
    carpeta = os.environ.get("CARPETA_FACTURAS")
    if not carpeta:
        return []
    carpeta = Path(carpeta).expanduser()
    carpeta.mkdir(parents=True, exist_ok=True)
    base, n = nombre_archivo(t, comercio), 1
    while (carpeta / f"{base}.xml").exists():        # nunca sobrescribir otra factura
        n += 1
        base = f"{nombre_archivo(t, comercio)} ({n})"
    hechos = []
    if xml:
        hechos.append(carpeta / f"{base}.xml")
        hechos[-1].write_bytes(xml)
    if pdf:
        hechos.append(carpeta / f"{base}.pdf")
        hechos[-1].write_bytes(pdf)
    return hechos


# --------------------------------------------------------------------------- bucle

def recuperar_xml(conn, almacen, worker: str) -> str | None:
    """Con la cola vacía: un ticket facturado sin XML en la app → se baja del portal, o se pide que lo reenvíen al
    buzón, con el bloque `recuperar` de su receta. No factura nada y el ticket sigue en «Facturado» todo el tiempo.
    Dos intentos por ticket, con 6 h entre uno y otro. De una en una entre todos los trabajadores: la primera vez
    (30/dic/2026) entraron los tres a Centro Santa Fe en el mismo segundo y el portal contestó «Security violation»."""
    saben = [r.stem for r in RECETAS.glob("*.yaml") if motor.cargar_receta(r).get("recuperar")]
    with conn.transaction():   # el candado se suelta al terminar la transacción
        if not conn.execute("select pg_try_advisory_xact_lock(hashtext('recuperar_xml')) si").fetchone()["si"]:
            return None
        t = conn.execute("""
        update tickets n set datos = n.datos || jsonb_build_object('recuperar_xml', now()::text,
                 'recuperar_n', coalesce((n.datos->>'recuperar_n')::int, 0) + 1)
          from (select t.id from tickets t join comercios c on c.clave = t.comercio_clave
                 where t.estado = 'facturado' and c.receta = any(%s) and t.actualizado > now() - interval '60 days'
                   and not exists (select 1 from facturas f where f.ticket_id = t.id
                                   and (f.xml_path is not null or f.creado > now() - interval '30 minutes'))
                   and not exists (select 1 from tickets r where (r.datos->>'recuperar_xml')::timestamptz
                                                                  > now() - interval '3 minutes')
                   and coalesce((t.datos->>'recuperar_n')::int, 0) < 2
                   and coalesce((t.datos->>'recuperar_xml')::timestamptz, 'epoch') < now() - interval '6 hours'
                 order by t.creado desc limit 1 for update of t skip locked) v
         where n.id = v.id returning n.*""", (saben,)).fetchone()
    if not t:
        return None
    c = conn.execute("select * from comercios where clave = %s", (t["comercio_clave"],)).fetchone()
    perfil = conn.execute("select * from perfiles_fiscales where id = %s", (t["perfil_id"],)).fetchone()
    p = {**perfil, "uso_cfdi": t["uso_cfdi"], "correo": correo.direccion_recepcion(perfil["id"]) or perfil.get("correo")}
    receta = motor.cargar_receta(RECETAS / f"{c['receta']}.yaml")
    datos = {**t["datos"], "folio": motor.folio_del_patron(receta, t["datos"]) or t["datos"].get("folio")}
    with tempfile.TemporaryDirectory() as tmp:
        res = motor.recuperar(receta, datos, p, salida=Path(tmp), variables=c["variables"])
        archivos = [(Path(a).name, Path(a).read_bytes()) for a in res.archivos]
    fila = conn.execute("select ticket_id, user_id, uuid_sat, xml_path from facturas where ticket_id = %s",
                        (t["id"],)).fetchone()
    if res.estado != "recuperado":
        diagnosticar(conn, t, c, res, "recuperar")
        r = f"no se pudo: {res.mensaje[:120]}"
    elif not archivos:
        r = "pedido al buzón"
    elif fila:
        r = "XML agregado" if correo.completar_factura(conn, almacen, fila, archivos) else "el portal no dio el XML"
        if r != "XML agregado":
            diagnosticar(conn, t, c, res, "recuperar")
    else:
        correo._registrar(conn, almacen, t, archivos, f"recuperar-{t['id']}")
        r = "factura recuperada"
    print(f"[{worker}] recuperar XML de {str(t['id'])[:8]}: {r}", flush=True)
    return r


def ciclo(pausa: float, una_vez: bool = False) -> None:
    worker = f"{socket.gethostname()}-{os.getpid()}"
    almacen = desde_entorno()
    proxima_recuperacion = time.time() + 60
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row) as conn:
        while True:
            r = procesar_uno(conn, almacen, worker)
            if r:
                print(f"[{worker}] → {r}", flush=True)
                continue
            if una_vez:
                break
            conn.execute("select marcar_vencidos()")
            if time.time() >= proxima_recuperacion:   # no hay tickets esperando: facturas a las que les falta el XML
                proxima_recuperacion = time.time() + 300
                try:
                    recuperar_xml(conn, almacen, worker)
                except Exception as e:
                    print(f"[{worker}] recuperar XML: {type(e).__name__}: {str(e)[:200]}", flush=True)
            time.sleep(pausa)


def al_arrancar() -> None:
    """Después de una actualización: comercios nuevos del catálogo y tickets que esperaban una corrección."""
    from .sembrar_comercios import agregar_nuevos, sincronizar, unificar
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row) as conn:
        try:
            avisos.asegurar_llaves(conn)
        except Exception as e:
            print(f"[inicio] llaves de avisos: {e}", flush=True)
        try:
            n = agregar_nuevos(conn)
            if n:
                print(f"[inicio] {n} comercio(s) nuevo(s) del catálogo", flush=True)
            n = sincronizar(conn)
            if n:
                print(f"[inicio] {n} comercio(s) corregidos desde el catálogo", flush=True)
            for viejo, nuevo in unificar(conn):
                print(f"[inicio] comercio {viejo} unificado en {nuevo}", flush=True)
        except Exception as e:
            print(f"[inicio] catálogo: {e}", flush=True)
        try:
            adelantar_urgentes(conn)
        except Exception as e:
            print(f"[inicio] tickets por vencer: {e}", flush=True)
        try:
            rescatar_en_celular(conn)
        except Exception as e:
            print(f"[inicio] tickets para el celular: {e}", flush=True)
        try:
            marcar_generadas_anteriores(conn)
        except Exception as e:
            print(f"[inicio] facturas ya generadas: {e}", flush=True)
        atender_pedidos_doctor(conn)
        token = os.environ.get("GITHUB_TOKEN")
        # Se reintenta una vez POR ARREGLO (un ticket puede necesitar varios: emitir, luego recuperar la descarga)
        for t in conn.execute("""select id, datos->>'doctor_pr' pr from tickets where datos ? 'doctor_pr'
                                 and coalesce(datos->>'doctor_reintentado', '') <> datos->>'doctor_pr'
                                 and (estado in ('manual', 'rechazado', 'error')
                                      or (estado = 'requiere_usuario' and not coalesce(falta_codigo, false)
                                          and not (datos ? 'en_celular')))""").fetchall():
            try:
                numero = t["pr"].rstrip("/").rsplit("/", 1)[-1]
                r = httpx.get(f"https://api.github.com/repos/{doctor.GITHUB_REPO}/pulls/{numero}",
                              headers={"Authorization": f"Bearer {token}"} if token else {}, timeout=15)
                if r.status_code == 200 and r.json().get("merged"):
                    conn.execute("select set_config('app.quien', 'sistema:doctor', false)")
                    conn.execute("""update tickets set estado = 'en_cola', intentos = 0, proximo_intento = now(),
                                    autorizado_en = null, mensaje = 'reintentando con la corrección',
                                    datos = datos || jsonb_build_object('doctor_reintentado', %s::text)
                                    where id = %s""", (t["pr"], t["id"]))
                    print(f"[inicio] ticket {str(t['id'])[:8]}: su corrección ya se mezcló, se reintenta", flush=True)
            except Exception as e:
                print(f"[inicio] PR del doctor: {e}", flush=True)


def atender_pedidos_doctor(conn) -> None:
    """Tickets mandados a revisar (datos.doctor_pedido = "motivo"): el doctor entra sin reintentar el ticket."""
    if not doctor.disponible():
        return
    # Se toma el pedido de forma atómica: con varios trabajadores, solo uno lanza al doctor
    for t in conn.execute("""update tickets n set datos = n.datos - 'doctor_pedido'
                             from (select id, datos->>'doctor_pedido' motivo from tickets
                                   where datos ? 'doctor_pedido' for update skip locked) v
                             where n.id = v.id returning n.id, v.motivo""").fetchall():
        doctor.llamar(str(t["id"]), t["motivo"] or "revisión pedida", forzar=True)
        print(f"[doctor] llamado para {str(t['id'])[:8]}", flush=True)


def revisar_atorados(conn, limite: int = 1) -> None:
    """Vigilante: cualquier ticket atorado (rechazado, manual, error, o esperando en el celular) que lleva 1 h sin
    moverse y que el doctor no ha revisado en esa hora, se le manda al doctor: entra al portal con Chromium, aprende y corrige.
    No incluye los que esperan un código o una respuesta del operador (eso ya está en curso)."""
    if not doctor.disponible():
        return
    filas = conn.execute("""select t.id, t.estado, left(coalesce(t.mensaje, ''), 300) mensaje from tickets t
        where (t.estado in ('rechazado', 'manual', 'error')
               or (t.estado = 'requiere_usuario' and t.datos ? 'en_celular')
               -- una pregunta del portal que quedó para el cliente (de antes de que dejáramos de preguntarle)
               or (t.estado = 'requiere_usuario' and t.pregunta is not null and not coalesce(t.falta_codigo, false)))
          and t.actualizado > now() - interval '7 days'
          and not (t.datos ? 'sin_factura') and not (t.datos ? 'solicitud_correo')
          and not (t.datos ? 'bloqueo_antibot')
          -- vigilante: lleva 1 h sin moverse y el doctor no lo ha visto en esa hora
          and t.actualizado < now() - interval '1 hour'
          and coalesce(t.proximo_intento, t.actualizado) < now()
          and not exists (select 1 from doctor_sesiones d where d.ticket_id = t.id
                          and (d.estado = 'corriendo' or d.creado > now() - interval '1 hour'))
          and (select count(*) from doctor_sesiones d where d.ticket_id = t.id) < %s
          and not exists (select 1 from doctor_sesiones d where d.estado = 'corriendo'
                          and d.creado > now() - interval '45 minutes')
        order by t.actualizado limit %s""", (doctor.MAX_POR_TICKET, limite)).fetchall()
    for t in filas:
        doctor.llamar(str(t["id"]), f"ticket atorado ({t['estado']}): {t['mensaje']}. Entra al portal y resuélvelo.")
        print(f"[doctor] barrido: {str(t['id'])[:8]} ({t['estado']})", flush=True)


def rescatar_sin_salida(conn) -> int:
    """Tickets que dicen «te esperamos» pero sin nada que la persona pueda hacer en la app (ni código, ni verificación,
    ni pregunta, ni portal para abrir). Primero se intentan otra vez; si vuelven a quedar igual, se le da el portal con
    sus datos para copiar. Nunca se quedan callados (La Mexicana, 30/dic/2026)."""
    filas = conn.execute("""select * from tickets where estado = 'requiere_usuario' and captcha_pedido is null
          and not coalesce(falta_codigo, false) and pregunta is null
          and not (datos ?| array['en_celular', 'sin_factura', 'bloqueo_antibot', 'solicitud_correo', 'duplicado_de'])
          and actualizado < now() - interval '1 minute' limit 5""").fetchall()
    for t in filas:
        d = t["datos"] or {}
        if not d.get("rescatado"):
            conn.execute("""update tickets set estado = 'en_cola', intentos = 0, proximo_intento = now(),
                              autorizado_en = null, mensaje = 'buscando en el portal del comercio',
                              datos = datos || '{"rescatado": {"n": 1}}'::jsonb where id = %s""", (t["id"],))
        elif d.get("portal"):
            perfil = conn.execute("select * from perfiles_fiscales where id = %s", (t["perfil_id"],)).fetchone() or {}
            p = {**perfil, "uso_cfdi": t["uso_cfdi"],
                 "correo": correo.direccion_recepcion(t["perfil_id"]) or perfil.get("correo")}
            url = d["portal"] if str(d["portal"]).startswith("http") else f"https://{d['portal']}"
            receta = (conn.execute("select receta from comercios where clave = %s", (t.get("comercio_clave"),)).fetchone()
                      or {}).get("receta")
            conn.execute("""update tickets set mensaje = %s,
                              datos = datos || jsonb_build_object('en_celular', %s::jsonb) where id = %s""",
                         (MENSAJE_A_MANO.format(comercio=d.get("comercio") or "Este comercio"),
                          json.dumps({"portal": url, "guion": None, "copiar": celular.datos_para_copiar(d, p, receta),
                                      "firewall": None}, ensure_ascii=False, default=str), t["id"]))
        else:
            conn.execute("update tickets set estado = 'manual', mensaje = %s where id = %s", (MENSAJE_EN_PROCESO, t["id"]))
        print(f"[rescate] {str(t['id'])[:8]}: no tenía nada que mostrar en la app", flush=True)
    return len(filas)


def reintentar_con_receta_nueva(conn) -> int:
    """Llegó la receta de un comercio que no conocíamos: los tickets que se habían atorado por eso se reintentan solos
    (Six Flags, 30/dic/2026). No toca los que pudieron haberse emitido ni los que el doctor está viendo."""
    n = 0
    for t in conn.execute("""select * from tickets t where comercio_clave is null
              and estado in ('manual', 'rechazado', 'error') and creado > now() - interval '35 days'
              and coalesce(vence, current_date) >= current_date
              and coalesce(mensaje, '') !~* 'emisi[oó]n|emitid|ya est[aá] facturad|ya fue facturad'
              and not (datos ?| array['en_celular', 'sin_factura', 'bloqueo_antibot', 'solicitud_correo', 'duplicado_de',
                                      'adjuntos', 'receta_nueva'])
              and not exists (select 1 from facturas f where f.ticket_id = t.id)
              and not exists (select 1 from doctor_sesiones d where d.ticket_id = t.id and d.estado = 'corriendo'
                              and d.creado > now() - interval '45 minutes') limit 20""").fetchall():
        c = rutear(conn, t)
        if not receta_de(c) or c["modo"] in ("manual", "celular"):
            continue
        conn.execute("""update tickets set comercio_clave = %s, estado = 'en_cola', intentos = 0, proximo_intento = now(),
                          autorizado_en = null, mensaje = 'reintentando con la corrección',
                          datos = datos || jsonb_build_object('receta_nueva', jsonb_build_object('clave', %s::text)) where id = %s""",
                     (c["clave"], c["clave"], t["id"]))
        print(f"[receta nueva] {str(t['id'])[:8]}: se reintenta con {c['clave']}", flush=True)
        n += 1
    return n


def escalar_a_revision(conn, limite: int = 1) -> int:
    """Segundo nivel: el doctor agotó sus sesiones (o no está disponible) y el ticket sigue sin factura → entra Claude
    desde la nube (backend/revision.py). Antes, aquí se le avisaba al operador «revísalo con Claude»."""
    if not revision.configurada():
        return 0
    minimo = doctor.MAX_POR_TICKET if doctor.disponible() else 0
    filas = conn.execute("""select t.id, t.estado, t.mensaje, t.datos->>'comercio' comercio,
              (select left(d.resumen, 300) from doctor_sesiones d where d.ticket_id = t.id order by d.id desc limit 1) resumen
            from tickets t
            where t.estado in ('rechazado', 'manual', 'error', 'requiere_usuario')
              and not (t.datos ?| array['sin_factura', 'solicitud_correo', 'bloqueo_antibot', 'en_celular', 'duplicado_de'])
              and not coalesce(t.falta_codigo, false)
              and t.actualizado between now() - interval '14 days' and now() - interval '20 minutes'
              and coalesce(t.proximo_intento, t.actualizado) < now()
              and (select count(*) from doctor_sesiones d where d.ticket_id = t.id) >= %s
              and not exists (select 1 from doctor_sesiones d where d.ticket_id = t.id and d.estado = 'corriendo'
                              and d.creado > now() - interval '45 minutes')
              and coalesce((t.datos->>'revisiones')::int, 0) < %s
              and coalesce((t.datos->>'revision_pedida')::timestamptz, 'epoch') < now() - interval '12 hours'
              and coalesce((t.datos->>'revision_fallo')::timestamptz, 'epoch') < now() - interval '1 hour'
            order by t.actualizado limit %s""", (minimo, revision.MAX_REVISIONES, limite)).fetchall()
    return sum(revision.pedir(conn, t, t["resumen"] or t["mensaje"] or "sin detalle") for t in filas)


def vigia(conn) -> None:
    """Revisión continua de lo que se puede quedar atorado SIN dueño (cada vuelta del latido, ~1 min):
    1) listo para facturar con perfil «facturar sin confirmar» → se autoriza solo (nunca espera un toque);
    2) el doctor ya agotó sus revisiones y no hay cierre → un aviso al operador (una vez) con el motivo;
    3) espera a una persona (verificación/código o portal antibot) desde hace >2 h → se le vuelve a avisar
       al operador, máximo cada 12 h."""
    n = conn.execute("""update tickets t set autorizado_en = now(), estado = 'en_cola', proximo_intento = now(),
                          mensaje = 'facturando'
                        from perfiles_fiscales p
                        where p.id = t.perfil_id and p.emitir_sin_confirmar and t.estado = 'listo'
                          and t.autorizado_en is null returning t.id""").fetchall()
    for f in n:
        print(f"[vigía] {str(f['id'])[:8]}: listo + facturar sin confirmar → se autoriza solo", flush=True)
    try:
        escalar_a_revision(conn)
    except Exception as e:
        print(f"[revision] {type(e).__name__}: {str(e)[:200]}", flush=True)
    ops = operadores(conn)
    unificar_al_dia(conn, ops)
    if not ops:
        return
    # 5) portal que bloquea bots (lo marcó el doctor): un solo aviso con los datos para hacerlo a mano
    for t in conn.execute("""select * from tickets where datos ? 'bloqueo_antibot' and not (datos ? 'aviso_bloqueo')
                             and estado in ('manual', 'rechazado', 'error', 'requiere_usuario')""").fetchall():
        perfil = conn.execute("select * from perfiles_fiscales where id = %s", (t["perfil_id"],)).fetchone() or {}
        p = {**perfil, "uso_cfdi": t["uso_cfdi"],
             "correo": correo.direccion_recepcion(t["perfil_id"]) or perfil.get("correo")}
        copiar = celular.datos_para_copiar(t["datos"], p)
        datos_ = "; ".join(f"{k}: {v}" for k, v in copiar if k not in ("RFC", "Nombre", "Código postal", "Régimen"))
        nombre = t["datos"].get("comercio") or "Un comercio"
        # En la app, «Abrir el portal» lo abre en el navegador del celular (ahí el portal sí deja pasar a una
        # persona) con los datos listos para copiar; la factura llega al buzón y se registra sola.
        url = t["datos"].get("portal") or ""
        if url and not url.startswith("http"):
            url = "https://" + url
        if url and not t["datos"].get("en_celular"):
            conn.execute("""update tickets set estado = 'requiere_usuario', mensaje = %s,
                              datos = datos || jsonb_build_object('en_celular', %s::jsonb) where id = %s""",
                         (MENSAJE_A_MANO.format(comercio=nombre),
                          json.dumps({"portal": url, "guion": None, "copiar": copiar, "firewall": "bloqueo"},
                                     ensure_ascii=False, default=str), t["id"]))
        for uid in ops:
            avisos.avisar_usuario(conn, uid, f"{nombre}: el portal bloquea al bot",
                                  f"Hay que facturarlo a mano. {datos_[:200]}. {VELO_CON_CLAUDE}",
                                  t["id"], accion="abrir", urgente=False)
        conn.execute("update tickets set datos = datos || jsonb_build_object('aviso_bloqueo', now()::text, "
                     "'aviso_operador', now()::text) where id = %s", (t["id"],))
        print(f"[vigía] bloqueo antibot: {str(t['id'])[:8]}", flush=True)
    # 4) en la cola sin que nadie lo tome desde hace >1 h (el bot está trabado o caído): aviso una vez cada 12 h
    for t in conn.execute("""select id, estado, datos->>'comercio' comercio from tickets
                             where estado in ('subido', 'leido', 'en_cola', 'procesando')
                               and coalesce(proximo_intento, actualizado) < now() - interval '1 hour'
                               and actualizado < now() - interval '1 hour'
                               and coalesce((datos->>'aviso_operador')::timestamptz, 'epoch') < now() - interval '12 hours'
                          """).fetchall():
        titulo = f"{t['comercio'] or 'Un ticket'}: lleva más de 1 h en la cola"
        cuerpo = (f"Está en «{t['estado']}» y el bot no lo ha tomado. Revisa que el servidor esté corriendo "
                  "(el latido) o si se quedó trabado.")
        for uid in ops:
            avisos.avisar_usuario(conn, uid, titulo, cuerpo, t["id"], accion="abrir", urgente=False)
        conn.execute("update tickets set datos = datos || jsonb_build_object('aviso_operador', now()::text) "
                     "where id = %s", (t["id"],))
        print(f"[vigía] cola atorada: {str(t['id'])[:8]}", flush=True)
    filas = conn.execute("""select t.id, t.estado, t.mensaje, t.datos->>'comercio' comercio, t.falta_codigo,
              (t.datos ? 'en_celular') celular,
              (select count(*) from doctor_sesiones d where d.ticket_id = t.id) sesiones,
              (select bool_or(d.estado = 'corriendo') from doctor_sesiones d where d.ticket_id = t.id) corriendo,
              t.datos->>'aviso_operador' aviso,
              coalesce((t.datos->>'revision_pedida')::timestamptz, 'epoch') > now() - make_interval(hours => %s) en_revision,
              t.datos ?| array['revision_pedida', 'revision_fallo'] revisado
            from tickets t
            where t.estado in ('rechazado', 'manual', 'error', 'requiere_usuario')
              and not (t.datos ? 'sin_factura') and not (t.datos ? 'solicitud_correo')
              and t.actualizado > now() - interval '14 days'""", (revision.ESPERA_HORAS,)).fetchall()
    for t in filas:
        nombre = t["comercio"] or "Un ticket"
        espera_persona = t["falta_codigo"] or t["celular"]
        if espera_persona:
            ultimo = conn.execute("select %s::timestamptz < now() - interval '12 hours' as viejo",
                                  (t["aviso"] or "1970-01-01",)).fetchone()["viejo"]
            atorado_2h = conn.execute("select actualizado < now() - interval '2 hours' v from tickets where id = %s",
                                      (t["id"],)).fetchone()["v"]
            if not (ultimo and atorado_2h):
                continue
            titulo, cuerpo = (f"{nombre}: sigue esperando", "Ábrelo en la app: el portal necesita a una persona "
                              "(verificación o portal que bloquea bots).")
        elif t["sesiones"] >= doctor.MAX_POR_TICKET and not t["corriendo"] and not t["aviso"]:
            if t["en_revision"] or (revision.configurada() and not t["revisado"]):
                continue   # Claude lo está viendo desde la nube (o le toca en unos minutos): aún no es del operador
            titulo, cuerpo = (f"{nombre}: sin solución automática",
                              f"El doctor lo revisó {t['sesiones']} veces y no pudo. Qué pasó: "
                              f"{(t['mensaje'] or 'sin detalle')[:150]}. {VELO_CON_CLAUDE}")
        else:
            continue
        for uid in ops:
            avisos.avisar_usuario(conn, uid, titulo, cuerpo, t["id"], accion="abrir", urgente=False)
        conn.execute("update tickets set datos = datos || jsonb_build_object('aviso_operador', now()::text) "
                     "where id = %s", (t["id"],))
        print(f"[vigía] aviso al operador: {str(t['id'])[:8]} {titulo}", flush=True)


VELO_CON_CLAUDE = "No se puede de forma automática: revísalo con Claude."
MENSAJE_A_MANO = ("{comercio} no deja que lo facturemos por ti. Toca «Abrir el portal» y captura los datos de abajo "
                  "(toca uno para copiarlo); la factura te llega a tu correo y la guardamos aquí.")


def unificar_al_dia(conn, ops: list) -> None:
    """Una vez al día: junta los comercios duplicados seguros y avisa de los dudosos (mismo nombre, otro RFC)."""
    from .sembrar_comercios import unificar, dudosos, _filas
    hecho = conn.execute("""select 1 from app_config where clave = 'unificar_ultima'
                            and valor::timestamptz > now() - interval '1 day'""").fetchone()
    if hecho:
        return
    conn.execute("""insert into app_config (clave, valor) values ('unificar_ultima', now()::text)
                    on conflict (clave) do update set valor = excluded.valor""")
    try:
        for viejo, nuevo in unificar(conn):
            print(f"[vigía] comercio {viejo} unificado en {nuevo}", flush=True)
        ya = set(json.loads((conn.execute("select valor from app_config where clave = 'dudosos_avisados'")
                             .fetchone() or {"valor": "[]"})["valor"]))
        nuevos = [p for p in dudosos(_filas(conn)) if "|".join(p) not in ya]
        if nuevos and ops:
            lista = ", ".join(f"{a} y {b}" for a, b in nuevos[:5])
            for uid in ops:
                avisos.avisar_usuario(conn, uid, "Comercios con el mismo nombre",
                                      f"No los junté porque tienen otro RFC o portal: {lista}. Revisa si son el mismo.",
                                      None, accion="abrir", urgente=False)
            conn.execute("""insert into app_config (clave, valor) values ('dudosos_avisados', %s)
                            on conflict (clave) do update set valor = excluded.valor""",
                         (json.dumps(sorted(ya | {"|".join(p) for p in nuevos})),))
    except Exception as e:
        print(f"[vigía] unificar: {e}", flush=True)


def asegurar_llaves_avisos(conn) -> None:
    """Si faltan las llaves de los avisos, se crean; si no se puede, el motivo queda en app_config
    ('avisos_error') para verlo sin entrar al servidor."""
    if conn.execute("select 1 from app_config where clave = 'vapid_publica'").fetchone():
        return
    try:
        try:
            avisos.asegurar_llaves(conn)
        except ImportError:
            # Falta una librería (la actualización no la instaló): se instala aquí, una vez por hora como máximo
            reciente = conn.execute("""select 1 from app_config where clave = 'pip_intento'
                                       and valor::timestamptz > now() - interval '1 hour'""").fetchone()
            if reciente:
                raise
            conn.execute("""insert into app_config (clave, valor) values ('pip_intento', now()::text)
                            on conflict (clave) do update set valor = excluded.valor""")
            instalar_dependencias()
            import importlib
            importlib.invalidate_caches()
            avisos.asegurar_llaves(conn)
        conn.execute("delete from app_config where clave = 'avisos_error'")
    except Exception as e:
        conn.execute("""insert into app_config (clave, valor) values ('avisos_error', %s)
                        on conflict (clave) do update set valor = excluded.valor""",
                     (f"{type(e).__name__}: {str(e)[:300]}",))


MENSAJE_PEDIDA = ("{comercio} factura por correo: ya le pedimos tu factura a su correo de facturación. "
                  "En cuanto la manden, te llega a tu correo y la ves aquí.")


def pedir_por_correo(conn) -> None:
    """Comercios que facturan por correo (datos.solicitud_correo.estado = 'pendiente'): se les manda la solicitud
    con la foto y los datos fiscales; la respuesta llega al buzón y correo.revisar la registra. Si en 3 días no
    contestan, un aviso al operador (una vez)."""
    almacen = desde_entorno()
    for t in conn.execute("""select * from tickets where datos->'solicitud_correo'->>'estado' = 'pendiente'
                             limit 3""").fetchall():
        sol = t["datos"]["solicitud_correo"]
        perfil = conn.execute("select * from perfiles_fiscales where id = %s", (t["perfil_id"],)).fetchone()
        responder = correo.enviar_solicitud(t, perfil, sol["a"], fotos_del_ticket(almacen, t))
        sol = {**sol, "estado": "enviada", "enviada": time.strftime("%Y-%m-%d %H:%M"), "responder_a": responder}
        conn.execute("""update tickets set estado = 'manual', mensaje = %s,
                          datos = (datos - 'sin_factura') || jsonb_build_object('solicitud_correo', %s::jsonb)
                        where id = %s""",
                     (MENSAJE_PEDIDA.format(comercio=t["datos"].get("comercio") or "Este comercio"),
                      json.dumps(sol), t["id"]))
        print(f"[correo] solicitud de factura enviada a {sol['a']} por {str(t['id'])[:8]}", flush=True)
    ops = operadores(conn)
    for t in conn.execute("""select id, datos->>'comercio' comercio, datos->'solicitud_correo'->>'a' a from tickets
                             where estado = 'manual' and datos->'solicitud_correo'->>'estado' = 'enviada'
                               and actualizado < now() - interval '3 days' and not (datos ? 'aviso_operador')
                          """).fetchall():
        for uid in ops:
            avisos.avisar_usuario(conn, uid, f"{t['comercio'] or 'Un comercio'}: no contesta el correo",
                                  f"Le pedimos la factura a {t['a']} hace 3 días y no ha respondido.",
                                  t["id"], accion="abrir", urgente=False)
        conn.execute("update tickets set datos = datos || jsonb_build_object('aviso_operador', now()::text) "
                     "where id = %s", (t["id"],))


def revisar_correo(conn) -> None:
    if not correo.disponible():
        return
    reciente = conn.execute("""select 1 from app_config where clave = 'correo_ultima'
                               and valor::timestamptz > now() - interval '5 minutes'""").fetchone()
    if reciente:
        return
    conn.execute("""insert into app_config (clave, valor) values ('correo_ultima', now()::text)
                    on conflict (clave) do update set valor = excluded.valor""")
    n = correo.revisar(conn, desde_entorno(), log=lambda m: print(m, flush=True))
    if n:
        print(f"[correo] {n} factura(s) del correo", flush=True)
    try:
        pedir_por_correo(conn)
    except Exception as e:
        print(f"[correo] solicitud: {e}", flush=True)
    try:
        correo.enviar_pendientes(conn, desde_entorno(), log=lambda m: print(m, flush=True))
    except Exception as e:
        correo._estado(conn, f"error al enviar: {type(e).__name__}: {str(e)[:120]}")
        raise


def latido() -> None:
    """Señal de vida: si deja de llegar, Supabase avisa al celular (ver sql/2026-12-11_doctor.sql).
    De paso atiende las revisiones pedidas al doctor (cada minuto, sin esperar a un reinicio)."""
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row) as conn:
            conn.execute("insert into latidos (host, visto) values (%s, now()) "
                         "on conflict (host) do update set visto = now()", (socket.gethostname(),))
            atender_pedidos_doctor(conn)
            asegurar_llaves_avisos(conn)
            try:   # red de seguridad: ningún ticket atorado se queda sin que el doctor entre
                revisar_atorados(conn)
            except Exception as e:
                print(f"[doctor] barrido: {e}", flush=True)
            for tarea in (rescatar_sin_salida, reintentar_con_receta_nueva):
                try:
                    tarea(conn)
                except Exception as e:
                    print(f"[{tarea.__name__}] {type(e).__name__}: {str(e)[:200]}", flush=True)
            try:   # nadie se queda esperando sin saberlo
                vigia(conn)
            except Exception as e:
                print(f"[vigía] {e}", flush=True)
            try:   # facturas que el portal solo manda por correo (cada 5 min)
                revisar_correo(conn)
            except Exception as e:
                print(f"[correo] {e}", flush=True)
            try:   # constancias de situación fiscal recién subidas: domicilio fiscal al perfil
                from .almacen import desde_entorno as _alm
                from .constancia import leer_pendientes
                leer_pendientes(conn, _alm(), log=lambda m: print(m, flush=True))
            except Exception as e:
                print(f"[constancia] {e}", flush=True)
            try:   # fotos de tickets atorados, para revisarlas desde la base en caso de duda
                from .almacen import desde_entorno
                from .revision import copiar_pendientes
                copiar_pendientes(conn, desde_entorno())
            except Exception as e:
                print(f"[revision] {e}", flush=True)
    except Exception as e:
        print(f"[latido] {e}", flush=True)


def liberar_huerfanos() -> None:
    """Al arrancar: los tickets que este servidor tenía a medias (reinicio) vuelven a la cola de inmediato.
    Los que ya estaban autorizados para emitir NO: tomar_trabajo los manda a revisión (pudo emitirse)."""
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row) as conn:
        conn.execute("select set_config('app.quien', 'sistema:reinicio', false)")
        n = conn.execute("""update tickets set estado = 'en_cola', tomado_por = null, tomado_hasta = null,
                                   proximo_intento = now(), captcha_pedido = null, pregunta_pedida = null,
                                   mensaje = 'retomando después de una actualización'
                             where estado = 'procesando' and autorizado_en is null and tomado_por like %s""",
                         (socket.gethostname() + "-%",)).rowcount
        if n:
            print(f"[inicio] {n} ticket(s) a medias regresaron a la cola", flush=True)


def limpiar_archivos() -> int:
    """Retención: las capturas de error (pueden mostrar datos personales que precarga un portal) se borran
    cuando el ticket ya se facturó, se borró o pasaron 7 días; las imágenes de código de seguridad, al día."""
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row) as conn:
        filas = conn.execute(r"""
            select o.bucket_id || '/' || o.name ruta from storage.objects o
             where o.bucket_id = 'tickets' and (
               (o.name like '%%\_error.png' and (
                   o.created_at < now() - interval '7 days'
                   or not exists (select 1 from tickets t where o.name like '%%' || t.id::text || '\_error.png'
                                  and t.estado <> 'facturado')))
               or (o.name like '%%/captcha/%%' and o.created_at < now() - interval '1 day'))""").fetchall()
        rutas = [f["ruta"] for f in filas]
        if not rutas:
            return 0
        desde_entorno().borrar(rutas)
        conn.execute("update tickets set captura_path = null where captura_path = any(%s)", (rutas,))
        conn.execute("""update tickets set captcha_path = null, captcha_audio_path = null
                         where captcha_pedido is null and captcha_path = any(%s)""", (rutas,))
        print(f"[limpieza] {len(rutas)} archivo(s) viejos borrados", flush=True)
        return len(rutas)


def probar_browserless() -> None:
    """Al arrancar, si alguien puso la llave de Browserless: se abren tres portales que ya facturamos solos, sin llenar nada,
    y el resultado queda en app_config.browserless_prueba. Así se sabe si sirve sin entrar al servidor. Si ya salió bien en
    los últimos 30 días no se repite."""
    if not navegador.disponible():
        return
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row) as conn:
            fila = conn.execute("select valor from app_config where clave = 'browserless_prueba'").fetchone()
            previa = json.loads(fila["valor"]) if fila else {}
            hace = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(previa["cuando"]) if previa else None
            if previa.get("ok") and hace < dt.timedelta(days=30):
                return
            urls = [r["url"] for r in conn.execute("""select variables->>'url' url from comercios
                       where activo and verificado and modo = 'auto' and variables->>'url' like 'https://%'
                       order by clave limit 3""")]
            res = navegador.probar(urls)
            res["cuando"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            conn.execute("""insert into app_config (clave, valor) values ('browserless_prueba', %s)
                            on conflict (clave) do update set valor = excluded.valor""", (json.dumps(res),))
            print(f"[browserless] prueba: {'bien' if res['ok'] else 'mal'} {res.get('error', '')}", flush=True)
    except Exception as e:
        print(f"[browserless] {type(e).__name__}: {navegador.sin_llave(e)[:200]}", flush=True)


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--una-vez", action="store_true")
    a.add_argument("--pausa", type=float, default=5)
    a.add_argument("--procesos", type=int, default=int(os.environ.get("FACTURA_WORKERS", "3")),
                   help="trabajadores en paralelo (cada uno con su navegador); 2 GB de RAM alcanzan para 3")
    args = a.parse_args()

    if args.una_vez or args.procesos <= 1:
        return ciclo(args.pausa, args.una_vez)

    import multiprocessing as mp
    import sys
    liberar_huerfanos()
    al_arrancar()
    mp.Process(target=probar_browserless, daemon=True).start()   # aparte: puede tardar un par de minutos
    hijos: list = []
    proxima_revision = time.time() + 60
    proximo_latido = 0.0
    proxima_limpieza = time.time() + 120
    while True:
        # Si un trabajador muere (p. ej. Chromium se cae), se levanta otro; la cola nunca se queda sola
        hijos = [h for h in hijos if h.is_alive()]
        while len(hijos) < args.procesos:
            h = mp.Process(target=ciclo, args=(args.pausa,), daemon=True)
            h.start()
            hijos.append(h)
            print(f"[inicio] trabajador {h.pid} arrancó ({len(hijos)}/{args.procesos})", flush=True)
        if time.time() >= proximo_latido:
            latido()
            proximo_latido = time.time() + 60
            if prueba_captcha.hay_una():
                mp.Process(target=prueba_captcha.proceso, daemon=True).start()
        if time.time() >= proxima_limpieza:
            proxima_limpieza = time.time() + 6 * 3600
            try:
                limpiar_archivos()
            except Exception as e:
                print(f"[limpieza] {type(e).__name__}: {str(e)[:200]}", flush=True)
        if time.time() >= proxima_revision:
            proxima_revision = time.time() + 300
            if hay_version_nueva() and sin_trabajo_en_curso():
                # Se actualiza solo: baja main y se reinicia en el mismo proceso (no depende de la terminal)
                if actualizar_codigo():
                    print("[actualización] código nuevo de GitHub: reiniciando", flush=True)
                    for h in hijos:
                        h.terminate()
                    for h in hijos:
                        h.join(timeout=20)
                    os.execv(sys.executable, [sys.executable, "-m", "backend.worker", *sys.argv[1:]])
        time.sleep(10)


def _git(*args: str) -> str:
    import subprocess
    return subprocess.run(["git", "-C", str(RAIZ.parent), *args], capture_output=True, text=True,
                          timeout=60).stdout.strip()


def hay_version_nueva() -> bool:
    try:
        _git("fetch", "-q", "origin", "main")
        local, remoto = _git("rev-parse", "HEAD"), _git("rev-parse", "origin/main")
        return bool(local and remoto and local != remoto)
    except Exception as e:
        print(f"[actualización] no se pudo revisar GitHub: {e}", flush=True)
        return False


def sin_trabajo_en_curso() -> bool:
    """No se reinicia con un ticket a medias en este servidor (p. ej. esperando un código)."""
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        n = conn.execute("select count(*) from tickets where estado = 'procesando' and tomado_hasta > now() "
                         "and tomado_por like %s", (socket.gethostname() + "-%",)).fetchone()[0]
        # El doctor casi siempre termina en menos de 7 min; si lleva más de 15 está atorado y lo que se publicó puede
        # ser justo lo que le falta (Six Flags, 30/dic/2026: 40 min de espera). Reiniciar el bot no lo corta.
        if conn.execute("select 1 from doctor_sesiones where estado = 'corriendo' "
                        "and creado > now() - interval '15 minutes' limit 1").fetchone():
            return False
    return n == 0


def instalar_dependencias() -> bool:
    import subprocess
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(RAIZ / "requirements.txt")],
                       capture_output=True, text=True, timeout=900)
    print(f"[dependencias] {'ok' if r.returncode == 0 else r.stderr[-300:]}", flush=True)
    if r.returncode:
        raise RuntimeError("pip: " + r.stderr[-300:])
    return True


def actualizar_codigo() -> bool:
    try:
        antes = _git("rev-parse", "HEAD")
        _git("pull", "-q", "--ff-only", "origin", "main")
        despues = _git("rev-parse", "HEAD")
        if despues != antes:
            try:
                instalar_dependencias()   # rápido si no cambió nada; así nunca falta una librería nueva
            except Exception as e:
                print(f"[actualización] {e}", flush=True)
        return despues != antes
    except Exception as e:
        print(f"[actualización] falló el pull: {e}", flush=True)
        return False


if __name__ == "__main__":
    main()
