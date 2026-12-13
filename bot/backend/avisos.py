"""
Avisos al celular de CADA usuario (Web Push de la app instalada), sin servicios de terceros.

Las llaves VAPID se generan solas la primera vez y se guardan en app_config (la pública la lee la app con
vapid_publica(); la privada solo la ve el servidor). El usuario activa los avisos desde la app; su
suscripción queda en push_suscripciones. Si una suscripción ya no existe (404/410), se borra.
"""
from __future__ import annotations

import base64
import json
import os

CONTACTO = os.environ.get("AVISOS_CONTACTO", "mailto:avisos@factura.app")
APP_URL = os.environ.get("APP_URL", "https://rafaob95.github.io/factura-app/")


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def asegurar_llaves(conn) -> str:
    """Devuelve la llave pública; si no hay llaves, las crea (una sola vez, la primera que llegue gana)."""
    fila = conn.execute("select valor from app_config where clave = 'vapid_publica'").fetchone()
    if fila:
        return fila[0] if not isinstance(fila, dict) else fila["valor"]
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    llave = ec.generate_private_key(ec.SECP256R1())
    privada = llave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()).decode()
    publica = _b64(llave.public_key().public_bytes(serialization.Encoding.X962,
                                                   serialization.PublicFormat.UncompressedPoint))
    conn.execute("""insert into app_config (clave, valor) values ('vapid_privada', %s), ('vapid_publica', %s)
                    on conflict (clave) do nothing""", (privada, publica))
    fila = conn.execute("select valor from app_config where clave = 'vapid_publica'").fetchone()
    return fila[0] if not isinstance(fila, dict) else fila["valor"]


def _privada(conn):
    from py_vapid import Vapid
    fila = conn.execute("select valor from app_config where clave = 'vapid_privada'").fetchone()
    if not fila:
        return None
    pem = fila[0] if not isinstance(fila, dict) else fila["valor"]
    return Vapid.from_pem(pem.encode())


def avisar_usuario(conn, user_id, titulo: str, cuerpo: str, ticket_id=None, accion: str | None = None,
                   urgente: bool = True) -> int:
    """Manda el aviso a todos los dispositivos del usuario. Devuelve a cuántos llegó. Nunca lanza error."""
    if not user_id:
        return 0
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        print("[avisos] falta pywebpush", flush=True)
        return 0
    try:
        vapid = _privada(conn)
        if not vapid:
            asegurar_llaves(conn)
            vapid = _privada(conn)
        subs = conn.execute("select id, endpoint, p256dh, auth from push_suscripciones where user_id = %s",
                            (str(user_id),)).fetchall()
    except Exception as e:
        print(f"[avisos] {type(e).__name__}: {e}", flush=True)
        return 0
    url = APP_URL + (f"?ticket={ticket_id}" if ticket_id else "") + (f"&accion={accion}" if ticket_id and accion else "")
    datos = json.dumps({"titulo": titulo, "cuerpo": cuerpo, "url": url, "etiqueta": str(ticket_id or "general")},
                       ensure_ascii=False)
    enviados = 0
    for s in subs:
        s = s if isinstance(s, dict) else dict(zip(("id", "endpoint", "p256dh", "auth"), s))
        if s["endpoint"].startswith("fcm:"):     # app de Android: por Firebase
            r = _fcm(s["endpoint"][4:], titulo, cuerpo, ticket_id, accion, urgente)
            if r == "borrar":
                conn.execute("delete from push_suscripciones where id = %s", (s["id"],))
            enviados += r is True
            continue
        try:
            webpush({"endpoint": s["endpoint"], "keys": {"p256dh": s["p256dh"], "auth": s["auth"]}}, datos,
                    vapid_private_key=vapid, vapid_claims={"sub": CONTACTO}, ttl=600,
                    headers={"Urgency": "high" if urgente else "normal"}, timeout=10)
            enviados += 1
        except WebPushException as e:
            codigo = getattr(getattr(e, "response", None), "status_code", None)
            if codigo in (404, 410):    # el usuario desinstaló la app o quitó el permiso
                conn.execute("delete from push_suscripciones where id = %s", (s["id"],))
            else:
                print(f"[avisos] no llegó ({codigo}): {str(e)[:150]}", flush=True)
        except Exception as e:
            print(f"[avisos] {type(e).__name__}: {str(e)[:150]}", flush=True)
    return enviados


# ---------------------------------------------------------------- Android (Firebase Cloud Messaging)
# Se activa con FCM_CUENTA=/etc/factura-fcm.json (la cuenta de servicio de Firebase, solo en el servidor;
# bot/servidor/activar-fcm.sh). Sin ella, los avisos a Android simplemente no se mandan.
_fcm_cred = None


def _fcm_token():
    global _fcm_cred
    ruta = os.environ.get("FCM_CUENTA")
    if not ruta or not os.path.exists(ruta):
        return None, None
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    if _fcm_cred is None:
        _fcm_cred = service_account.Credentials.from_service_account_file(
            ruta, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
    if not _fcm_cred.valid:
        _fcm_cred.refresh(Request())
    return _fcm_cred.token, _fcm_cred.project_id


def _fcm(token: str, titulo: str, cuerpo: str, ticket_id, accion, urgente: bool):
    """True si se mandó, "borrar" si el teléfono ya no existe, False si no se pudo."""
    try:
        acceso, proyecto = _fcm_token()
        if not acceso:
            return False
        import httpx
        datos = {"ticket": str(ticket_id or ""), "accion": accion or ""}
        msg = {"message": {"token": token, "notification": {"title": titulo, "body": cuerpo}, "data": datos,
                           "android": {"priority": "high" if urgente else "normal", "ttl": "600s",
                                       "notification": {"tag": str(ticket_id or "general")}}}}
        r = httpx.post(f"https://fcm.googleapis.com/v1/projects/{proyecto}/messages:send", json=msg, timeout=10,
                       headers={"Authorization": f"Bearer {acceso}"})
        if r.status_code == 200:
            return True
        if r.status_code == 404 or "UNREGISTERED" in r.text:
            return "borrar"
        print(f"[avisos] FCM {r.status_code}: {r.text[:150]}", flush=True)
    except Exception as e:
        print(f"[avisos] FCM {type(e).__name__}: {str(e)[:150]}", flush=True)
    return False
