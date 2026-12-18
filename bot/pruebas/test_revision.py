import io

from PIL import Image

from backend.revision import reducir


def test_reduce_foto_grande():
    im = Image.new("RGB", (4000, 3000), "white")
    b = io.BytesIO(); im.save(b, "JPEG")
    out, tipo = reducir(b.getvalue())
    assert tipo == "image/jpeg" and max(Image.open(io.BytesIO(out)).size) == 1800


def test_pdf_pasa_igual():
    out, tipo = reducir(b"%PDF-1.4 algo")
    assert tipo == "application/pdf" and out == b"%PDF-1.4 algo"
