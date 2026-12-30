"""Constancia de situación fiscal (CSF) del SAT: el cliente la sube desde su perfil y aquí se lee el domicilio
fiscal para los portales que lo piden (Corsa, 26/dic/2026). Solo se llenan los datos que el perfil no tenía."""
from __future__ import annotations

import io
import json
import re

# Etiquetas tal como las imprime el SAT en la sección «Datos del domicilio registrado»
ETIQUETAS = [
    ("cp", r"C[óo]digo Postal"),
    ("tipo_vialidad", r"Tipo de Vialidad"),
    ("calle", r"Nombre de (?:la )?Vialidad"),
    ("num_ext", r"N[úu]mero Exterior"),
    ("num_int", r"N[úu]mero Interior"),
    ("colonia", r"Nombre de la Colonia"),
    ("localidad", r"Nombre de la Localidad"),
    ("municipio", r"Nombre del Municipio o Demarcaci[óo]n Territorial"),
    ("estado", r"Nombre de la Entidad Federativa"),
    ("entre_calle", r"Entre Calle"),
    ("y_calle", r"Y Calle"),
]
_TODAS = "|".join(f"(?:{p})" for _, p in ETIQUETAS)
RFC_RE = re.compile(r"\b([A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3})\b")


def texto_pdf(contenido: bytes) -> str:
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(contenido)).pages)


def leer(texto: str) -> dict:
    """Domicilio y RFC de la constancia; un campo vacío en la constancia no se devuelve."""
    t = re.sub(r"[ \t]+", " ", texto)
    out: dict[str, str] = {}
    for clave, pat in ETIQUETAS:
        m = re.search(rf"(?:{pat})[ ]*:[ ]*(.*?)(?=\s*(?:{_TODAS})\s*:|\n|$)", t, re.I)
        if m:
            v = m.group(1).strip(" .")
            if v:
                out[clave] = v.upper()
    if "cp" in out and not re.fullmatch(r"\d{5}", out["cp"]):
        m = re.search(r"\d{5}", out["cp"])
        out["cp"] = m.group(0) if m else None
        if not out["cp"]:
            del out["cp"]
    m = RFC_RE.search(t)
    if m:
        out["rfc"] = m.group(1)
    return out


def completar(extra: dict, leido: dict) -> dict:
    """Agrega a datos_extra lo leído sin pisar lo que el cliente ya escribió."""
    nuevo = dict(extra or {})
    for k in ("calle", "num_ext", "num_int", "colonia", "municipio", "estado", "localidad", "entre_calle", "y_calle"):
        if leido.get(k) and not nuevo.get(k):
            nuevo[k] = leido[k]
    return nuevo


def leer_pendientes(conn, almacen, log=print) -> int:
    filas = conn.execute("""select id, rfc, cp, constancia_path, datos_extra from perfiles_fiscales
                            where constancia_path is not null
                              and coalesce(datos_extra->>'constancia_leida', '') <> constancia_path""").fetchall()
    n = 0
    for p in filas:
        extra = dict(p["datos_extra"] or {})
        try:
            leido = leer(texto_pdf(almacen.bajar(p["constancia_path"])))
        except Exception as e:
            log(f"[constancia] {str(p['id'])[:8]}: no se pudo leer ({type(e).__name__})")
            leido = {}
        if leido.get("rfc") and leido["rfc"] != p["rfc"]:
            extra["constancia_aviso"] = f"la constancia es del RFC {leido['rfc']}, no de {p['rfc']}"
            leido = {}
        else:
            extra.pop("constancia_aviso", None)
            if leido.get("cp") and leido["cp"] != p["cp"]:
                extra["constancia_aviso"] = f"la constancia dice código postal {leido['cp']} (el perfil tiene {p['cp']})"
        extra = completar(extra, leido)
        extra["constancia_leida"] = p["constancia_path"]
        conn.execute("update perfiles_fiscales set datos_extra = %s where id = %s",
                     (json.dumps(extra, ensure_ascii=False), p["id"]))
        log(f"[constancia] {str(p['id'])[:8]}: {', '.join(k for k in leido if k != 'rfc') or 'sin domicilio'}")
        n += 1
    return n
