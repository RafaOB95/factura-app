"""
Cruce de lecturas del ticket: OCR propio vs lector con IA, y valores candidatos para el portal.

La idea: ninguna de las dos lecturas es infalible, pero el portal del comercio sí valida el ticket
(la búsqueda es de solo lectura). Por eso, cuando las lecturas no coinciden o el ticket trae varios
números posibles, se guardan como candidatos y el motor los prueba en orden hasta que el portal
reconozca la compra.
"""
from __future__ import annotations

import re

# Etiquetas impresas que suelen ser el número que pide el portal, de más a menos probable
PRIORIDAD_ETIQUETAS = [r"factura", r"entrega", r"ticket", r"folio", r"transacci", r"orden", r"pedido",
                       r"referencia", r"venta"]
# Números que nunca sirven como folio (teléfonos, códigos de barras, membresías, RFC, CP)
DESCARTAR_ETIQUETAS = re.compile(r"\btel|barras|membres|\brfc\b|\bc\.?p\.?\b|autoriza|aprobaci", re.I)

# Campos donde la IA, que ve el ticket completo, manda si hay datos de las dos lecturas
MANDA_IA = ("total", "fecha", "comercio", "portal", "forma_pago_sat")


def _total(v):
    try:
        return round(float(str(v).replace(",", "").replace("$", "")), 2)
    except (TypeError, ValueError):
        return None


def _rfc(v):
    return re.sub(r"[^A-Z0-9Ñ&]", "", str(v or "").upper()) or None


def _fecha(v):
    return str(v)[:10] if v else None


COMPARABLES = {"total": _total, "fecha": _fecha, "rfc_emisor": _rfc}


def _unicos(valores) -> list:
    vistos, salida = set(), []
    for v in valores:
        if v in (None, ""):
            continue
        k = str(v)
        if k not in vistos:
            vistos.add(k)
            salida.append(v)
    return salida


def candidatos_folio(ocr: dict, ia: dict, maximo: int = 6) -> list[str]:
    """Posibles números de ticket/folio, del más al menos probable (sin repetidos)."""
    lista: list[str] = []

    def agregar(v):
        v = re.sub(r"\s+", "", str(v or ""))
        if 5 <= len(v) <= 30 and re.fullmatch(r"[A-Za-z0-9\-/]+", v) and v not in lista:
            lista.append(v)

    agregar(ocr.get("folio"))      # la regla del comercio es lo más confiable
    agregar(ia.get("folio"))

    def prioridad(n: dict) -> int:
        et = str(n.get("etiqueta", ""))
        for i, p in enumerate(PRIORIDAD_ETIQUETAS):
            if re.search(p, et, re.I):
                return i
        return len(PRIORIDAD_ETIQUETAS)

    numeros = [n for n in (ia.get("numeros") or [])
               if isinstance(n, dict) and not DESCARTAR_ETIQUETAS.search(str(n.get("etiqueta", "")))]
    for n in sorted(numeros, key=prioridad):
        agregar(n.get("valor"))
    return lista[:maximo]


def cruzar(ocr: dict, ia: dict) -> tuple[dict, list[str]]:
    """
    Une las dos lecturas. Devuelve (datos, conflictos).
    - Si ambas leyeron lo mismo, ese valor.
    - Si difieren en total, fecha o RFC: manda la IA (ve el ticket entero) y el otro valor queda como candidato.
    - Lo que solo leyó una, se toma.
    - `candidatos` lleva los valores alternativos para que el motor los pruebe en el portal.
    """
    datos = dict(ocr)
    conflictos: list[str] = []
    candidatos: dict[str, list] = {}

    for k, v in ia.items():
        if k in ("numeros", "folio"):
            continue
        if k in MANDA_IA or datos.get(k) in (None, "", []):
            datos[k] = v

    for campo, normal in COMPARABLES.items():
        a, b = normal(ocr.get(campo)), normal(ia.get(campo))
        if a is not None and b is not None and a != b:
            conflictos.append(campo)
            candidatos[campo] = _unicos([ia.get(campo), ocr.get(campo)])
            datos[campo] = ia[campo] if campo in MANDA_IA else ocr[campo]

    folios = candidatos_folio(ocr, ia)
    if folios:
        datos["folio"] = folios[0]
    if len(folios) > 1:
        candidatos["folio"] = folios

    if candidatos:
        datos["candidatos"] = candidatos
    datos["lectura_conflictos"] = conflictos
    datos["faltan"] = [f for f in ocr.get("faltan", []) if not datos.get(f)]
    return datos, conflictos
