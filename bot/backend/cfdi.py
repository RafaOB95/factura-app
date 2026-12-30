"""
Lectura y validación de un CFDI (XML timbrado) recién descargado del portal.

Antes de guardar una factura en la bóveda revisamos que sea de verdad la que pedimos:
que esté timbrada (tenga UUID), que el receptor sea el RFC del usuario, que el emisor
sea el comercio y que el total cuadre con el ticket.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

NS_CFDI = {"http://www.sat.gob.mx/cfd/4", "http://www.sat.gob.mx/cfd/3"}
NS_TFD = "http://www.sat.gob.mx/TimbreFiscalDigital"


def _norm(s: str) -> str:
    import re
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z0-9&Ñ]+", " ", s).strip()


class CFDIInvalido(Exception):
    pass


@dataclass
class CFDI:
    uuid: str
    version: str
    serie: str | None
    folio: str | None
    fecha: str
    emisor_rfc: str
    emisor_nombre: str | None
    receptor_rfc: str
    receptor_nombre: str | None
    uso_cfdi: str | None
    subtotal: Decimal
    total: Decimal
    tipo: str
    receptor_cp: str | None = None
    receptor_regimen: str | None = None


def extraer_xml(contenido: bytes) -> bytes:
    """Algunos portales (Edicom) entregan el XML dentro de un ZIP."""
    if contenido[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            xmls = [n for n in z.namelist() if n.lower().endswith(".xml")]
            if not xmls:
                raise CFDIInvalido("el ZIP no trae ningún XML")
            return z.read(xmls[0])
    return contenido


def leer(contenido: bytes) -> CFDI:
    # El XML viene de un tercero: no se resuelven entidades externas (ElementTree no lo hace)
    try:
        raiz = ET.fromstring(extraer_xml(contenido))
    except ET.ParseError as e:
        raise CFDIInvalido(f"XML mal formado: {e}") from None

    ns = raiz.tag[1:].split("}")[0] if raiz.tag.startswith("{") else ""
    if ns not in NS_CFDI or not raiz.tag.endswith("Comprobante"):
        raise CFDIInvalido("no es un CFDI (falta cfdi:Comprobante)")

    def hijo(nombre: str):
        return raiz.find(f"{{{ns}}}{nombre}")

    emisor, receptor = hijo("Emisor"), hijo("Receptor")
    timbre = raiz.find(f".//{{{NS_TFD}}}TimbreFiscalDigital")
    if emisor is None or receptor is None:
        raise CFDIInvalido("faltan Emisor o Receptor")
    if timbre is None or not timbre.get("UUID"):
        raise CFDIInvalido("el CFDI no está timbrado (sin UUID)")

    return CFDI(
        uuid=timbre.get("UUID").upper(),
        version=raiz.get("Version", ""),
        serie=raiz.get("Serie"),
        folio=raiz.get("Folio"),
        fecha=raiz.get("Fecha", ""),
        emisor_rfc=emisor.get("Rfc", "").upper(),
        emisor_nombre=emisor.get("Nombre"),
        receptor_rfc=receptor.get("Rfc", "").upper(),
        receptor_nombre=receptor.get("Nombre"),
        uso_cfdi=receptor.get("UsoCFDI"),
        subtotal=Decimal(raiz.get("SubTotal", "0")),
        total=Decimal(raiz.get("Total", "0")),
        tipo=raiz.get("TipoDeComprobante", ""),
        receptor_cp=receptor.get("DomicilioFiscalReceptor"),
        receptor_regimen=receptor.get("RegimenFiscalReceptor"),
    )


def validar(c: CFDI, *, rfc_receptor: str, total_ticket: float | None,
            rfc_emisor: str | None = None, uso_cfdi: str | None = None,
            nombre: str | None = None, cp: str | None = None, regimen: str | None = None,
            tolerancia: Decimal = Decimal("1.00"), otros_totales: list[float] = ()) -> list[str]:
    """Devuelve una lista de problemas. Vacía = la factura es la que pedimos (CFDI 4.0: nombre, CP y
    régimen del receptor deben ser los de su constancia; si no, la factura no sirve para deducir).
    `otros_totales`: importes que también son correctos para ese ticket (sin la propina, sin el cargo por servicio)."""
    problemas = []
    if nombre and c.receptor_nombre is not None and _norm(c.receptor_nombre) != _norm(nombre):
        problemas.append(f"nombre del receptor «{c.receptor_nombre}» y en tu perfil es «{nombre}»")
    if cp and c.receptor_cp and c.receptor_cp != cp:
        problemas.append(f"código postal {c.receptor_cp} y el tuyo es {cp}")
    if regimen and c.receptor_regimen and c.receptor_regimen != str(regimen):
        problemas.append(f"régimen {c.receptor_regimen} y el tuyo es {regimen}")
    if uso_cfdi and (c.uso_cfdi or "").upper() != uso_cfdi.upper():
        problemas.append(f"uso de CFDI {c.uso_cfdi} y se pidió {uso_cfdi}")
    if c.tipo != "I":
        problemas.append(f"tipo de comprobante {c.tipo!r}, se esperaba ingreso (I)")
    if c.receptor_rfc != rfc_receptor.upper():
        problemas.append(f"receptor {c.receptor_rfc} no es {rfc_receptor}")
    if rfc_emisor and c.emisor_rfc != rfc_emisor.upper():
        problemas.append(f"emisor {c.emisor_rfc} no coincide con el ticket ({rfc_emisor})")
    if total_ticket is not None and all(abs(c.total - Decimal(str(x))) > tolerancia for x in (total_ticket, *otros_totales)):
        problemas.append(f"total {c.total} no cuadra con el ticket ({total_ticket})")
    return problemas


def leer_archivo(ruta: Path) -> CFDI:
    return leer(Path(ruta).read_bytes())
