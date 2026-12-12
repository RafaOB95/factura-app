"""
Escáner de la app (escaner.js) con una cámara simulada: Chromium usa un video como si fuera la cámara.

El video se arma aquí: un ticket sintético sobre una mesa oscura, primero cortado (muy cerca), luego temblando y
al final quieto. Se espera que el escáner dispare solo, que recorte el ticket y que el resultado se pueda leer.
Con ESCANER_VIDEO=<archivo.y4m|mp4> se prueba con un video real (p. ej. grabado con el iPhone).
"""
from __future__ import annotations

import functools
import http.server
import json
import math
import os
import random
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from PIL import Image, ImageDraw, ImageFilter, ImageFont  # noqa: E402

RAIZ = Path(__file__).resolve().parents[2]          # raíz del repo (donde están index.html y escaner.js)
ANCHO, ALTO, FPS = 720, 1280, 15


def ticket_sintetico() -> Image.Image:
    try:
        f = ImageFont.truetype("DejaVuSansMono.ttf", 22)
    except OSError:
        f = ImageFont.load_default()
    t = Image.new("RGB", (420, 1000), (244, 244, 240))
    d = ImageDraw.Draw(t)
    lineas = ["TIENDA DE PRUEBA SA DE CV", "RFC TPR010101AB1", "AV SIEMPRE VIVA 123", "", "TICKET 0012345678",
              "FECHA 12/12/2026 13:05", ""] + [f"ARTICULO {i:02d}      ${i * 7}.50" for i in range(1, 16)] + \
             ["", "SUBTOTAL        $812.40", "IVA             $129.98", "TOTAL           $942.38", "",
              "FOLIO FACTURA 100847503431112262", "GRACIAS POR SU COMPRA"]
    for i, l in enumerate(lineas):
        d.text((18, 16 + i * 30), l, fill=(25, 25, 25), font=f)
    return t


def mesa(rnd: random.Random) -> Image.Image:
    m = Image.effect_noise((ANCHO, ALTO), 40).convert("RGB")
    return Image.blend(m, Image.new("RGB", (ANCHO, ALTO), (35, 35, 38)), 0.7)


def cuadro(fondo, tk, escala, cx, cy, ang, desenfoque=0.0) -> Image.Image:
    t = tk.resize((int(tk.width * escala), int(tk.height * escala)), Image.LANCZOS).convert("RGBA")
    t = t.rotate(ang, expand=True, resample=Image.BICUBIC)
    f = fondo.copy()
    f.paste(t, (int(cx - t.width / 2), int(cy - t.height / 2)), t)
    return f.filter(ImageFilter.GaussianBlur(desenfoque)) if desenfoque else f


def armar_video(destino: Path) -> None:
    rnd = random.Random(7)
    tk, fondo = ticket_sintetico(), mesa(rnd)
    frames = []
    for i in range(20):    # demasiado cerca: el ticket no cabe
        frames.append(cuadro(fondo, tk, 2.0, ANCHO / 2, ALTO / 2, 2))
    for i in range(30):    # se aleja temblando y desenfocado
        k = 1.6 - i * 0.02
        frames.append(cuadro(fondo, tk, k, ANCHO / 2 + rnd.uniform(-25, 25), ALTO / 2 + rnd.uniform(-25, 25),
                             3 + rnd.uniform(-2, 2), desenfoque=2.5 if i < 20 else 1.0))
    for i in range(60):    # quieto, enfocado, un poco chueco
        frames.append(cuadro(fondo, tk, 1.0, ANCHO / 2 + 0.6 * math.sin(i), ALTO / 2, 3))
    tmp = destino.parent / "cuadros"
    tmp.mkdir(exist_ok=True)
    for i, f in enumerate(frames):
        f.save(tmp / f"{i:04d}.png")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", str(FPS), "-i", str(tmp / "%04d.png"),
                    "-pix_fmt", "yuv420p", str(destino)], check=True)


def a_y4m(origen: Path, destino: Path) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(origen), "-vf",
                    f"scale={ANCHO}:{ALTO}:force_original_aspect_ratio=decrease,pad={ANCHO}:{ALTO}:(ow-iw)/2:(oh-ih)/2,fps={FPS}",
                    "-pix_fmt", "yuv420p", str(destino)], check=True)


