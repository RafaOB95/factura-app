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
import json
import os
import re
import socket
import tempfile
import time
from pathlib import Path
from typing import Callable

import psycopg
from psycopg.rows import dict_row

from facturador import motor
from . import cfdi
from .almacen import desde_entorno

RAIZ = Path(__file__).resolve().parents[1]
RECETAS = RAIZ / "facturador" / "recetas"


# --------------------------------------------------------------------------- utilidades de la cola

def terminar(conn, t: dict, worker: str, estado: str, mensaje: str | None = None,
             captura: str | None = None, reintentar_en: int | None = None) -> str:
    conn.execute("select terminar_trabajo(%s, %s, %s, %s, %s, %s)",
                 (t["id"], worker, estado, mensaje, captura, reintentar_en))
    return estado


def rutear(conn, t: dict) -> dict | None:
    if t.get("comercio_clave"):
        return conn.execute("select * from comercios where clave = %s", (t["comercio_clave"],)).fetchone()
    rfc = (t["datos"].get("rfc_emisor") or "").upper().replace("-", "").replace(" ", "")
    if rfc:
        c = conn.execute("select * from comercios where activo and %s = any(rfcs)", (rfc,)).fetchone()
        if c:
            return c
    nombre = " " + re.sub(r"[^a-z0-9áéíóúñ' ]", " ", (t["datos"].get("comercio") or "").lower()) + " "
    mejor = None
    for c in conn.execute("select * from comercios where activo").fetchall():
        for alias in c["alias"]:
            if f" {alias} " in nombre or (len(alias) > 4 and alias in nombre):
                if not mejor or len(alias) > mejor[0]:
                    mejor = (len(alias), c)
    return mejor[1] if mejor else None


NOMBRE_CAMPO = {"comercio_clave": "el comercio", "fecha": "la fecha", "total": "el total", "folio": "el folio",
                "id_venta": "el ID de venta", "sucursal_codigo": "la tienda", "tc": "el TC#", "tr": "el TR#",
                "folio_largo": "el folio", "codigo_facturacion": "el código de facturación"}


def lector_por_defecto(foto: bytes) -> tuple[dict, list[str]]:
    """Lee la foto con nuestro lector (OCR abierto + reglas por comercio). Sin APIs externas."""
    import lector
    with tempfile.NamedTemporaryFile(suffix=".jpg") as f:
        f.write(foto)
        f.flush()
        datos = lector.leer(f.name)
    datos.pop("_texto", None)
    alertas = [NOMBRE_CAMPO.get(k, k.replace("_", " ")) for k in datos.get("faltan", [])]
    return datos, alertas


def hay_que_leer(t: dict) -> bool:
    d = t["datos"] or {}
    # Sin datos, o la app dijo que solo mandó la foto (capturado_por = foto)
    return bool(t.get("foto_path")) and "lector" not in d and (not d or d.get("capturado_por") == "foto")


def pedir_captcha_factory(conn, almacen, t: dict, espera_max: int = 180, cada: float = 2.0):
    """
    Devuelve la función que el motor llama cuando un portal muestra un código de seguridad:
    sube la imagen, marca el ticket para que la app se la muestre al usuario y espera su respuesta.
    La resuelve una PERSONA; el bot nunca intenta leerla.
    """
    def pedir(png: bytes) -> str | None:
        ruta = almacen.subir(f"tickets/{t['user_id']}/captcha/{t['id']}.png", png, "image/png")
        conn.execute("""update tickets set captcha_path = %s, captcha_pedido = now(), captcha_respuesta = null,
                        mensaje = 'escribe el código que aparece en la imagen' where id = %s""", (ruta, t["id"]))
        limite = time.time() + espera_max
        try:
            while time.time() < limite:
                fila = conn.execute("select captcha_respuesta from tickets where id = %s", (t["id"],)).fetchone()
                if fila and fila["captcha_respuesta"]:
                    return fila["captcha_respuesta"]
                time.sleep(cada)
            return None
        finally:
            conn.execute("update tickets set captcha_pedido = null, captcha_respuesta = null where id = %s",
                         (t["id"],))
    return pedir


