"""
Prueba una receta contra el portal real SIN EMITIR (para el doctor y para diagnosticar a mano).

    python -m facturador.probar .doctor/caso.json [--receta parrot]

caso.json trae {"ticket": {...}, "perfil": {...}, "receta": "nombre"}. Imprime estado, mensaje,
bitácora, último paso y el texto de la página donde terminó. Nunca emite: corre en simulación.
"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from facturador import motor, puente_captcha

AQUI = Path(__file__).resolve().parent


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("caso")
    a.add_argument("--receta", help="nombre de la receta en facturador/recetas (por defecto la del caso)")
    args = a.parse_args()
    caso = json.loads(Path(args.caso).read_text(encoding="utf-8"))
    nombre = args.receta or caso.get("receta")
    if not nombre:
        raise SystemExit("el caso no tiene receta: indica --receta")
    receta = motor.cargar_receta(AQUI / "recetas" / f"{nombre}.yaml")
    foto = Path(args.caso).parent / "ticket_1.jpg"   # para las recetas que adjuntan {ticket._foto}
    if foto.is_file():
        caso["ticket"] = {**caso["ticket"], "_foto": str(foto.resolve())}
    with tempfile.TemporaryDirectory() as tmp:
        # emitir=False: el motor se detiene antes del bloque emitir. Si hay código de seguridad, lo escribe el dueño.
        res = motor.facturar(receta, caso["ticket"], caso["perfil"], emitir=False, salida=Path(tmp),
                             variables=caso.get("variables") or {}, permitir_borrador=True,
                             pedir_captcha=puente_captcha.pedir if puente_captcha.disponible() else None)
    print(json.dumps({"estado": res.estado, "mensaje": res.mensaje, "ultimo_paso": res.datos.get("ultimo_paso"),
                      "bitacora": res.bitacora[-30:], "url_final": res.datos.get("url_final")},
                     ensure_ascii=False, indent=1, default=str))
    print("\n--- texto de la página donde terminó ---\n" + (res.datos.get("texto_pagina") or "(simulado: llegó hasta antes de emitir)"))


if __name__ == "__main__":
    main()
