"""
Facturas que el portal SOLO manda por correo (McDonald's, Office Depot...): el bot las lee del buzón y las
registra en la app como si el usuario las hubiera subido (mismo candado: RFC del cliente, total, UUID).

- Cada perfil tiene una dirección de recepción (buzon+<id>@gmail.com, direccion_recepcion) que el bot usa en los
  portales; el correo real del cliente se queda en su perfil.
- Lectura: el buzón se abre en modo read-only y solo se buscan correos dirigidos a esas direcciones; nunca se borra.
- Envío: cada factura nueva (PDF y XML) se le manda una vez al correo real del cliente (enviar_pendientes).
- Credenciales en /etc/factura.env (servidor/activar-correo.sh): CORREO_USUARIO y CORREO_CLAVE (contraseña de
  aplicación de Gmail).
- Cada correo se procesa una vez (app_config 'correo_vistos'). Si la factura cuadra con UN ticket del perfil sin
  factura guardada, se suben los adjuntos y el ticket pasa por registrar_adjuntos (worker).
"""
from __future__ import annotations

import email
import hashlib
import smtplib
from email.message import EmailMessage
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


def direccion_recepcion(perfil_id) -> str | None:
    """Dirección que el bot usa en los portales para ESTE perfil (el cliente no la ve ni la configura):
    buzon+<8 caracteres del perfil>@dominio. El correo real del cliente queda en su perfil y ahí se le reenvía."""
    usuario = (os.environ.get("CORREO_USUARIO") or "").lower()
    if "@" not in usuario or not perfil_id:
        return None
    local, dominio = usuario.split("@", 1)
    return f"{local}+{str(perfil_id).replace('-', '')[:8]}@{dominio}"


def es_del_buzon(correo: str | None) -> bool:
    usuario = (os.environ.get("CORREO_USUARIO") or "").lower()
    if "@" not in usuario or not correo:
        return False
    local, dominio = usuario.split("@", 1)
    c = correo.lower()
    return c == usuario or (c.startswith(local + "+") and c.endswith("@" + dominio))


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
    perfiles = conn.execute("select id, user_id, rfc, lower(correo) correo from perfiles_fiscales").fetchall()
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
            # La dirección de recepción del perfil (y la vieja +alias si alguien la puso a mano en el perfil)
            direcciones = {direccion_recepcion(p["id"])} | ({p["correo"]} if es_del_buzon(p["correo"])
                                                             and "+" in (p["correo"] or "") else set())
            uids = []
            for d_ in direcciones:
                typ, ids = im.uid("search", None, "X-GM-RAW", f'"to:{d_} has:attachment newer_than:{DIAS}d"')
                uids += ids[0].split() if typ == "OK" and ids and ids[0] else []
            for uid in dict.fromkeys(uids):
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


# --------------------------------------------------------------------------- envío al cliente

def _cuerpo(t: dict, f: dict) -> tuple[str, str]:
    comercio = (t["datos"] or {}).get("comercio") or f.get("emisor_nombre") or "tu compra"
    total = f"${float(f['total']):,.2f}" if f.get("total") is not None else ""
    asunto = f"Tu factura de {comercio} {total}".strip()
    texto = (f"Hola,\n\nAquí está la factura de tu ticket de {comercio}"
             f"{' por ' + total if total else ''}.\n\nFolio fiscal (UUID): {f['uuid_sat']}\n"
             f"Emisor: {f.get('emisor_nombre') or f.get('emisor_rfc') or ''}\n\n"
             "También la tienes guardada en la app.\n")
    return asunto, texto


def enviar_pendientes(conn, almacen, log=print, limite: int = 5) -> int:
    """Manda al correo REAL del cliente el PDF y el XML de cada factura nueva (una sola vez por ticket).
    Solo las facturas guardadas después de activar el envío (no se reenvía lo viejo)."""
    if not disponible():
        return 0
    desde = conn.execute("select valor from app_config where clave = 'envio_desde'").fetchone()
    if not desde:
        conn.execute("insert into app_config (clave, valor) values ('envio_desde', now()::text)")
        return 0
    filas = conn.execute(
        """select f.*, t.id tid, t.datos, p.correo destino from facturas f
           join tickets t on t.id = f.ticket_id join perfiles_fiscales p on p.id = t.perfil_id
           where f.creado > %s::timestamptz and not (t.datos ? 'factura_enviada')
             and coalesce(p.correo, '') like '%%@%%'
           order by f.creado limit %s""", (desde["valor"], limite)).fetchall()
    enviados = 0
    if not filas:
        return 0
    usuario = os.environ["CORREO_USUARIO"]
    with smtplib.SMTP_SSL(os.environ.get("CORREO_SMTP", "smtp.gmail.com"), 465, timeout=30) as s:
        s.login(usuario, os.environ["CORREO_CLAVE"])
        for f in filas:
            if es_del_buzon(f["destino"]):   # nunca a nuestro propio buzón (se volvería a leer)
                continue
            asunto, texto = _cuerpo({"datos": f["datos"]}, f)
            m = EmailMessage()
            m["From"] = f"Factura <{usuario}>"
            m["To"] = f["destino"]
            m["Subject"] = asunto
            m.set_content(texto)
            for ruta, tipo, ext in ((f.get("pdf_path"), ("application", "pdf"), "pdf"),
                                    (f.get("xml_path"), ("application", "xml"), "xml")):
                if ruta:
                    try:
                        m.add_attachment(almacen.bajar(ruta), maintype=tipo[0], subtype=tipo[1],
                                         filename=f"{f['uuid_sat']}.{ext}")
                    except Exception as e:
                        log(f"[correo] no pude adjuntar {ext}: {e}")
            s.send_message(m)
            conn.execute("""update tickets set datos = datos || jsonb_build_object('factura_enviada', now()::text)
                            where id = %s""", (f["tid"],))
            log(f"[correo] factura {f['uuid_sat'][:8]} enviada al cliente")
            enviados += 1
    return enviados