# --------------------------------------------------------------------------- un trabajo

def procesar_uno(conn, almacen, worker: str, *, lector: Callable = lector_por_defecto,
                 headless: bool = True, recetas: Path = RECETAS) -> str | None:
    t = conn.execute("select * from tomar_trabajo(%s, %s)", (worker, 600)).fetchone()
    if not t:
        return None
    emitiendo = t["autorizado_en"] is not None

    try:
        # 1. Leer la foto. Lo que el usuario escribió a mano gana sobre lo leído.
        if hay_que_leer(t):
            leidos, alertas = lector(almacen.bajar(t["foto_path"]))
            clave = leidos.pop("comercio_clave", None)
            datos = {**leidos, **{k: v for k, v in (t["datos"] or {}).items() if v not in (None, "")}}
            datos.setdefault("lector", "externo")   # marca que la foto ya se leyó
            if clave and not datos.get("comercio"):
                fila = conn.execute("select nombre from comercios where clave = %s", (clave,)).fetchone()
                datos["comercio"] = fila["nombre"] if fila else clave
            conn.execute("""update tickets set datos = %s, alertas = %s,
                            comercio_clave = coalesce(comercio_clave, %s) where id = %s""",
                         (json.dumps(datos, ensure_ascii=False, default=str), alertas, clave, t["id"]))
            if alertas:
                return terminar(conn, t, worker, "leido",
                                "No pudimos leer " + " ni ".join(alertas) + ". Revísalo y confirma.")
            if not t["uso_cfdi"]:
                return terminar(conn, t, worker, "leido", "datos leídos; elige el uso del CFDI para facturar")
            # Todo leído: sigue solo, sin esperar confirmación
            return terminar(conn, t, worker, "en_cola", "ticket leído; buscando en el portal del comercio")

        # 2. ¿A qué comercio y con qué receta?
        c = rutear(conn, t)
        if not c:
            return terminar(conn, t, worker, "manual", "comercio sin receta todavía")
        if t["comercio_clave"] != c["clave"]:
            conn.execute("update tickets set comercio_clave = %s where id = %s", (c["clave"], t["id"]))
        if c["modo"] == "manual" or not c["receta"]:
            return terminar(conn, t, worker, "manual",
                            c["nota"] or "este comercio no tiene facturación automática")

        perfil = conn.execute("select * from perfiles_fiscales where id = %s", (t["perfil_id"],)).fetchone()
        receta = motor.cargar_receta(recetas / f"{c['receta']}.yaml")
        ticket = {**t["datos"], "comercio": t["datos"].get("comercio") or c["nombre"]}
        if not t["uso_cfdi"]:
            return terminar(conn, t, worker, "rechazado", "falta elegir el uso del CFDI para este ticket")
        p = {k: perfil.get(k) for k in ("rfc", "nombre", "nombres", "apellidos", "cp", "regimen", "correo")}
        p["uso_cfdi"] = t["uso_cfdi"]   # el que eligió el usuario para este ticket, no el del perfil
        pedir = pedir_captcha_factory(conn, almacen, t) if c["modo"] == "asistido" else None

        with tempfile.TemporaryDirectory() as tmp:
            res = motor.facturar(receta, ticket, p, emitir=emitiendo, salida=Path(tmp),
                                 headless=headless, variables=c["variables"], pedir_captcha=pedir)

            # Simulación OK y el usuario pidió facturar sin confirmar: se autoriza y se emite ya
            if res.estado == "simulado" and perfil["emitir_sin_confirmar"] and receta.get("estado") == "verificada":
                conn.execute("update tickets set autorizado_en = now() where id = %s", (t["id"],))
                emitiendo = True
                res = motor.facturar(receta, ticket, p, emitir=True, salida=Path(tmp),
                                     headless=headless, variables=c["variables"])

            captura = None
            if res.captura and Path(res.captura).exists():
                captura = almacen.subir(f"tickets/{t['user_id']}/{t['id']}_error.png",
                                        Path(res.captura).read_bytes(), "image/png")

            if res.estado == "simulado":
                return terminar(conn, t, worker, "listo", "el portal reconoce el ticket: listo para facturar")
            if res.estado == "emitido":
                return guardar_factura(conn, almacen, t, worker, perfil, c, res)

            # Cualquier falla DESPUÉS del punto de no retorno: revisión humana, nunca reintento solo
            if res.fase == "emitir" or emitiendo:
                return terminar(conn, t, worker, "manual",
                                f"falló durante la emisión ({res.estado}): {res.mensaje}. "
                                "Revisar en el portal si la factura se generó.", captura)
            if res.estado == "requiere_usuario":
                return terminar(conn, t, worker, "requiere_usuario", res.mensaje, captura)
            if res.estado == "rechazado":
                return terminar(conn, t, worker, "rechazado", res.mensaje, captura)
            if res.estado == "incompleta":
                falta_dato = "falta el dato" in res.mensaje
                return terminar(conn, t, worker, "rechazado" if falta_dato else "manual", res.mensaje, captura)
            return terminar(conn, t, worker, "error", res.mensaje, captura,
                            reintentar_en=60 * 2 ** min(t["intentos"], 6))

    except Exception as e:  # nunca dejar un ticket tomado
        estado = "manual" if emitiendo else "error"
        return terminar(conn, t, worker, estado, f"{type(e).__name__}: {e}",
                        reintentar_en=None if emitiendo else 60 * 2 ** min(t["intentos"], 6))


