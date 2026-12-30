"""
Lector de tickets propio: foto -> datos para facturar. Sin APIs externas.

OCR: RapidOCR (modelos abiertos de PaddleOCR sobre ONNX, corre en CPU).
Reglas: catálogo de comercios conocidos (RFC y alias) + expresiones por portal.

Uso:
    python lector.py ticket.jpg [más.jpg ...]
"""
import json
import re
import sys
import unicodedata
from datetime import date, timedelta
from functools import lru_cache

from PIL import Image, ImageOps

# ------------------------------------------------------------------ catálogo
# RFC confirmados en tickets reales y palabras que identifican al comercio.
CATALOGO = {
    "alsea":           {"rfcs": ["OPP010927SA5", "CSI020226MV4"], "alias": ["DOMINO", "STARBUCKS", "BURGER KING", "VIPS", "CHILI", "ALSEA", "ITALIANNI", "P.F. CHANG"]},
    "centro_santa_fe": {"rfcs": ["ACC920109K98"], "alias": ["CENTRO SANTA FE", "CENTRO COMERCIAL SANTA FE"]},
    "chedraui":        {"rfcs": ["TCH850701RM1"], "alias": ["CHEDRAUI"]},
    "cinemex":         {"rfcs": ["OCI970818KX9"], "alias": ["CINEMEX"]},
    "expo_santa_fe":   {"rfcs": ["EME951016TT4"], "alias": ["EXPO SANTA FE"]},
    "g500":            {"rfcs": [], "alias": ["G500"]},
    "palacio_de_hierro": {"rfcs": ["PHI830429MG6"], "alias": ["PALACIO DE HIERRO", "SOYTOTALMENTEPALACIO", "ELPALACIODEHIERRO"]},
    "oxxo":            {"rfcs": ["CCO8605231N4"], "alias": ["OXXO", "CADENA COMERCIAL OXXO"]},
    "powersphere":     {"rfcs": ["PPR110328A32"], "alias": ["POWER SPHERE", "POWERSPHERE"]},
    "rincon_angeles":  {"rfcs": ["PINO860822U29"], "alias": ["RINCON DE LOS ANGELES", "RINCONDELOSANGELES"]},
    "san_pablo":       {"rfcs": ["PPL961114GZ1"], "alias": ["SAN PABLO", "FARMACIA SAN PABLO", "FARMACIASANPABLO"]},
    "sanborns":        {"rfcs": ["SHE190630V37"], "alias": ["SANBORNS"]},
    "deprisa":         {"rfcs": ["DEP9310017T6"], "alias": ["DEPRISA"]},
    "tendam":          {"rfcs": ["MME13060519A"], "alias": ["WOMEN'SECRET", "WOMENSECRET", "SPRINGFIELD", "TENDAM", "CORTEFIEL"]},
    "toks":            {"rfcs": ["RTO840921RE4"], "alias": ["TOKS"]},
    "walmart":         {"rfcs": ["NWM9709244W4"], "alias": ["WALMART", "BODEGA AURRERA", "AURRERA", "SAM'S CLUB", "SAMS CLUB", "SAM S CLUB", "SAMSCLUB"]},
}

MESES = {"ENE": 1, "JAN": 1, "FEB": 2, "MAR": 3, "ABR": 4, "APR": 4, "MAY": 5, "JUN": 6, "JUL": 7,
         "AGO": 8, "AUG": 8, "SEP": 9, "SET": 9, "OCT": 10, "NOV": 11, "DIC": 12, "DEC": 12}

RFC_RE = re.compile(r"[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}")
MONTO_RE = re.compile(r"[$S]?\s*(\d{1,3}(?:[.,]?\d{3})*[.,]\s?\d{2})(?!\d)")


# ------------------------------------------------------------------ OCR
@lru_cache(maxsize=1)
def _motor():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


