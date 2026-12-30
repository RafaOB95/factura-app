"""Segundo nivel de reparación: cuando el doctor del servidor ya no pudo, se arranca la tarea de Claude en la nube
"Arreglar tickets fallidos de Factura" (disparador por API). También: copia de las fotos de tickets atorados.

Se activa con REVISION_URL y REVISION_TOKEN en /etc/factura.env (bot/servidor/activar-revision.sh).
OJO (30/dic/2026): `pedir` se borró sin querer el 18/dic al reescribir este archivo (#113) y el error quedó oculto en
un `except: pass`; ningún ticket le llegó a Claude en 12 días. Por eso el resultado de cada llamada queda en
app_config 'revision_estado' y pruebas/test_revision.py cubre la conexión completa con el vigía.
"""
from __future__ import annotations

import base64
import io
import os

import httpx

ATORADOS = ("rechazado", "manual", "error", "requiere_usuario")
MAX_REVISIONES = 2        # por ticket
ESPERA_HORAS = 3          # lo que se le da a la tarea antes de avisarle al operador


def configurada() -> bool:
    return bool(os.environ.get("REVISION_URL") and os.environ.get("REVISION_TOKEN"))


def _estado(conn, texto: str) -> None:
    conn.execute("""insert into app_config (clave, valor) values ('revision_estado', %s::text || ' · ' || now()::text)
                    on conflict (clave) do update set valor = excluded.valor""", (texto[:300],))


def pedir(conn, t: dict, motivo: str) -> bool:
    """Manda el ticket a la tarea de la nube. True si la tarea lo recibió."""
    if not configurada():
        _estado(conn, "sin configurar: falta REVISION_URL o REVISION_TOKEN en el servidor")
        return False
    texto = (f"Ticket fallido: {t['id']}\nComercio: {t.get('comercio') or '?'}\nEstado: {t.get('estado')}\n"
             f"El doctor del servidor ya lo intentó y no pudo: {motivo[:500]}")
    try:
        r = httpx.post(os.environ["REVISION_URL"], timeout=20, json={"text": texto}, headers={
            "Authorization": f"Bearer {os.environ['REVISION_TOKEN']}", "anthropic-version": "2023-06-01",
            "anthropic-beta": "experimental-cc-routine-2026-04-01", "Content-Type": "application/json"})
        ok, detalle = r.status_code < 300, f"HTTP {r.status_code}"
    except Exception as e:
        ok, detalle = False, type(e).__name__
    _estado(conn, f"{'ok' if ok else 'error'}: {detalle} (ticket {str(t['id'])[:8]})")
    print(f"[revision] {str(t['id'])[:8]}: {'recibida' if ok else 'no salió'} ({detalle})", flush=True)
    if ok:
        conn.execute("""update tickets set datos = datos || jsonb_build_object('revision_pedida', now()::text,
                          'revisiones', coalesce((datos->>'revisiones')::int, 0) + 1) where id = %s""", (t["id"],))
    else:   # se vuelve a intentar en 1 h (worker.escalar_a_revision)
        conn.execute("update tickets set datos = datos || jsonb_build_object('revision_fallo', now()::text) "
                     "where id = %s", (t["id"],))
    return ok


def reducir(contenido: bytes, lado: int = 1800) -> tuple[bytes, str]:
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(contenido))
        im = im.convert("RGB")
        im.thumbnail((lado, lado))
        sal = io.BytesIO()
        im.save(sal, "JPEG", quality=85)
        return sal.getvalue(), "image/jpeg"
    except Exception:
        return contenido, "application/pdf" if contenido[:4] == b"%PDF" else "image/jpeg"


def copiar_pendientes(conn, almacen, limite: int = 3) -> int:
    """Fotos de tickets atorados en la tabla fotos_revision (base64, reducidas) para poder verlas desde la base
    cuando hay duda con un dato. Solo el servidor la toca; se borra a los 30 días o al facturar."""
    conn.execute("""delete from fotos_revision f using tickets t where t.id = f.ticket_id
                    and (f.creado < now() - interval '30 days' or t.estado = 'facturado')""")
    filas = conn.execute("""select id, foto_path, datos from tickets t
                            where estado = any(%s) and foto_path is not null
                              and actualizado > now() - interval '30 days'
                              and not exists (select 1 from fotos_revision f where f.ticket_id = t.id)
                            order by actualizado desc limit %s""", (list(ATORADOS), limite)).fetchall()
    for t in filas:
        rutas = [t["foto_path"]] + list(((t["datos"] or {}).get("fotos_extra")) or [])
        for n, ruta in enumerate([r for r in rutas if r], 1):
            try:
                contenido, tipo = reducir(almacen.bajar(ruta))
            except Exception as e:
                print(f"[revision] {str(t['id'])[:8]}: {e}", flush=True)
                continue
            conn.execute("""insert into fotos_revision (ticket_id, n, tipo, b64) values (%s, %s, %s, %s)
                            on conflict do nothing""", (t["id"], n, tipo, base64.b64encode(contenido).decode()))
    return len(filas)
