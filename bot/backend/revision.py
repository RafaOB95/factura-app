"""Cuando un ticket falla, arranca la tarea de Claude "Revisar ticket fallido de Factura" (disparador por API).

Se activa con REVISION_URL y REVISION_TOKEN en /etc/factura.env (bot/servidor/activar-revision.sh). Sin ellos no
hace nada. Una sola vez por ticket (datos.revision_pedida), para no gastar ejecuciones de más.
"""
from __future__ import annotations

import os

import httpx

FALLAS = {"manual", "error", "rechazado"}


def pedir(conn, t: dict, estado: str, mensaje: str | None) -> bool:
    url, token = os.environ.get("REVISION_URL"), os.environ.get("REVISION_TOKEN")
    datos = t.get("datos") or {}
    if not url or not token or estado not in FALLAS or datos.get("revision_pedida") or datos.get("duplicado_de"):
        return False
    texto = (f"Ticket fallido: {t['id']}\nComercio: {datos.get('comercio') or t.get('comercio_clave') or '?'}\n"
             f"Estado: {estado}\nMensaje: {(mensaje or '')[:500]}")
    try:
        r = httpx.post(url, timeout=20, json={"text": texto}, headers={
            "Authorization": f"Bearer {token}", "anthropic-version": "2023-06-01",
            "anthropic-beta": "experimental-cc-routine-2026-04-01", "Content-Type": "application/json"})
        ok = r.status_code < 300
    except Exception:
        ok = False
    if ok:
        conn.execute("update tickets set datos = datos || jsonb_build_object('revision_pedida', now()::text) "
                     "where id = %s", (t["id"],))
    return ok