def guardar_factura(conn, almacen, t, worker, perfil, comercio, res) -> str:
    xml = next((Path(a) for a in res.archivos if a.lower().endswith((".xml", ".zip"))), None)
    pdf = next((Path(a) for a in res.archivos if a.lower().endswith(".pdf")), None)
    if not xml:
        return terminar(conn, t, worker, "manual", "se emitió pero no se descargó el XML: recuperarlo en el portal")

    contenido = cfdi.extraer_xml(xml.read_bytes())
    c = cfdi.leer(contenido)
    problemas = cfdi.validar(c, rfc_receptor=perfil["rfc"], uso_cfdi=t["uso_cfdi"],
                             total_ticket=float(t["total"]) if t["total"] is not None else None)
    if comercio["rfcs"] and c.emisor_rfc not in comercio["rfcs"]:
        problemas.append(f"emisor {c.emisor_rfc} no es {comercio['nombre']}")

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

    exportar_local(t, comercio, contenido, pdf.read_bytes() if pdf else None)

    if problemas:
        return terminar(conn, t, worker, "manual", "factura emitida pero no cuadra: " + "; ".join(problemas))
    return terminar(conn, t, worker, "facturado", f"factura {c.serie or ''}{c.folio or ''} UUID {c.uuid}")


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
    hechos = [carpeta / f"{base}.xml"]
    hechos[0].write_bytes(xml)
    if pdf:
        hechos.append(carpeta / f"{base}.pdf")
        hechos[1].write_bytes(pdf)
    return hechos


# --------------------------------------------------------------------------- bucle

def main():
    a = argparse.ArgumentParser()
    a.add_argument("--una-vez", action="store_true")
    a.add_argument("--pausa", type=float, default=5)
    args = a.parse_args()

    worker = f"{socket.gethostname()}-{os.getpid()}"
    almacen = desde_entorno()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row) as conn:
        while True:
            r = procesar_uno(conn, almacen, worker)
            if r:
                print(f"[{worker}] → {r}", flush=True)
                continue
            if args.una_vez:
                break
            conn.execute("select marcar_vencidos()")
            time.sleep(args.pausa)


if __name__ == "__main__":
    main()