def ocr(ruta: str) -> list[str]:
    """Devuelve el texto del ticket como renglones, de arriba a abajo."""
    im = ImageOps.exif_transpose(Image.open(ruta)).convert("RGB")
    im.thumbnail((1600, 1600))
    tmp = "/tmp/_lector.jpg"
    im.save(tmp, quality=92)
    cajas, _ = _motor()(tmp)
    cajas = cajas or []
    # Agrupar cajas en renglones por su altura en la imagen
    cajas.sort(key=lambda c: (c[0][0][1] + c[0][2][1]) / 2)
    renglones, actual, y_act = [], [], None
    for c in cajas:
        y = (c[0][0][1] + c[0][2][1]) / 2
        alto = abs(c[0][2][1] - c[0][0][1]) or 10
        if y_act is not None and abs(y - y_act) > alto * 0.6:
            renglones.append(actual)
            actual = []
        actual.append(c)
        y_act = y if y_act is None or not actual[:-1] else (y_act + y) / 2
    if actual:
        renglones.append(actual)
    return [" ".join(c[1] for c in sorted(r, key=lambda c: c[0][0][0])) for r in renglones]


# ------------------------------------------------------------------ utilidades
def normal(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return s.upper().replace("：", ":").replace("（", "(").replace("）", ")")


def distancia(a: str, b: str) -> int:
    if len(a) != len(b):
        return 99
    return sum(x != y for x, y in zip(a, b))


def a_monto(s: str) -> float | None:
    s = s.replace(" ", "")
    if re.search(r"[.,]\d{2}$", s):
        entero, dec = s[:-3], s[-2:]
        entero = re.sub(r"[.,]", "", entero)
        try:
            return float(f"{entero}.{dec}")
        except ValueError:
            return None
    return None


# ------------------------------------------------------------------ campos generales
def buscar_rfcs(texto: str) -> list[str]:
    # La etiqueta "RFC"/"R.F.C." se vuelve separador para que no se pegue al RFC al quitar espacios
    limpio = re.sub(r"R\.?\s*F\.?\s*C\.?\s*:?", "|", texto.upper())
    limpio = re.sub(r"[\s\-\.]", "", limpio)
    # Confusiones típicas del OCR en la parte numérica
    vistos = []
    # Sin letra justo antes: "#orden 111226-P-0004" no es el RFC "RDEN111226P00"
    for m in re.finditer(r"(?<![A-Z&Ñ])[A-Z&Ñ]{3,4}[0-9OIL]{6}[A-Z0-9]{3}", limpio):
        r = m.group()
        letras = 4 if r[3].isalpha() and len(r) >= 13 else 3
        r = r[:letras] + r[letras:letras + 6].replace("O", "0").replace("I", "1").replace("L", "1") + r[letras + 6:]
        r = r[:13] if letras == 4 else r[:12]
        # La parte numérica es una fecha AAMMDD: "SUC.1000077CC" (sucursal) da mes 00 y no es RFC
        mes, dia = int(r[letras + 2:letras + 4]), int(r[letras + 4:letras + 6])
        if not (1 <= mes <= 12 and 1 <= dia <= 31):
            continue
        if RFC_RE.fullmatch(r) and r not in vistos:
            vistos.append(r)
    return vistos


def identificar_comercio(texto: str, rfcs: list[str]) -> tuple[str | None, str | None]:
    """(clave, rfc_corregido). Primero por RFC (tolera 2 caracteres mal leídos), luego por alias."""
    for r in rfcs:
        for clave, c in CATALOGO.items():
            for conocido in c["rfcs"]:
                if distancia(r, conocido) <= 2:
                    return clave, conocido
    compacto = texto.replace(" ", "")
    for clave, c in CATALOGO.items():
        # Si el ticket trae un RFC legible que no se parece a ninguno del comercio, el alias es solo una mención
        # (Calzedonia en «Centro Santa Fe», dirección de la tienda, 23/dic/2026): no se le asigna ese comercio.
        if rfcs and c["rfcs"] and not any(distancia(r, k) <= 2 for r in rfcs for k in c["rfcs"]):
            continue
        for a in c["alias"]:
            if a in texto or a.replace(" ", "") in compacto:
                return clave, (c["rfcs"][0] if c["rfcs"] else None)
    return None, (rfcs[0] if rfcs else None)


def buscar_fecha(texto: str, hoy: date) -> str | None:
    cands = []
    for d, m, a in re.findall(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](20\d{2})", texto):
        cands.append((int(a), int(m), int(d)))
    for a, m, d in re.findall(r"\b(20\d{2})[/\-.](\d{1,2})[/\-.](\d{1,2})", texto):
        cands.append((int(a), int(m), int(d)))
    for d, mes, a in re.findall(r"\b(\d{1,2})\s*[/\-.]?\s*([A-Z]{3})[A-Z]*\s*[/\-.]?\s*(20\d{2})", texto):
        if mes in MESES:
            cands.append((int(a), MESES[mes], int(d)))
    for d, m, a in re.findall(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2})\b", texto):
        cands.append((2000 + int(a), int(m), int(d)))
    for a, m, d in cands:
        try:
            f = date(a, m, d)
        except ValueError:
            continue
        if hoy - timedelta(days=120) <= f <= hoy:
            return f.isoformat()
    return None


