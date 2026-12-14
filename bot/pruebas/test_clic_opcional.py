from facturador import motor
from facturador.motor import PWTimeout, Resultado


class _El:
    def __init__(self):
        self.timeouts = []

    def evaluate(self, _):
        return {"tag": "button", "texto": "OK", "activo": True}

    def click(self, timeout=50000):
        self.timeouts.append(timeout)
        raise PWTimeout("Locator.click: Timeout exceeded")


def test_clic_opcional_que_se_agota_se_omite(monkeypatch):
    el = _El()
    monkeypatch.setattr(motor, "localizar", lambda page, sel, timeout=10: el)
    res = Resultado("", "x")
    motor.ejecutar_paso(None, {"clic": "texto=OK", "opcional": True}, {}, res, None)
    assert el.timeouts == [3000]
    assert any("omitido" in b for b in res.bitacora)
