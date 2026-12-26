"""
Explora un portal de facturación SIN EMITIR. El navegador queda ABIERTO entre llamadas (un proceso de fondo
por sesión del doctor), así cada llamada continúa donde se quedó la anterior y el código de seguridad se pide
una sola vez.

    python -m facturador.explorar .doctor/caso.json --url https://portal...     abre (o reabre) la URL
    python -m facturador.explorar .doctor/caso.json --pasos .doctor/p.yaml      corre esos pasos desde donde va
    python -m facturador.explorar .doctor/caso.json                             solo muestra la página actual
    python -m facturador.explorar .doctor/caso.json --reiniciar --url ...       cierra el navegador y empieza de cero

Los pasos usan los mismos datos que una receta ({ticket.folio}, {perfil.rfc}...). Si el portal pide un código
de seguridad (captcha_usuario), se le pide al dueño por el celular. Nunca uses aquí el botón que emite.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml


def _sock_path() -> Path:
    base = Path(os.environ.get("DOCTOR_PUENTE") or tempfile.gettempdir()).parent
    return base / "explorar.sock"


def _enviar(orden: dict, espera: int = 900) -> str:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(espera)
    s.connect(str(_sock_path()))
    s.sendall(json.dumps(orden).encode() + b"\n")
    partes = []
    while True:
        b = s.recv(65536)
        if not b:
            break
        partes.append(b)
    s.close()
    return b"".join(partes).decode()


def _vivo() -> bool:
    try:
        return _enviar({"ping": True}, 5) == "pong"
    except OSError:
        return False


def servidor(caso_path: str) -> None:
    from playwright.sync_api import sync_playwright
    from facturador import agente, motor, puente_captcha

    caso = json.loads(Path(caso_path).read_text(encoding="utf-8"))
    res = motor.Resultado(estado="simulado", receta="explorar")
    foto = Path(caso_path).parent / "ticket_1.jpg"   # para pasos con adjuntar {ticket._foto}
    if foto.is_file():
        caso["ticket"] = {**(caso.get("ticket") or {}), "_foto": str(foto.resolve())}
    ctx = {"ticket": caso.get("ticket") or {}, "perfil": caso.get("perfil") or {}, "hoy": time.strftime("%Y-%m-%d"),
           **(caso.get("variables") or {}), "_timeout_carga": 90, "_respuestas": {}, "_verificado": False,
           "_pedir_captcha": puente_captcha.pedir if puente_captcha.disponible() else None}
    sp = _sock_path()
    sp.unlink(missing_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sp))
    srv.listen(1)
    srv.settimeout(1800)                      # 30 min sin órdenes: se cierra solo
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        nav = p.chromium.launch(headless=True)
        page = nav.new_context(locale="es-MX").new_page()
        page.set_default_timeout(45_000)
        motor.escuchar_dialogos(page, ctx)
        while True:
            try:
                con, _ = srv.accept()
            except socket.timeout:
                break
            with con:
                linea = b""
                while not linea.endswith(b"\n"):
                    b = con.recv(65536)
                    if not b:
                        break
                    linea += b
                orden = json.loads(linea or b"{}")
                if orden.get("ping"):
                    con.sendall(b"pong")
                    continue
                if orden.get("cerrar"):
                    con.sendall(b"cerrado")
                    break
                error, inicio = None, len(res.bitacora)
                try:
                    if orden.get("url"):
                        motor.ejecutar_paso(page, {"ir": orden["url"]}, ctx, res, Path(tmp))
                    for paso in orden.get("pasos") or []:
                        if any(k in paso for k in ("emitir", "descargar")):
                            raise ValueError("explorar no emite ni descarga facturas")
                        motor.ejecutar_paso(page, paso, ctx, res, Path(tmp))
                    time.sleep(2)
                except Exception as e:
                    error = f"{type(e).__name__}: {str(e)[:400]}"
                try:
                    obs = agente.observar(page)
                except Exception as e:
                    obs = {"url": page.url, "titulo": "", "texto": f"(no se pudo leer la página: {e})", "elementos": []}
                salida = [json.dumps({"error": error, "bitacora": res.bitacora[inicio:][-30:],
                                      "ventanas_emergentes": ctx.get("_dialogos")}, ensure_ascii=False, indent=1),
                          f"\nURL: {obs['url']}\nTítulo: {obs['titulo']}\n\nTEXTO DE LA PÁGINA:\n{obs['texto']}\n\nELEMENTOS:"]
                salida += [json.dumps({k: v for k, v in e.items() if k != "ref"}, ensure_ascii=False)
                           for e in obs["elementos"]]
                con.sendall("\n".join(salida).encode())
        nav.close()
    sp.unlink(missing_ok=True)


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("caso")
    a.add_argument("--url")
    a.add_argument("--pasos", help="YAML con una lista de pasos de receta a correr desde donde va el navegador")
    a.add_argument("--reiniciar", action="store_true")
    a.add_argument("--servidor", action="store_true", help=argparse.SUPPRESS)
    args = a.parse_args()
    if args.servidor:
        return servidor(args.caso)
    if args.reiniciar and _vivo():
        _enviar({"cerrar": True}, 30)
        time.sleep(1)
    nuevo = not _vivo()
    if nuevo:
        subprocess.Popen([sys.executable, "-m", "facturador.explorar", args.caso, "--servidor"],
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            time.sleep(1)
            if _vivo():
                break
        else:
            raise SystemExit("no arrancó el navegador de exploración")
    pasos = yaml.safe_load(Path(args.pasos).read_text(encoding="utf-8")) if args.pasos else []
    if isinstance(pasos, dict):
        pasos = pasos.get("pasos", [])
    url = args.url
    if nuevo and not url and not (pasos and "ir" in pasos[0]):
        caso = json.loads(Path(args.caso).read_text(encoding="utf-8"))
        url = (caso.get("ticket") or {}).get("portal")
    if url and not url.startswith("http"):
        url = "https://" + url
    print(("(navegador nuevo)\n" if nuevo else "(continúa en el mismo navegador)\n") + _enviar({"url": url, "pasos": pasos}))


if __name__ == "__main__":
    main()