def buscar_total(renglones: list[str]) -> float | None:
    """El monto junto a la palabra TOTAL (no subtotal, ni total de artículos/cajas)."""
    malos = ("SUBTOTAL", "CAJAS", "ARTICULOS", "PIEZAS", "IVA", "I.V.A", "VAL.")
    for i, r in enumerate(renglones):
        if not re.search(r"\bTOTAL\b|TOTAL:|TOTAL\s*\$|TOTAL\s*M\.?N", r) or any(x in r for x in malos):
            continue
        for cand in [r] + renglones[i + 1:i + 3] + renglones[max(0, i - 1):i]:
            ms = [a_monto(m) for m in MONTO_RE.findall(cand.split("TOTAL", 1)[-1] if cand is r else cand)]
            ms = [m for m in ms if m]
            if ms:
                return ms[0]
            if cand is r:  # total sin centavos: "TOTAL 75"
                m = re.search(r"TOTAL\W*\$?\s*(\d{1,6})\b(?![.,]\d)", r)
                if m:
                    return float(m.group(1))
    # Respaldo: el monto pagado más repetido
    todos = [a_monto(m) for r in renglones for m in MONTO_RE.findall(r)]
    todos = [m for m in todos if m]
    if not todos:
        return None
    return max(set(todos), key=lambda m: (todos.count(m), m))


def buscar_forma_pago(texto: str) -> str | None:
    if re.search(r"DE[BD][I1L]T|DEBIT", texto):
        return "28"
    if re.search(r"CRED[I1L]T", texto):
        return "04"
    if "EFECTIVO" in texto and "TARJETA" not in texto:
        return "01"
    if "TRANSFERENCIA" in texto or "SPEI" in texto:
        return "03"
    return None


def buscar_portal(texto: str) -> str | None:
    m = re.search(r"((?:HTTPS?:/+)?(?:WWW\.|W+\.)?[A-Z0-9\-]+(?:\.[A-Z0-9\-]+)+\.(?:COM|MX|NET|ES)(?:\.MX)?(?:/[A-Z0-9_\-/]*)?)", texto)
    return m.group(1).lower() if m else None


# ------------------------------------------------------------------ campos por comercio
def _primero(patrones, texto, grupo=1):
    for p in patrones:
        m = re.search(p, texto)
        if m:
            return m.group(grupo)
    return None


def campos_oxxo(t, r):
    return {
        "folio": _primero([r"F[O0][L1I]\W{0,2}[VU][T7I][A4E]\W{0,3}(\d{5,})", r"F[O0][L1I]\w{0,5}\W{0,3}(\d{6,})"], t),
        "id_venta": _primero([r"(?:ID|1D|10|I0)\s*[=:]\s*([0-9]{2}[A-Z0-9]{6,12})"], t) or _id_venta_con_ruido(t),
    }


def _id_venta_con_ruido(t):
    # 30/dic: el OCR leyó «ID=10MEX50.JCT1» (punto espurio dentro del ID) y no salía id_venta.
    # Se quitan signos sueltos dentro del ID y se exige la forma real: 2 dígitos, 3 letras, 2 dígitos, 3 letras, 1 dígito.
    m = re.search(r"(?:ID|1D|I0)\s*[=:]\s*([0-9A-Z][0-9A-Z .,'`-]{8,16})", t)
    if not m:
        return None
    limpio = re.sub(r"[^0-9A-Z]", "", m.group(1))[:11]
    return limpio if re.fullmatch(r"\d{2}[A-Z]{3}\d{2}[A-Z]{3}\d", limpio) else None


