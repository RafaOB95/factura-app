"""
Puente para que el doctor (o una prueba a mano) pida un código de seguridad a una persona.

Las herramientas de prueba (probar/explorar) corren sin acceso a la base de datos: escriben la imagen en
$DOCTOR_PUENTE/captcha.png y esperan $DOCTOR_PUENTE/respuesta.txt. El proceso del doctor (que sí tiene acceso)
se la muestra al dueño en la app, le avisa al celular y escribe la respuesta.
"""
from __future__ import annotations

import os
import time
from pathlib import Path


def disponible() -> bool:
    return bool(os.environ.get("DOCTOR_PUENTE"))


def pedir(png: bytes, aviso: str | None = None, espera: int = 300, **_) -> str | None:
    d = Path(os.environ["DOCTOR_PUENTE"])
    d.mkdir(parents=True, exist_ok=True)
    (d / "respuesta.txt").unlink(missing_ok=True)
    (d / "aviso.txt").write_text(aviso or "", encoding="utf-8")
    tmp = d / "captcha.png.tmp"
    tmp.write_bytes(png)
    tmp.rename(d / "captcha.png")                    # aparece completo, nunca a medias
    limite = time.time() + espera
    while time.time() < limite:
        r = d / "respuesta.txt"
        if r.exists():
            codigo = r.read_text(encoding="utf-8").strip()
            r.unlink(missing_ok=True)
            return codigo or None
        time.sleep(2)
    (d / "captcha.png").unlink(missing_ok=True)
    return None
