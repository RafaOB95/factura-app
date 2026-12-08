"""Muestra el texto del PDF de una factura guardada (diagnóstico). Uso: python servidor/ver_pdf.py <uuid>"""
import re, sys, tempfile
from pathlib import Path
import psycopg, os
from backend.almacen import desde_entorno
from backend.worker import texto_pdf
uuid = sys.argv[1]
with psycopg.connect(os.environ["DATABASE_URL"]) as c:
    ruta = c.execute("select pdf_path from facturas where uuid_sat = %s", (uuid,)).fetchone()[0]
with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
    f.write(desde_entorno().bajar(ruta)); f.flush()
    t = texto_pdf(Path(f.name))
for linea in t.splitlines():
    if re.search(r"total|importe|\d+[.,]\d{2}", linea, re.I):
        print(linea[:90])
