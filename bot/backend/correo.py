"""
Facturas que el portal SOLO manda por correo (McDonald's, Office Depot...): el bot las lee del buzón y las
registra en la app como si el usuario las hubiera subido (mismo candado: RFC del cliente, total, UUID).

- Solo lectura: el buzón se abre en modo read-only y solo se buscan correos dirigidos a las direcciones de
  recepción (usuario+alias@gmail.com) que están en perfiles_fiscales.correo. Nunca se borra ni se envía nada.
- Credenciales en /etc/factura.env (servidor/activar-correo.sh): CORREO_USUARIO y CORREO_CLAVE (contraseña de
  aplicación de Gmail).
- Cada correo se procesa una vez (app_config 'correo_vistos'). Si la factura cuadra con UN ticket del perfil sin
  factura guardada, se suben los adjuntos y el ticket pasa por registrar_adjuntos (worker).
"""
from __future__ import annotations

import email
import hashlib
import imaplib
import io
import json
import os
import re
import zipfile
from email.header import decode_header
from email.message import Message

from . import cfdi

IMAP = os.environ.get("CORREO_IMAP", "imap.gmail.com")
DIAS = 60
UUID_RE = re.compile(r"[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}", re.I)


def disponible() -> bool:
    return bool(os.environ.get("CORREO_USUARIO") and os.environ.get("CORREO_CLAVE"))


def _nombre(parte: Message) -> str:
    n = parte.get_filename() or ""
    try:
        return "".join(t.decode(c or "utf-8", "ignore") if isinstance(t, bytes) else t for t, c in decode_header(n))
    except Exception:
        return n


def adjuntos(msg: Message) -> list[tuple[str, bytes]]:
    """(nombre, contenido) de los XML y PDF del correo; los ZIP se abren."""
    salida = []
    for parte in msg.walk():
        if parte.get_content_maintype() == "multipart":
            continue
        nombre = _nombre(parte).strip()
        datos = parte.get_payload(decode=True) or b""
        bajo = nombre.lower()
        if bajo.endswith((".xml", ".pdf")) or parte.get_content_type() in ("application/pdf", "text/xml",
                                                                             "application/xml"):
            if not bajo.endswith((".xml", ".pdf")):
                nombre += ".pdf" if parte.get_content_type() == "application/pdf" else ".xml"
            salida.append((nombre, datos))
        elif bajo.endswith(".zip") or datos[:2] == b"PK":
            try:
                with zipfile.ZipFile(io.BytesIO(datos)) as z:
                    for n in z.namelist():
                        if n.lower().endswith((".xml", ".pdf")):
                            salida.append((n.rsplit("/", 1)[-1], z.read(n)))
            except zipfile.BadZipFile:
                pass
    return salida


def datos_factura(archivos: list[tuple[str, bytes]]) -> dict | None:
    """UUID, receptor, emisor y total: del XML si viene; si no, del texto del PDF."""
    for nombre, b in archivos:
        if nombre.lower().endswith(".xml"):
            try:
                c = cfdi.leer(b)
                return {"uuid": c.uuid.upper(), "receptor": c.receptor_rfc.upper(), "emisor": c.emisor_rfc.upper(),
                        "total": float(c.total), "xml": True}
            except Exception:
                continue
    for nombre, b in archivos:
        if nombre.lower().endswith(".pdf"):
            try:
                from pypdf import PdfReader
                texto = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(b)).pages).upper()
            except Exception:
                continue
            m = UUID_RE.search(texto)
            if m:
                from .worker import total_de_pdf
                return {"uuid": m.group(0).upper(), "receptor": None, "emisor": None,
                        "total": total_de_pdf(texto), "xml": False, "texto": texto.replace(" ", "")}
    return None


def elegir_ticket(f: dict, candidatos: list[dict], rfc_perfil: str) -> dict | None:
    """El ticket del perfil (sin factura guardada) que corresponde: mismo total y, si se sabe, mismo emisor.
    Solo si hay UNO; con dos o más iguales no se adivina."""
    if f.get("receptor") and f["receptor"] != rfc_perfil.upper():
        return None
    if not f.get("xml") and rfc_perfil.upper() not in f.get("texto", ""):
        return None
    if f.get("total") is None:
        return None
    mismos = [t for t in candidatos if t.get("total") is not None and abs(float(t["total"]) - f["total"]) <= 0.5]
    if f.get("emisor") and len(mismos) > 1:
        mismos = [t for t in mismos
                  if (t.get("rfc_emisor") or "").upper().replace("-", "") == f["emisor"]] or mismos
    return mismos[0] if len(mismos) == 1 else None


