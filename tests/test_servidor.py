"""Servidor HTTP: lista blanca de Host, estáticos, path traversal, métodos y cabeceras."""
from __future__ import annotations

import http.client
import json
import logging
import socket
import threading
import unittest
from pathlib import Path

import apoyo as A
import servidor


class ColectorFalso:
    def json_bytes(self) -> bytes:
        return b'{"hora":"2026-09-30T23:00:00+02:00","gpu":null,"agentes":[],"eventos":[]}'


class TestServidor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        servidor.log.handlers[:] = [logging.NullHandler()]
        servidor.log.propagate = False
        cls._tmp = A.dir_temporal()
        base = Path(cls._tmp.name)
        cls.web = base / "web"
        cls.web.mkdir()
        (cls.web / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
        (cls.web / "juego.js").write_text("console.log(1)", encoding="utf-8")
        (cls.web / "estilo.css").write_text("body{}", encoding="utf-8")
        (cls.web / "secreto.txt").write_text("SECRETO", encoding="utf-8")
        (base / "fuera.html").write_text("FUERA", encoding="utf-8")
        cls.srv = servidor.crear_servidor(ColectorFalso(), puerto=0, web=cls.web)
        cls.puerto = cls.srv.server_address[1]
        cls.hilo = threading.Thread(target=cls.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.hilo.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls._tmp.cleanup()

    def pedir(self, ruta: str, metodo: str = "GET", host: str | None = None, cuerpo: bytes | None = None):
        c = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        try:
            c.putrequest(metodo, ruta, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", host if host is not None else f"127.0.0.1:{self.puerto}")
            if cuerpo is not None:
                c.putheader("Content-Length", str(len(cuerpo)))
            c.endheaders(cuerpo)
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def crudo(self, peticion: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.puerto), timeout=5) as s:
            s.sendall(peticion)
            datos = b""
            while True:
                trozo = s.recv(65536)
                if not trozo:
                    break
                datos += trozo
            return datos

    # -- Host
    def test_host_valido(self):
        for host in (f"127.0.0.1:{self.puerto}", f"localhost:{self.puerto}", f"LOCALHOST:{self.puerto}"):
            codigo, _, cuerpo = self.pedir("/api/salud", host=host)
            self.assertEqual((codigo, json.loads(cuerpo)), (200, {"ok": True}), host)

    def test_host_invalido(self):
        for host in ("evil.com", f"evil.com:{self.puerto}", "127.0.0.1", "localhost", f"127.0.0.1:{self.puerto + 1}",
                     f"127.0.0.1.nip.io:{self.puerto}", f"[::1]:{self.puerto}", "", f"127.0.0.1:{self.puerto} x"):
            for ruta in ("/api/estado", "/", "/api/salud"):
                codigo, _, cuerpo = self.pedir(ruta, host=host)
                self.assertEqual(codigo, 421, (host, ruta))
                self.assertNotIn(b"agentes", cuerpo)

    def test_sin_host_y_host_duplicado(self):
        r = self.crudo(b"GET /api/estado HTTP/1.0\r\n\r\n")
        self.assertTrue(r.startswith(b"HTTP/1.1 421"), r[:40])
        r = self.crudo(f"GET /api/estado HTTP/1.1\r\nHost: 127.0.0.1:{self.puerto}\r\nHost: evil.com\r\n"
                       "Connection: close\r\n\r\n".encode())
        self.assertTrue(r.startswith(b"HTTP/1.1 421"), r[:40])

    def test_forma_absoluta_rechazada(self):
        r = self.crudo(f"GET http://evil.com/api/estado HTTP/1.1\r\nHost: 127.0.0.1:{self.puerto}\r\n"
                       "Connection: close\r\n\r\n".encode())
        self.assertTrue(r.startswith(b"HTTP/1.1 400"), r[:40])

    # -- API
    def test_estado_json_sin_cache(self):
        codigo, cab, cuerpo = self.pedir("/api/estado")
        self.assertEqual(codigo, 200)
        self.assertEqual(cab["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(cab["Cache-Control"], "no-store")
        self.assertEqual(cab["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("Access-Control-Allow-Origin", cab)
        self.assertEqual(json.loads(cuerpo)["agentes"], [])
        codigo, cab, _ = self.pedir("/api/estado?t=123")
        self.assertEqual(codigo, 200)

    def test_salud_sin_cache(self):
        _, cab, _ = self.pedir("/api/salud")
        self.assertEqual(cab["Cache-Control"], "no-store")

    # -- estáticos
    def test_estaticos_de_la_lista_blanca(self):
        esperado = {"/": "text/html", "/index.html": "text/html", "/juego.js": "text/javascript",
                    "/estilo.css": "text/css"}
        for ruta, tipo in esperado.items():
            codigo, cab, _ = self.pedir(ruta)
            self.assertEqual(codigo, 200, ruta)
            self.assertTrue(cab["Content-Type"].startswith(tipo), ruta)
            self.assertEqual(cab["X-Frame-Options"], "DENY")
        _, cab, _ = self.pedir("/")
        self.assertIn("script-src 'self'", cab["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", cab["Content-Security-Policy"])

    def test_nada_fuera_de_la_lista_blanca(self):
        rutas = ["/secreto.txt", "/web/index.html", "/../fuera.html", "/..%2ffuera.html", "/%2e%2e/fuera.html",
                 "/..\\fuera.html", "/juego.js%00", "/juego.js/", "/JUEGO.JS", "/index.html/..", "/servidor.py",
                 "/api/estado/", "/api", "/datos/servidor.log", "/agentes.json", "/./juego.js", "/juego.js.bak",
                 "/c:/windows/win.ini", "/%5c..%5cfuera.html"]
        for ruta in rutas:
            codigo, _, cuerpo = self.pedir(ruta)
            self.assertIn(codigo, (400, 404), ruta)
            self.assertNotIn(b"SECRETO", cuerpo)
            self.assertNotIn(b"FUERA", cuerpo)

    def test_doble_barra_rechazada(self):
        # http.server colapsa "//" inicial en "/" (gh-87389); el servidor mira la línea original.
        for ruta in ("//evil.com/api/estado", "//api/estado", "///api/salud"):
            codigo, _, cuerpo = self.pedir(ruta)
            self.assertEqual(codigo, 400, ruta)
            self.assertNotIn(b"agentes", cuerpo)

    def test_ruta_enorme(self):
        codigo, _, _ = self.pedir("/" + "a" * 5000)
        self.assertEqual(codigo, 400)

    def test_estatico_ausente(self):
        (self.web / "estilo.css").rename(self.web / "estilo.bak")
        try:
            codigo, _, _ = self.pedir("/estilo.css")
            self.assertEqual(codigo, 404)
        finally:
            (self.web / "estilo.bak").rename(self.web / "estilo.css")

    # -- métodos
    def test_solo_lectura(self):
        for metodo in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            codigo, cab, _ = self.pedir("/api/estado", metodo, cuerpo=b"{}")
            self.assertEqual(codigo, 405, metodo)
            self.assertEqual(cab["Allow"], "GET, HEAD")
        codigo, _, _ = self.pedir("/api/estado", "POST", host="evil.com", cuerpo=b"{}")
        self.assertEqual(codigo, 421)

    def test_head_sin_cuerpo(self):
        codigo, cab, cuerpo = self.pedir("/", "HEAD")
        self.assertEqual(codigo, 200)
        self.assertEqual(cuerpo, b"")
        self.assertGreater(int(cab["Content-Length"]), 0)

    def test_favicon(self):
        codigo, _, _ = self.pedir("/favicon.ico")
        self.assertEqual(codigo, 204)


class TestPuertoExclusivo(unittest.TestCase):
    def test_segundo_servidor_en_el_mismo_puerto_falla(self):
        a = servidor.crear_servidor(ColectorFalso(), puerto=0)
        try:
            with self.assertRaises(OSError):
                servidor.crear_servidor(ColectorFalso(), puerto=a.server_address[1])
        finally:
            a.server_close()


if __name__ == "__main__":
    unittest.main()
