from facturador import vivo


class Raton:
    def __init__(self, log): self.log = log
    def click(self, x, y): self.log.append(("clic", x, y))
    def move(self, x, y): self.log.append(("mover", round(x), round(y)))
    def down(self): self.log.append(("abajo",))
    def up(self): self.log.append(("arriba",))
    def wheel(self, dx, dy): self.log.append(("rueda", dy))


class Teclado:
    def __init__(self, log): self.log = log
    def type(self, t, delay=0): self.log.append(("escribe", t))
    def press(self, k): self.log.append(("tecla", k))


class Pagina:
    def __init__(self): self.log = []; self.mouse = Raton(self.log); self.keyboard = Teclado(self.log); self.frames = []


def test_aplica_eventos_de_la_persona():
    p = Pagina()
    vivo.aplicar(p, {"tipo": "clic", "x": 10, "y": 20})
    vivo.aplicar(p, {"tipo": "texto", "texto": "AB12"})
    vivo.aplicar(p, {"tipo": "tecla", "tecla": "Enter"})
    vivo.aplicar(p, {"tipo": "tecla", "tecla": "Meta"})          # tecla no permitida: se ignora
    vivo.aplicar(p, {"tipo": "desplazar", "dy": 99999})          # se limita
    assert p.log[:3] == [("clic", 10.0, 20.0), ("escribe", "AB12"), ("tecla", "Enter")]
    assert p.log[3] == ("rueda", 1500)
    assert vivo.aplicar(p, {"tipo": "no_se_puede"}) == "no_se_puede"


def test_texto_de_verificacion():
    assert vivo.TEXTO.search("Verifying that you are not a robot...")
    assert vivo.MARCOS.search("https://newassets.hcaptcha.com/captcha/v1/abc")
    assert not vivo.MARCOS.search("https://www.chedraui.com.mx/facturacion")
