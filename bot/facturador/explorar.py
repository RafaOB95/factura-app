"""
Explora un portal de facturación SIN EMITIR: abre la URL, corre (opcional) unos pasos de receta y muestra
el texto de la página y sus campos/botones con un selector listo para usar en una receta.

    python -m facturador.explorar .doctor/caso.json --url https://portal...    (solo mirar)
    python -m facturador.explorar .doctor/caso.json --pasos borrador.yaml      (pasos: lista de acciones de receta)

Los pasos usan los mismos datos que una receta ({ticket.folio}, {perfil.rfc}...). Si el portal pide un código
de seguridad (captcha_usuario), se le pide al dueño por el celular (ver puente_captcha). Nunca uses aquí el
botón que genera la factura.
"""
from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

import yaml
from playwright.sync_api import sync_playwright

from facturador import agente, motor, puente_captcha


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("caso")
    a.add_argument("--url")
    a.add_argument("--pasos", help="YAML con una lista de pasos de receta a correr antes de mirar")
    args = a.parse_args()
    caso = json.loads(Path(args.caso).read_text(encoding="utf-8"))
    pasos = yaml.safe_load(Path(args.pasos).read_text(encoding="utf-8")) if args.pasos else []
    if isinstance(pasos, dict):
        pasos = pasos.get("pasos", [])
    url = args.url or (caso.get("ticket") or {}).get("portal")
    if url and not url.startswith("http"):
        url = "https://" + url
    res = motor.Resultado(estado="simulado", receta="explorar")
    ctx = {"ticket": caso.get("ticket") or {}, "perfil": caso.get("perfil") or {}, "hoy": time.strftime("%Y-%m-%d"),
           **(caso.get("variables") or {}), "_timeout_carga": 90, "_respuestas": {}, "_verificado": False,
           "_pedir_captcha": puente_captcha.pedir if puente_captcha.disponible() else None}
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        nav = p.chromium.launch(headless=True)
        page = nav.new_context(locale="es-MX").new_page()
        page.set_default_timeout(45_000)
        motor.escuchar_dialogos(page, ctx)
        error = None
        try:
            if url and not (pasos and "ir" in pasos[0]):
                motor.ejecutar_paso(page, {"ir": url}, ctx, res, Path(tmp))
            for paso in pasos:
                if any(k in paso for k in ("emitir", "descargar")):
                    raise SystemExit("explorar no emite ni descarga facturas")
                motor.ejecutar_paso(page, paso, ctx, res, Path(tmp))
            time.sleep(2)
        except Exception as e:   # se muestra la página tal como quedó
            error = f"{type(e).__name__}: {str(e)[:400]}"
        obs = agente.observar(page)
        print(json.dumps({"error": error, "bitacora": res.bitacora[-30:],
                          "ventanas_emergentes": ctx.get("_dialogos")}, ensure_ascii=False, indent=1))
        print(f"\nURL: {obs['url']}\nTítulo: {obs['titulo']}\n\nTEXTO DE LA PÁGINA:\n{obs['texto']}\n\nELEMENTOS:")
        for e in obs["elementos"]:
            d = {k: v for k, v in e.items() if k != "ref"}
            print(json.dumps(d, ensure_ascii=False))
        nav.close()


if __name__ == "__main__":
    main()