def _estado(conn, texto: str) -> None:
    """Para revisar desde la base que el buzón funciona (app_config 'correo_estado')."""
    conn.execute("""insert into app_config (clave, valor) values ('correo_estado', %s)
                    on conflict (clave) do update set valor = excluded.valor""",
                 (f"{texto} · {__import__('datetime').datetime.now():%Y-%m-%d %H:%M}",))


def carpeta_todos(im) -> str:
    """«Todos los correos» de Gmail, en el idioma que tenga la cuenta (marca \\All)."""
    typ, filas = im.list()
    for f in (filas or []) if typ == "OK" else []:
        linea = f.decode(errors="ignore") if isinstance(f, bytes) else str(f)
        if "\\All" in linea:
            return linea.rsplit(' "/" ', 1)[-1].strip()
    return "INBOX"


def revisar(conn, almacen, log=print) -> int:
    """Lee los correos nuevos de las direcciones de recepción y registra las facturas. Devuelve cuántas."""
    if not disponible():
        return 0
    usuario = os.environ["CORREO_USUARIO"].lower()
    local, dominio = usuario.split("@")
    perfiles = conn.execute("""select id, user_id, rfc, lower(correo) correo from perfiles_fiscales
                               where lower(correo) like %s""", (f"{local}+%@{dominio}",)).fetchall()
    if not perfiles:
        return 0
    fila = conn.execute("select valor from app_config where clave = 'correo_vistos'").fetchone()
    vistos = set(json.loads(fila["valor"])) if fila else set()
    nuevos = 0
    im = imaplib.IMAP4_SSL(IMAP)
    try:
        try:
            im.login(usuario, os.environ["CORREO_CLAVE"])
        except imaplib.IMAP4.error as e:
            _estado(conn, f"error: no pude entrar al buzón ({str(e)[:120]})")
            raise
        _estado(conn, "ok")
        im.select(carpeta_todos(im), readonly=True)
        for p in perfiles:
            typ, ids = im.uid("search", None, "X-GM-RAW", f'"to:{p["correo"]} has:attachment newer_than:{DIAS}d"')
            for uid in (ids[0].split() if typ == "OK" and ids and ids[0] else []):
                typ, d = im.uid("fetch", uid, "(BODY.PEEK[])")
                if typ != "OK" or not d or not isinstance(d[0], tuple):
                    continue
                msg = email.message_from_bytes(d[0][1])
                clave = msg.get("Message-ID") or hashlib.sha1(d[0][1]).hexdigest()
                if clave in vistos:
                    continue
                vistos.add(clave)
                archivos = adjuntos(msg)
                f = datos_factura(archivos)
                if not f:
                    continue
                if conn.execute("select 1 from facturas where uuid_sat = %s", (f["uuid"],)).fetchone():
                    continue
                candidatos = conn.execute(
                    """select t.id, t.user_id, t.total, t.datos->>'rfc_emisor' rfc_emisor from tickets t
                       where t.perfil_id = %s and t.creado > now() - interval '90 days'
                         and t.estado in ('facturado', 'manual', 'rechazado', 'error', 'requiere_usuario')
                         and not (t.datos ? 'sin_factura') and not (t.datos ? 'adjuntos')
                         and not exists (select 1 from facturas x where x.ticket_id = t.id)""",
                    (p["id"],)).fetchall()
                t = elegir_ticket(f, candidatos, p["rfc"])
                if not t:
                    log(f"[correo] factura {f['uuid'][:8]} sin ticket claro ({len(candidatos)} candidatos)")
                    continue
                base = f"tickets/{t['user_id']}/correo/{hashlib.sha1(clave.encode()).hexdigest()[:10]}"
                rutas = [almacen.subir(f"{base}_{i}{'.xml' if n.lower().endswith('.xml') else '.pdf'}", b,
                                       "application/xml" if n.lower().endswith(".xml") else "application/pdf")
                         for i, (n, b) in enumerate(archivos)]
                conn.execute("select set_config('app.quien', 'sistema:correo', false)")
                conn.execute("""update tickets set estado = 'en_cola', intentos = 0, proximo_intento = now(),
                                  mensaje = 'guardando la factura que llegó por correo',
                                  datos = datos || jsonb_build_object('adjuntos', %s::jsonb, 'por_correo', true)
                                where id = %s""", (json.dumps(rutas), t["id"]))
                log(f"[correo] factura {f['uuid'][:8]} → ticket {str(t['id'])[:8]}")
                nuevos += 1
    finally:
        try:
            im.logout()
        except Exception:
            pass
        conn.execute("""insert into app_config (clave, valor) values ('correo_vistos', %s)
                        on conflict (clave) do update set valor = excluded.valor""",
                     (json.dumps(sorted(vistos)[-2000:]),))
    return nuevos
