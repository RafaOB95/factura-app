import lector


def test_id_venta_con_punto_espurio():
    t = "Fol_Uta:1411228 fotal:$ 117.50\nID=10MEX50.JCT1 TUAINCLUIDO:$O.00"
    assert lector.campos_oxxo(t, {})["id_venta"] == "10MEX50JCT1"


def test_id_venta_normal_no_cambia():
    assert lector.campos_oxxo("ID=10MEX50DZD3 IVA", {})["id_venta"] == "10MEX50DZD3"