# --------------------------------------------------------------------------- pedir la factura por correo

REGIMENES = {"601": "General de Ley Personas Morales", "605": "Sueldos y Salarios", "606": "Arrendamiento",
             "612": "Personas Físicas con Actividades Empresariales y Profesionales", "616": "Sin obligaciones fiscales",
             "621": "Incorporación Fiscal", "626": "Régimen Simplificado de Confianza"}
CORREO_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


FORMAS_PAGO = {"01": "Efectivo", "02": "Cheque", "03": "Transferencia", "04": "Tarjeta de crédito",
               "05": "Monedero electrónico", "28": "Tarjeta de débito"}


def texto_solicitud(t: dict, perfil: dict, responder_a: str) -> tuple[str, str]:
    """Correo al comercio: datos del ticket y fiscales en palabras; que respondan a este mismo correo
    (el Reply-To es la dirección de recepción del perfil)."""
    from facturador.motor import USOS_CFDI
    d = t.get("datos") or {}
    comercio = d.get("comercio") or "su negocio"
    total = f"${float(t['total']):,.2f}" if t.get("total") is not None else ""
    lineas = [f"Fecha de compra: {t.get('fecha_compra') or d.get('fecha') or ''}", f"Total: {total}"]
    for k, et in (("folio", "Folio / ticket"), ("sucursal", "Sucursal")):
        if d.get(k):
            lineas.append(f"{et}: {d[k]}")
    if d.get("forma_pago_sat"):
        lineas.append(f"Forma de pago: {FORMAS_PAGO.get(str(d['forma_pago_sat']), d['forma_pago_sat'])}")
    reg, uso = str(perfil.get("regimen") or ""), str(t.get("uso_cfdi") or "G03")
    asunto = f"Solicitud de factura - ticket del {t.get('fecha_compra') or ''} por {total}".strip()
    texto = (f"Buen día,\n\nPor medio de este correo solicito la factura de mi consumo en {comercio}. "
             "Adjunto la foto del ticket.\n\n" + "\n".join(lineas) +
             "\n\nDatos fiscales:\n"
             f"RFC: {perfil.get('rfc')}\nNombre / razón social: {perfil.get('nombre')}\n"
             f"Código postal: {perfil.get('cp')}\nRégimen fiscal: {reg} - {REGIMENES.get(reg, '')}\n"
             f"Uso del CFDI: {uso} - {USOS_CFDI.get(uso, '')}\n\n"
             "Les agradeceré enviarla respondiendo a este correo.\n\n"
             f"Gracias,\n{perfil.get('nombre')}\n")
    return asunto, texto


def enviar_solicitud(t: dict, perfil: dict, destino: str, fotos: list[bytes]) -> str:
    """Manda la solicitud al comercio; las respuestas van a la dirección de recepción del perfil."""
    usuario = os.environ["CORREO_USUARIO"]
    responder = direccion_recepcion(t["perfil_id"]) or usuario
    asunto, texto = texto_solicitud(t, perfil, responder)
    m = EmailMessage()
    m["From"] = f"{perfil.get('nombre') or 'Factura'} <{usuario}>"
    m["To"] = destino
    m["Reply-To"] = responder
    m["Subject"] = asunto
    m.set_content(texto)
    for i, b in enumerate(fotos):
        m.add_attachment(b, maintype="image", subtype="jpeg", filename=f"ticket_{i + 1}.jpg")
    with smtplib.SMTP_SSL(os.environ.get("CORREO_SMTP", "smtp.gmail.com"), 465, timeout=30) as s:
        s.login(usuario, os.environ["CORREO_CLAVE"])
        s.send_message(m)
    return responder