def campos_alsea(t, r):
    return {
        "folio": _primero([r"N[O0]\.?\s*DE\s*TI\w*\s*:?\s*(\d{9})", r"TICKET\s*:?\s*(\d{9})"], t),
        "sucursal_codigo": _primero([r"T\w?ENDA\s*:?\s*(\d{5})"], t),
    }


def campos_walmart(t, r):
    return {
        "tc": _primero([r"TC\s*#?\s*:?\s*(\d[\d ]{19,26}\d)"], t),
        "tr": _primero([r"TR\s*#?\s*:?\s*(\d{5})"], t),
    }


def campos_tendam(t, r, fecha=None):
    # El número de factura simplificada empieza con la fecha AAMMDD; si el OCR leyó
    # varias versiones, gana la que coincide con la fecha y luego la más repetida.
    cands = re.findall(r"\b(\d{18})\b", t)
    if not cands:
        return {}
    pref = fecha[2:4] + fecha[5:7] + fecha[8:10] if fecha else None
    cands.sort(key=lambda c: (not (pref and c.startswith(pref)), -cands.count(c)))
    return {"folio": cands[0]}


def campos_sanborns(t, r):
    # Tiendas: número de ticket de 18 dígitos. Restaurante/Café (14/dic): viene impreso con 20 dígitos
    # (p. ej. 0028…); antes se caía al folio corto de 6 dígitos, que el portal no reconoce.
    return {"folio": _primero([r"\b(\d{18})\b", r"\b(\d{20})\b"], t)}


def campos_san_pablo(t, r):
    # El portal (Pegaso) acepta el "No. de Entrega" de 10 dígitos, que es el mismo "Folio para facturación"
    # (verificado 10/dic). El "No. de Orden" de 25 dígitos NO funciona.
    return {"folio": _primero([r"N[O0]\.?\s*DE\s*ENTREGA\s*:?\s*(\d{8,12})",
                               r"F[O0][L1I][I1]?[O0]\s*PARA\s*FACTURACI\w*\s*:?\s*(\d{8,12})"], t)}


def campos_chedraui(t, r):
    return {"folio_largo": _primero([r"\b(\d{20})\b"], t)}


def campos_recibo(t, r):
    return {"folio": _primero([r"(\d{11,13}\s*/\s*\d{6,8})"], t)}


def campos_expo(t, r):
    return {"folio": _primero([r"(\d{2}EXP[A-Z0-9]{10,})"], t.replace(" ", ""))}


def campos_toks(t, r):
    return {"codigo_facturacion": _primero([r"DATOS\s*PARA\s*FACTURA\W*(?:TICKET\W*)?([A-Z0-9\-]{6,})", r"TICKET\s*:?\s*([0-9]{6,})"], t)}


def campos_palacio(t, r):
    # El "Código de Ticket" del portal es el número de 18 dígitos del pie (bajo los datos de la tarjeta).
    # Si el OCR pierde un dígito no se adivina: queda vacío y la app se lo pide al usuario.
    return {"codigo_facturacion": _primero([r"(?<!\d)(\d{18})(?!\d)"], t)}


def campos_rincon(t, r):
    return {"folio": _primero([r"CUENTA\s*:?\s*([A-Z0-9]{8,12})", r"F\w?L\w?O\s*:?\s*(\d{5,})"], t)}


def campos_cinemex(t, r):
    # "Ticket:1281666 12/12/2026" y "Complejo: SFE" (el OCR a veces lee Couplejo / Conplejo)
    return {"folio": _primero([r"TICKET\s*:?\s*#?\s*(\d{5,})", r"F[O0][L1I]IO\s*:?\s*#?\s*(\d{5,})"], t),
            "sucursal_codigo": _primero([r"C[O0]\w{0,2}PLEJ[O0]\s*:?\s*([A-Z]{2,5})\b"], t)}


def campos_deprisa(t, r):
    # Estacionamiento (14/dic): el portal pide el boleto ("Ticket Aparc.Limitado / PJuar No.025035") y el recibo
    # ("Recibo 52237"). El folio es el boleto; antes el lector genérico tomaba «APARC».
    return {"folio": _primero([r"\bN[O0]\.?\s*:?\s*(\d{5,})"], t),
            "recibo": _primero([r"RECIBO\s*[:#]?\s*(\d{3,})"], t)}


