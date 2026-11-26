"""Saneado de textos."""
from __future__ import annotations

import json
import unittest
from datetime import timedelta

import apoyo as A
import saneo


class TestLimpiar(unittest.TestCase):
    def test_no_texto(self):
        for v in (None, 5, 3.2, b"bytes", ["a"], {"a": 1}):
            self.assertEqual(saneo.limpiar(v), "")

    def test_control_invisibles_y_direccion(self):
        s = "a\u0000b\u0007c​d‮e⁦f﻿g­h\U000e0041i\x85j k"
        self.assertEqual(saneo.limpiar(s), "abcdefgh i j k".replace("h i", "hi"))

    def test_espacios_colapsados(self):
        self.assertEqual(saneo.limpiar("  hola\t\n\r  mundo 　 "), "hola mundo")

    def test_nfc(self):
        self.assertEqual(saneo.limpiar("Auténomo"), "Auténomo")
        self.assertEqual(len(saneo.limpiar("é")), 1)

    def test_surrogates_sueltos(self):
        r = saneo.limpiar("ok𐏿bien")
        self.assertEqual(r, "okbien")
        r.encode("utf-8")  # no debe fallar

    def test_recorte(self):
        r = saneo.limpiar("x" * 500, 60)
        self.assertEqual(len(r), 60)
        self.assertTrue(r.endswith("…"))
        self.assertEqual(saneo.limpiar("y" * 60, 60), "y" * 60)
        self.assertLessEqual(len(saneo.limpiar("z" * 10_000_000, 80)), 80)

    def test_html_se_conserva_como_texto(self):
        # limpiar no escapa (el JSON sale con < y el frontend pinta texto); solo no rompe nada.
        self.assertEqual(saneo.limpiar("<b>x</b>"), "<b>x</b>")


class TestDetalles(unittest.TestCase):
    def test_tipos(self):
        d = saneo.detalles({"PID": 12, "carga": 1.23456, "nan": float("nan"), "inf": float("inf"), "sí": True,
                            "no": False, "nada": None, "vacío": "   ", "texto": "a‮b" + "c" * 100,
                            "clave muy muy muy larga de verdad": 1, "": 3, 5: "no clave"})
        self.assertEqual(d["PID"], 12)
        self.assertEqual(d["carga"], 1.23)
        self.assertNotIn("nan", d)
        self.assertNotIn("inf", d)
        self.assertEqual((d["sí"], d["no"]), ("sí", "no"))
        self.assertNotIn("nada", d)
        self.assertNotIn("vacío", d)
        self.assertLessEqual(len(d["texto"]), saneo.MAX_VALOR_DETALLE)
        self.assertNotIn("‮", d["texto"])
        self.assertTrue(all(len(k) <= saneo.MAX_CLAVE_DETALLE for k in d))
        self.assertNotIn("", d)
        json.dumps(d)

    def test_maximo_de_claves(self):
        self.assertEqual(len(saneo.detalles({f"k{i}": i for i in range(50)})), 12)


class TestFechas(unittest.TestCase):
    def test_fecha_corta_y_duracion(self):
        ahora = A.hora(23, 0)
        self.assertEqual(saneo.fecha_corta(A.hora(23, 30), ahora), "hoy 23:30")
        self.assertEqual(saneo.fecha_corta(ahora + timedelta(hours=15, minutes=30), ahora), "mañana 14:30")
        self.assertEqual(saneo.fecha_corta(ahora + timedelta(days=3), ahora), "03/10 23:00")
        self.assertEqual(saneo.fecha_corta(None, ahora), "sin fecha")
        self.assertEqual(saneo.duracion(45), "45 s")
        self.assertEqual(saneo.duracion(185), "3 min")
        self.assertEqual(saneo.duracion(3600 * 9 + 17 * 60), "9 h 17 min")
        self.assertEqual(saneo.duracion(-5), "0 s")
        self.assertEqual(saneo.duracion(None), "?")

    def test_ident(self):
        import re
        rx = re.compile(r"[a-z]{1,5}")
        self.assertEqual(saneo.ident("abc", rx), "abc")
        self.assertIsNone(saneo.ident("abc\n", rx))
        self.assertIsNone(saneo.ident("ABC", rx))
        self.assertIsNone(saneo.ident(5, rx))
        self.assertIsNone(saneo.ident("a" * 100, rx, 10))


if __name__ == "__main__":
    unittest.main()
