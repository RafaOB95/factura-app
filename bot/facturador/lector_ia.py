"""
Lectura de respaldo: cuando el OCR no saca algún dato, Claude mira la foto del ticket.

Funciona con API key (ANTHROPIC_API_KEY) o, en el piloto, con la suscripción vía Claude Code.
Solo devuelve lo que se ve en el ticket; nunca inventa.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

CAMPOS = {
    "comercio": "nombre comercial (p. ej. Sam's Club, OXXO, Pemex)",
    "rfc_emisor": "RFC del emisor tal como aparece",
    "fecha": "fecha de compra en formato AAAA-MM-DD",
    "total": "total pagado (número)",
    "forma_pago_sat": "01 efectivo, 04 tarjeta de crédito, 28 tarjeta de débito, 03 transferencia; vacío si no se sabe",
    "portal": "página web para facturar impresa en el ticket",
    "folio": "folio, número de ticket o código de facturación principal",
    "otros": "objeto con otros números que pide el portal para facturar (TC#, TR#, tienda, transacción, etc.)",
    "numeros": ("lista de TODOS los números de identificación impresos (folio, ticket, pedido, entrega, orden, "
                "transacción, referencia, folio para facturación), cada uno como {etiqueta: texto impreso junto al "
                "número, valor: el número tal cual}. Sin teléfonos, códigos de barras ni fechas."),
}

ESQUEMA = {"type": "object", "properties": {
    **{k: {"type": "string"} for k in CAMPOS if k not in ("total", "otros", "numeros")},
    "total": {"type": "number"}, "otros": {"type": "object"},
    "numeros": {"type": "array", "items": {"type": "object", "properties": {
        "etiqueta": {"type": "string"}, "valor": {"type": "string"}}}}}}

INSTRUCCION = ("Eres el lector de tickets de una app de facturación en México. Lee la foto del ticket y devuelve SOLO "
               "lo que se ve impreso; deja vacío lo que no se lea. Campos:\n"
               + "\n".join(f"- {k}: {v}" for k, v in CAMPOS.items()))


def _limpiar(d: dict) -> dict:
    out = {k: v for k, v in d.items() if v not in (None, "", {}, [])}
    if "numeros" in out:
        out["numeros"] = [{"etiqueta": str(n.get("etiqueta", "")).strip(), "valor": str(n.get("valor", "")).strip()}
                          for n in out["numeros"] if isinstance(n, dict) and str(n.get("valor", "")).strip()]
    otros = out.pop("otros", {}) or {}
    for k, v in otros.items():
        k = re.sub(r"[^a-z0-9]+", "_", str(k).strip().lower()).strip("_")
        if k and v not in (None, "") and k not in out:
            out[k] = str(v)
    if "rfc_emisor" in out:
        out["rfc_emisor"] = str(out["rfc_emisor"]).upper().replace("-", "").replace(" ", "")
    if "total" in out:
        try:
            out["total"] = round(float(str(out["total"]).replace(",", "").replace("$", "")), 2)
        except ValueError:
            out.pop("total")
    return out


PARTES = ("\nLas fotos son PARTES DEL MISMO TICKET, en orden de arriba a abajo; entre una y otra se repiten "
          "algunos renglones (no los cuentes dos veces).")


def _lista(foto) -> list[bytes]:
    fotos = foto if isinstance(foto, (list, tuple)) else [foto]
    salida = []
    for f in fotos:
        if f[:5] == b"%PDF-":   # ticket en PDF: se manda como imagen de la primera página
            import lector
            f = lector.pdf_a_imagen(f)
        salida.append(f)
    return salida


def _imagenes(fotos: list[bytes]) -> list[dict]:
    return [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(f).decode()}} for f in fotos]


def leer_con_api(foto) -> dict:
    import anthropic
    fotos = _lista(foto)
    r = anthropic.Anthropic().messages.create(
        model=os.environ.get("AGENTE_MODELO", "claude-sonnet-5-5"), max_tokens=800,
        tools=[{"name": "ticket", "description": "Datos leídos del ticket", "input_schema": ESQUEMA}],
        tool_choice={"type": "tool", "name": "ticket"},
        messages=[{"role": "user", "content": _imagenes(fotos) + [
            {"type": "text", "text": INSTRUCCION + (PARTES if len(fotos) > 1 else "")}]}])
    from . import uso_ia
    uso_ia.de_usage_api("lectura", os.environ.get("AGENTE_MODELO", "claude-sonnet-5-5"), getattr(r, "usage", None))
    uso = next(b for b in r.content if getattr(b, "type", None) == "tool_use")
    return _limpiar(dict(uso.input))


def _guardar(tmp: str, fotos: list[bytes]) -> str:
    rutas = []
    for i, f in enumerate(fotos, 1):
        r = Path(tmp) / f"ticket_{i}.jpg"
        r.write_bytes(f)
        rutas.append(str(r))
    return ", ".join(rutas)


def leer_con_pro(foto, correr=subprocess.run) -> dict:
    from .cliente_pro import _binario
    fotos = _lista(foto)
    with tempfile.TemporaryDirectory() as tmp:
        ruta = _guardar(tmp, fotos)
        cmd = [_binario(), "-p", "--output-format", "json", "--json-schema", json.dumps(ESQUEMA),
               "--model", os.environ.get("AGENTE_MODELO_PRO", "sonnet"), "--permission-mode", "dontAsk",
               "--allowedTools", "Read", "--add-dir", tmp]
        texto = INSTRUCCION + (PARTES if len(fotos) > 1 else "")
        r = correr(cmd, input=f"{texto}\n\n{'Las fotos están en' if len(fotos) > 1 else 'La foto está en'}: {ruta}",
                   capture_output=True, text=True, timeout=180,
                   cwd=tmp, env={k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"})
    salida = json.loads(r.stdout)
    from . import uso_ia
    uso_ia.de_claude_code("lectura", os.environ.get("AGENTE_MODELO_PRO", "sonnet"), salida)
    if salida.get("is_error"):
        raise RuntimeError(str(salida.get("result"))[:300])
    return _limpiar(salida.get("structured_output") or json.loads(salida.get("result") or "{}"))


def leer(foto) -> dict:
    """foto: bytes de una imagen/PDF, o lista de partes de un ticket largo (de arriba a abajo)."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return leer_con_api(foto)
    return leer_con_pro(foto)


