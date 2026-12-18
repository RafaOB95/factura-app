"""Copia de las fotos de tickets atorados en la tabla fotos_revision (base64, reducidas) para poder verlas
desde la base cuando hay duda con un dato. Solo el servidor la toca; se borra a los 30 días o al facturar."""
import base64
import io

ATORADOS = ("rechazado", "manual", "error", "requiere_usuario")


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