def campos_genericos(t, r):
    # Al menos un dígito: «Ticket Aparc.Limitado» (Deprisa 14/dic) daba el folio «APARC».
    return {"folio": _primero([r"F[O0][L1I]IO\s*:?\s*#?\s*((?=[A-Z\-]*\d)[A-Z0-9\-]{4,})",
                               r"TICKET\s*:?\s*#?\s*((?=[A-Z\-]*\d)[A-Z0-9\-]{5,})"], t)}


POR_COMERCIO = {
    "oxxo": campos_oxxo, "alsea": campos_alsea, "walmart": campos_walmart, "tendam": campos_tendam,
    "sanborns": campos_sanborns, "chedraui": campos_chedraui, "centro_santa_fe": campos_recibo,
    "powersphere": campos_recibo, "expo_santa_fe": campos_expo, "toks": campos_toks,
    "rincon_angeles": campos_rincon, "san_pablo": campos_san_pablo, "cinemex": campos_cinemex, "g500": campos_genericos,
    "palacio_de_hierro": campos_palacio, "deprisa": campos_deprisa,
}

# Campos que vienen en el código de barras del ticket (con su número de dígitos)
BARRAS_POR_COMERCIO = {"palacio_de_hierro": {"codigo_facturacion": 18},
                       "chedraui": {"folio_largo": 20}}   # el OCR perdió un 0 del número de 20 dígitos (12/dic)

# Qué campos necesita cada portal para facturar (si falta alguno, se pide al usuario)
REQUERIDOS = {
    "oxxo": ["folio", "id_venta"], "alsea": ["folio", "sucursal_codigo"], "walmart": ["tc", "tr"],
    "tendam": ["folio"], "sanborns": ["folio"], "deprisa": ["folio"], "chedraui": ["folio_largo"], "centro_santa_fe": ["folio"],
    "powersphere": ["folio"], "expo_santa_fe": ["folio"], "toks": ["codigo_facturacion"],
    "san_pablo": ["folio"], "palacio_de_hierro": ["codigo_facturacion"], "cinemex": ["folio", "sucursal_codigo"],
}


# ------------------------------------------------------------------ principal
def leer_texto(renglones: list[str], hoy: date | None = None) -> dict:
    hoy = hoy or date.today()
    renglones = [normal(r) for r in renglones]
    texto = "\n".join(renglones)
    rfcs = buscar_rfcs(texto)
    clave, rfc = identificar_comercio(texto, rfcs)
    datos = {
        "comercio_clave": clave,
        "rfc_emisor": rfc,
        "fecha": buscar_fecha(texto, hoy),
        "total": buscar_total(renglones),
        "forma_pago_sat": buscar_forma_pago(texto),
        "portal": buscar_portal(texto),
    }
    fn = POR_COMERCIO.get(clave, campos_genericos)
    extra = fn(texto, renglones, datos["fecha"]) if fn is campos_tendam else fn(texto, renglones)
    datos.update({k: v for k, v in extra.items() if v})
    if datos.get("tc"):
        datos["tc"] = datos["tc"].replace(" ", "")
    faltan = [k for k in ["comercio_clave", "fecha", "total"] + REQUERIDOS.get(clave, []) if not datos.get(k)]
    datos["faltan"] = faltan
    datos["lector"] = "ocr-v1"
    return {k: v for k, v in datos.items() if v not in (None, "")} | {"faltan": faltan}


def es_pdf(datos: bytes) -> bool:
    return datos[:5] == b"%PDF-"


def apilar(fotos: list[bytes]) -> bytes:
    """Partes de un ticket largo (de arriba a abajo) en una sola imagen para el OCR. No se alinean: los renglones
    repetidos entre partes no estorban al lector."""
    import io
    if len(fotos) == 1:
        return fotos[0]
    imgs = [ImageOps.exif_transpose(Image.open(io.BytesIO(f))).convert("RGB") for f in fotos]
    ancho = max(i.width for i in imgs)
    imgs = [i if i.width == ancho else i.resize((ancho, round(i.height * ancho / i.width))) for i in imgs]
    junta = Image.new("RGB", (ancho, sum(i.height for i in imgs) + 20 * (len(imgs) - 1)), "white")
    y = 0
    for i in imgs:
        junta.paste(i, (0, y))
        y += i.height + 20
    salida = io.BytesIO()
    junta.save(salida, "JPEG", quality=90)
    return salida.getvalue()