def servir(raiz: Path) -> str:
    class Callado(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Callado, directory=str(raiz)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


def correr_escaner(tmp_path: Path, video: Path, espera_ms: int = 25000) -> dict:
    from playwright.sync_api import sync_playwright
    web = tmp_path / "web"
    web.mkdir()
    shutil.copy(RAIZ / "escaner.js", web / "escaner.js")
    (web / "prueba.html").write_text("""<!doctype html><meta charset="utf-8"><body><input id="inFoto" type="file" hidden>
<script src="escaner.js"></script><script>
window.mensajes = [];
new MutationObserver(() => { const m = document.querySelector('.esc-msg'); if (m && window.mensajes.at(-1) !== m.textContent) window.mensajes.push(m.textContent); })
  .observe(document.body, { subtree: true, childList: true, characterData: true });
window.resultado = Escaner.abrir().then(async r => {
  if (!r || !r.blob) return { r };
  const img = await createImageBitmap(r.blob);
  const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
  c.getContext('2d').drawImage(img, 0, 0);
  return { ancho: img.width, alto: img.height, nitidez: r.nitidez, manual: !!r.manual, png: c.toDataURL('image/png') };
});
</script>""", encoding="utf-8")
    base = servir(web)
    with sync_playwright() as p:
        try:
            nav = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                          f"--use-file-for-fake-video-capture={video}"])
        except Exception as e:
            pytest.skip(f"sin chromium: {e}")
        pg = nav.new_page()
        pg.goto(base + "/prueba.html")
        pg.wait_for_function("window.resultado && (window.listo = window.listo || window.resultado.then(r => window.fin = r)) && window.fin",
                             timeout=espera_ms, polling=200)
        fin = pg.evaluate("window.fin")
        fin["mensajes"] = pg.evaluate("window.mensajes")
        nav.close()
    return fin


@pytest.fixture(scope="module")
def video_sintetico(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("sin ffmpeg")
    d = tmp_path_factory.mktemp("video")
    mp4 = d / "ticket.mp4"
    armar_video(mp4)
    y4m = d / "ticket.y4m"
    a_y4m(mp4, y4m)
    return y4m


def test_escanea_solo_y_recorta(tmp_path, video_sintetico):
    fin = correr_escaner(tmp_path, video_sintetico)
    assert fin.get("png"), fin
    assert not fin["manual"]
    # Guió al usuario antes de disparar
    assert any("completo" in m or "Aléjate" in m for m in fin["mensajes"]), fin["mensajes"]
    # Recortó el ticket (proporción del ticket 420x1000 ≈ 0.42, no la de la pantalla 0.56)
    prop = fin["ancho"] / fin["alto"]
    assert 0.35 < prop < 0.5, (fin["ancho"], fin["alto"])
    assert fin["nitidez"] >= 40
    # Casi todo es papel (no quedó mesa oscura en el recorte)
    import base64
    import io
    img = Image.open(io.BytesIO(base64.b64decode(fin["png"].split(",")[1]))).convert("L")
    chica = img.resize((60, 140))
    valores = list(chica.get_flattened_data() if hasattr(chica, "get_flattened_data") else chica.getdata())
    claros = sum(1 for v in valores if v > 150) / len(valores)
    assert claros > 0.8, claros


@pytest.mark.skipif(not os.environ.get("ESCANER_VIDEO"), reason="sin video real (ESCANER_VIDEO)")
def test_video_real(tmp_path):
    y4m = tmp_path / "real.y4m"
    a_y4m(Path(os.environ["ESCANER_VIDEO"]), y4m)
    fin = correr_escaner(tmp_path, y4m, espera_ms=40000)
    salida = Path(os.environ.get("ESCANER_SALIDA", tmp_path)) / "recorte.png"
    if fin.get("png"):
        import base64
        salida.write_bytes(base64.b64decode(fin["png"].split(",")[1]))
    print(json.dumps({k: v for k, v in fin.items() if k != "png"}, ensure_ascii=False), salida)
    assert fin.get("png"), fin