# --------------------------------------------------------------------------- relectura enfocada
def releer(foto, campos: dict[str, str], motivo: str, correr=subprocess.run,
           instruccion: str | None = None) -> dict[str, str]:
    """
    El portal rechazó el ticket ("no encontrado", "debe tener 18 dígitos"...): se vuelve a leer la foto
    mirando SOLO los números que usa el portal. Devuelve {campo: valor} con lo que se ve impreso (puede ser
    igual a lo que ya teníamos). Nunca inventa: si un número no se lee completo, lo deja vacío.
    """
    fotos = _lista(foto)
    esquema = {"type": "object", "properties": {k: {"type": "string"} for k in campos}}
    texto = ("Eres el lector de tickets de una app de facturación en México. El portal del comercio rechazó estos "
             f"datos con el mensaje: «{motivo[:300]}». Vuelve a leer la foto con mucho cuidado, dígito por dígito, "
             "SOLO estos campos (entre paréntesis lo que leímos antes, que puede tener un dígito de más, de menos "
             "o confundido, p. ej. 0/8, 1/7, 5/6; revisa también el número bajo el código de barras):\n"
             + "\n".join(f"- {k} (antes: {v})" for k, v in campos.items())
             + "\nDevuelve cada número tal como está impreso, sin espacios. Si no se ve completo, déjalo vacío.")
    texto = (instruccion or texto) + (PARTES if len(fotos) > 1 else "")
    if os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic
        modelo = os.environ.get("AGENTE_MODELO", "claude-sonnet-5-5")
        r = anthropic.Anthropic().messages.create(
            model=modelo, max_tokens=400,
            tools=[{"name": "ticket", "description": "Números releídos", "input_schema": esquema}],
            tool_choice={"type": "tool", "name": "ticket"},
            messages=[{"role": "user", "content": _imagenes(fotos) + [{"type": "text", "text": texto}]}])
        from . import uso_ia
        uso_ia.de_usage_api("relectura", modelo, getattr(r, "usage", None))
        salida = dict(next(b for b in r.content if getattr(b, "type", None) == "tool_use").input)
    else:
        from .cliente_pro import _binario
        modelo = os.environ.get("AGENTE_MODELO_PRO", "sonnet")
        with tempfile.TemporaryDirectory() as tmp:
            ruta = _guardar(tmp, fotos)
            cmd = [_binario(), "-p", "--output-format", "json", "--json-schema", json.dumps(esquema),
                   "--model", modelo, "--permission-mode", "dontAsk", "--allowedTools", "Read", "--add-dir", tmp]
            r = correr(cmd, input=f"{texto}\n\nFotos: {ruta}", capture_output=True, text=True,
                       timeout=180, cwd=tmp, env={k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"})
        res = json.loads(r.stdout)
        from . import uso_ia
        uso_ia.de_claude_code("relectura", modelo, res)
        if res.get("is_error"):
            raise RuntimeError(str(res.get("result"))[:300])
        salida = res.get("structured_output") or json.loads(res.get("result") or "{}")
    return {k: re.sub(r"\s+", "", str(v)) for k, v in salida.items() if k in campos and str(v or "").strip()}


def releer_direccion(foto, antes: str, correr=subprocess.run) -> list[str]:
    """La página para facturar que leímos no abre: se vuelve a mirar en la foto, letra por letra. Devuelve las lecturas
    posibles, de la más a la menos segura (la misma de antes si así está impresa)."""
    d = releer(foto, {"portal": antes, "portal_2": ""}, "", correr, instruccion=(
        "Eres el lector de tickets de una app de facturación en México. La página para facturar que leímos en este "
        f"ticket no abre: «{antes[:300]}». Vuelve a mirar en la foto la dirección impresa, letra por letra. Puede venir "
        "partida en dos o más renglones: únela sin espacios. Fíjate en lo que se confunde: 1/l/i, 0/o, 5/s, 8/b, rn/m, "
        "y en puntos, guiones y diagonales.\n- portal: la dirección tal como está impresa.\n- portal_2: si alguna letra "
        "es dudosa, la segunda lectura más probable; si no hay duda, vacío.\nSolo lo que se ve en la foto: no la "
        "completes con lo que sepas del comercio. Si no se ve ninguna, deja los dos vacíos."))
    urls = [d[k].lower() if "/" not in d[k].split("//")[-1] else d[k] for k in ("portal", "portal_2") if "." in d.get(k, "")]
    return list(dict.fromkeys(u if u.lower().startswith("http") else "https://" + u.lstrip("/") for u in urls))


def responder_pregunta(foto, motivo: str, campos: list[dict], datos: dict, captura: bytes | None = None) -> dict:
    """
    El portal pide un dato que la receta no tenía mapeado. En vez de preguntarle al cliente, la IA mira la foto
    del ticket (y la captura del portal) y contesta cada campo. Devuelve {sel: valor} solo con lo que está seguro;
    lo que no se puede saber queda fuera. Nunca inventa.
    """
    fotos = _lista(foto) + ([captura] if captura else [])
    claves = {f"c{i}": c for i, c in enumerate(campos)}
    esquema = {"type": "object", "properties": {k: {"type": "string"} for k in claves}}
    conocidos = {k: v for k, v in (datos or {}).items()
                 if k not in ("texto", "lineas", "escaner", "candidatos", "respuestas") and v not in (None, "", [], {})}
    texto = ("Eres el asistente de una app que factura tickets en México. El portal del comercio pide estos datos "
             f"(motivo: «{(motivo or '')[:300]}»):\n"
             + "\n".join(f"- {k}: etiqueta «{c.get('etiqueta') or c.get('sel')}»"
                         + (f", opciones: {c['opciones'][:60]}" if c.get("opciones") else "") for k, c in claves.items())
             + f"\nDatos que ya leímos del ticket: {json.dumps(conocidos, ensure_ascii=False, default=str)[:3000]}\n"
             "Las primeras imágenes son el ticket; la última (si hay más de una) es la pantalla del portal. "
             "Contesta cada campo con el valor exacto que va en el portal: si hay opciones, copia una de ellas tal "
             "cual. Si NO estás seguro, deja el campo vacío. No inventes.")
    if os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic
        modelo = os.environ.get("AGENTE_MODELO", "claude-sonnet-5-5")
        r = anthropic.Anthropic().messages.create(
            model=modelo, max_tokens=400,
            tools=[{"name": "respuesta", "description": "Valores para el portal", "input_schema": esquema}],
            tool_choice={"type": "tool", "name": "respuesta"},
            messages=[{"role": "user", "content": _imagenes(fotos) + [{"type": "text", "text": texto}]}])
        from . import uso_ia
        uso_ia.de_usage_api("pregunta", modelo, getattr(r, "usage", None))
        salida = dict(next(b for b in r.content if getattr(b, "type", None) == "tool_use").input)
    else:
        from .cliente_pro import _binario
        modelo = os.environ.get("AGENTE_MODELO_PRO", "sonnet")
        with tempfile.TemporaryDirectory() as tmp:
            ruta = _guardar(tmp, fotos)
            cmd = [_binario(), "-p", "--output-format", "json", "--json-schema", json.dumps(esquema),
                   "--model", modelo, "--permission-mode", "dontAsk", "--allowedTools", "Read", "--add-dir", tmp]
            r = correr(cmd, input=f"{texto}\n\nImágenes: {ruta}", capture_output=True, text=True,
                       timeout=180, cwd=tmp, env={k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"})
        res = json.loads(r.stdout)
        from . import uso_ia
        uso_ia.de_claude_code("pregunta", modelo, res)
        if res.get("is_error"):
            raise RuntimeError(str(res.get("result"))[:300])
        salida = res.get("structured_output") or json.loads(res.get("result") or "{}")
    out = {}
    for k, c in claves.items():
        v = str(salida.get(k) or "").strip()
        if not v:
            continue
        if c.get("opciones") and v not in [str(o) for o in c["opciones"]]:
            continue   # una opción que no existe es un invento
        out[c.get("sel") or c.get("etiqueta")] = v
    return out


def json_texto(texto: str, esquema: dict, tipo: str = "correo", correr=subprocess.run) -> dict:
    """Pregunta de solo texto con respuesta en JSON (esquema). Modelo chico: es clasificar y redactar corto."""
    from . import uso_ia
    if os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic
        modelo = os.environ.get("CORREO_MODELO", "claude-haiku-5-5")
        r = anthropic.Anthropic().messages.create(
            model=modelo, max_tokens=600,
            tools=[{"name": "respuesta", "description": "Respuesta", "input_schema": esquema}],
            tool_choice={"type": "tool", "name": "respuesta"},
            messages=[{"role": "user", "content": texto}])
        uso_ia.de_usage_api(tipo, modelo, getattr(r, "usage", None))
        return dict(next(b for b in r.content if getattr(b, "type", None) == "tool_use").input)
    from .cliente_pro import _binario
    modelo = os.environ.get("CORREO_MODELO_PRO", "haiku")
    with tempfile.TemporaryDirectory() as tmp:
        cmd = [_binario(), "-p", "--output-format", "json", "--json-schema", json.dumps(esquema),
               "--model", modelo, "--permission-mode", "dontAsk"]
        r = correr(cmd, input=texto, capture_output=True, text=True, timeout=180, cwd=tmp,
                   env={k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"})
    res = json.loads(r.stdout)
    uso_ia.de_claude_code(tipo, modelo, res)
    if res.get("is_error"):
        raise RuntimeError(str(res.get("result"))[:300])
    return res.get("structured_output") or json.loads(res.get("result") or "{}")
