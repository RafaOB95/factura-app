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


def leer_con_api(foto: bytes) -> dict:
    import anthropic
    r = anthropic.Anthropic().messages.create(
        model=os.environ.get("AGENTE_MODELO", "claude-sonnet-5-5"), max_tokens=800,
        tools=[{"name": "ticket", "description": "Datos leídos del ticket", "input_schema": ESQUEMA}],
        tool_choice={"type": "tool", "name": "ticket"},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(foto).decode()}},
            {"type": "text", "text": INSTRUCCION}]}])
    from . import uso_ia
    uso_ia.de_usage_api("lectura", os.environ.get("AGENTE_MODELO", "claude-sonnet-5-5"), getattr(r, "usage", None))
    uso = next(b for b in r.content if getattr(b, "type", None) == "tool_use")
    return _limpiar(dict(uso.input))


def leer_con_pro(foto: bytes, correr=subprocess.run) -> dict:
    from .cliente_pro import _binario
    with tempfile.TemporaryDirectory() as tmp:
        ruta = Path(tmp) / "ticket.jpg"
        ruta.write_bytes(foto)
        cmd = [_binario(), "-p", "--output-format", "json", "--json-schema", json.dumps(ESQUEMA),
               "--model", os.environ.get("AGENTE_MODELO_PRO", "sonnet"), "--permission-mode", "dontAsk",
               "--allowedTools", "Read", "--add-dir", tmp]
        r = correr(cmd, input=f"{INSTRUCCION}\n\nLa foto está en: {ruta}", capture_output=True, text=True, timeout=180,
                   cwd=tmp, env={k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"})
    salida = json.loads(r.stdout)
    from . import uso_ia
    uso_ia.de_claude_code("lectura", os.environ.get("AGENTE_MODELO_PRO", "sonnet"), salida)
    if salida.get("is_error"):
        raise RuntimeError(str(salida.get("result"))[:300])
    return _limpiar(salida.get("structured_output") or json.loads(salida.get("result") or "{}"))


def leer(foto: bytes) -> dict:
    if foto[:5] == b"%PDF-":   # ticket en PDF: se manda como imagen de la primera página
        import lector
        foto = lector.pdf_a_imagen(foto)
    if os.environ.get("ANTHROPIC_API_KEY"):
        return leer_con_api(foto)
    return leer_con_pro(foto)