def pdf_a_imagen(datos: bytes, escala: float = 2.5) -> bytes:
    """Primera página de un PDF como JPEG (para tickets escaneados o el lector de respaldo)."""
    import io
    import pypdfium2 as pdfium
    pagina = pdfium.PdfDocument(datos)[0]
    img = pagina.render(scale=escala).to_pil().convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def texto_de_pdf(datos: bytes) -> list[str]:
    import io
    from pypdf import PdfReader
    t = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(datos)).pages[:3])
    return [l for l in t.splitlines() if l.strip()]


def leer_bytes(datos: bytes, hoy: date | None = None) -> dict:
    """Foto (JPEG/PNG) o PDF del ticket. Un PDF digital se lee directo; uno escaneado, como imagen."""
    import tempfile
    if es_pdf(datos):
        renglones = texto_de_pdf(datos)
        if sum(len(r) for r in renglones) > 40:
            d = leer_texto(renglones, hoy)
            d["_texto"] = renglones
            return d
        datos = pdf_a_imagen(datos)
    with tempfile.NamedTemporaryFile(suffix=".jpg") as f:
        f.write(datos)
        f.flush()
        return leer(f.name, hoy)


# ------------------------------------------------------------------ códigos de barras
def codigos_de_barras(ruta: str) -> list[str]:
    """Lo que dicen los códigos de barras del ticket. Es exacto, a diferencia del número impreso abajo (letra
    diminuta que el OCR lee mal: en Palacio de Hierro perdía un dígito). Si zxing-cpp no está, no hay códigos."""
    try:
        import zxingcpp
    except ImportError:
        return []
    img = ImageOps.exif_transpose(Image.open(ruta)).convert("L")
    vistos: list[str] = []
    # Tal cual, y ampliada si es chica (las barras finas se pierden al reducir la foto)
    intentos = [img] + ([img.resize((img.width * 2, img.height * 2))] if max(img.size) < 2500 else [])
    for im in intentos:
        for b in zxingcpp.read_barcodes(im):
            t = (b.text or "").strip()
            if t and t not in vistos:
                vistos.append(t)
        if vistos:
            break
    return vistos


def _edicion(a: str, b: str) -> int:
    """Cambios de un carácter (cambiar, quitar o poner) para pasar de a a b: un dígito perdido cuenta 1."""
    previa = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        actual = [i]
        for j, y in enumerate(b, 1):
            actual.append(min(previa[j] + 1, actual[j - 1] + 1, previa[j - 1] + (x != y)))
        previa = actual
    return previa[-1]


def corregir_con_barras(datos: dict, barras: list[str]) -> dict:
    """Si un número leído por OCR es casi igual a un código de barras (1-2 dígitos mal o de menos), manda el código."""
    numeros = [b for b in barras if b.isdigit() and len(b) >= 6]
    if not numeros:
        return datos
    for campo in ("folio", "folio_largo", "codigo_facturacion", "id_venta", "tc", "tr"):
        v = re.sub(r"\s", "", str(datos.get(campo) or ""))
        if not v:
            continue
        for b in numeros:
            if b != v and abs(len(b) - len(v)) <= 2 and _edicion(b, v) <= 2:
                datos.setdefault("corregido_por_barras", {})[campo] = v
                datos[campo] = b
                break
    return datos


def leer(ruta: str, hoy: date | None = None) -> dict:
    renglones = ocr(ruta)
    datos = leer_texto(renglones, hoy)
    datos["_texto"] = renglones
    barras = codigos_de_barras(ruta)
    if barras:
        datos["codigos_barras"] = barras
        # Campos que el comercio toma del código de barras y que el OCR no sacó (p. ej. Palacio: 18 dígitos)
        for campo, largo in BARRAS_POR_COMERCIO.get(datos.get("comercio_clave"), {}).items():
            exacto = next((b for b in barras if b.isdigit() and len(b) == largo), None)
            if exacto:
                datos[campo] = exacto
                if campo in datos.get("faltan", []):
                    datos["faltan"].remove(campo)
        corregir_con_barras(datos, barras)
    return datos


if __name__ == "__main__":
    for f in sys.argv[1:]:
        d = leer(f)
        d.pop("_texto")
        print(f.split("/")[-1], json.dumps(d, ensure_ascii=False))
