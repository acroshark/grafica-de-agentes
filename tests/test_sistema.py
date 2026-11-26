"""sistema.py (procesos con la API de Windows, sin bibliotecas de terceros) y Fuentes.http (solo GET a
servicios de 127.0.0.1 que estén escuchando)."""
from __future__ import annotations

import os
import unittest
from datetime import date

import apoyo as A  # noqa: F401 - pone la carpeta de la app en sys.path
import colector
import sistema
from test_imagenes import ServidorCrudo


@unittest.skipUnless(sistema.DISPONIBLE, "solo en Windows")
class TestSistema(unittest.TestCase):
    def test_este_proceso_sale_en_la_lista_y_se_lee_su_linea(self):
        procs = {p.pid: p for p in sistema.listar_procesos()}
        yo = procs.get(os.getpid())
        self.assertIsNotNone(yo)
        self.assertTrue(yo.nombre.lower().startswith("python"), yo.nombre)
        self.assertIsNone(yo.linea)  # la instantánea no lee líneas de comandos
        linea = sistema.linea_comandos(os.getpid())
        self.assertIsInstance(linea, str)
        self.assertIn("python", linea.lower())

    def test_pids_que_ni_se_abren(self):
        for pid in (0, 4, -1, 2 ** 40, True, "123", None):
            self.assertIsNone(sistema.linea_comandos(pid), pid)

    def test_entorno_limpio(self):
        env = sistema.env_limpio()
        self.assertEqual(env["PATH"], str(sistema.system32()))
        self.assertLessEqual(set(env), {"PATH", "SystemRoot", "SystemDrive", "windir", "TEMP", "TMP", "ProgramData",
                                        "ProgramFiles"})


@unittest.skipUnless(sistema.DISPONIBLE, "solo en Windows")
class TestFuentesReales(unittest.TestCase):
    def setUp(self):
        self.f = colector.Fuentes()

    def test_solo_urls_de_127_0_0_1_con_puerto(self):
        for url in ("https://127.0.0.1:8080/health", "http://localhost:8080/health", "http://10.0.0.1:8080/x",
                    "http://127.0.0.1/health", "http://127.0.0.1:0/x", "http://127.0.0.1:99999/x",
                    "http://u@127.0.0.1:8080/x", "ftp://127.0.0.1:21/", "http://127.0.0.1:8080/x#y",
                    "http://127.0.0.1:8080/a b", "http://127.0.0.1:8080/é"):
            self.assertEqual(self.f.http(url), (None, b"", "url"), url)

    def test_sin_nadie_escuchando_ni_se_intenta(self):
        self.f.puertos_pid = lambda: {}
        self.assertEqual(self.f.http("http://127.0.0.1:8188/queue"), (None, b"", "rechazada"))

    def test_503_con_cuerpo_json(self):
        cuerpo = b'{"status":"starting"}'
        s = ServidorCrudo(lambda c: c.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json"
                                              b"\r\nContent-Length: " + str(len(cuerpo)).encode() + b"\r\n\r\n"
                                              + cuerpo))
        self.addCleanup(s.cerrar)
        self.f.puertos_pid = lambda: {s.puerto: 1}
        self.assertEqual(self.f.http(f"http://127.0.0.1:{s.puerto}/startupz?x=1", 2.0, 4000), (503, cuerpo, ""))
        pet = s.peticiones[0].decode("latin-1")
        self.assertTrue(pet.startswith("GET /startupz?x=1 HTTP/1.1\r\n"), pet)
        self.assertIn("Accept: application/json", pet)

    @unittest.skipIf(colector.vigilancia is not None, "con la biblioteca de la fábrica")
    def test_sin_la_fabrica_no_hay_vigilante_ni_rutina(self):
        self.assertEqual(self.f.vigilante(), {"existe": False})
        self.assertEqual(self.f.rutina(date(2026, 1, 1)), {"log": None, "ultima": None})
        self.assertEqual(self.f.tarea("cualquiera"), {"resultado": "no_consultable"})


if __name__ == "__main__":
    unittest.main()
