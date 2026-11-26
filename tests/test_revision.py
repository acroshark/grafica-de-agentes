"""Regresiones de la revisión adversaria: origen de las peticiones, errores del propio http.server,
rutas de Windows raras, lectura del log compartiendo borrado, arranque con el log bloqueado,
textos del log que nunca deben salir, eventos del futuro, /slots que no contesta, un servicio
lento que no congela el colector, regex peligrosas en agentes.json y __pycache__."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import http.client
import json
import logging
import os
import socket
import sys
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path

import apoyo as A
import colector
import openclaw_log as ocl
import servidor

MARCA = "zqxj"


def log_silencioso(nombre: str = "pruebas.revision") -> logging.Logger:
    lg = logging.getLogger(nombre)
    lg.handlers[:] = [logging.NullHandler()]
    lg.propagate = False
    return lg


class ColectorFalso:
    def json_bytes(self) -> bytes:
        return b'{"hora":null,"gpu":null,"agentes":[],"eventos":[]}'


# --------------------------------------------------------------------------- servidor

class TestServidorEndurecido(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        servidor.log.handlers[:] = [logging.NullHandler()]
        servidor.log.propagate = False
        cls._tmp = A.dir_temporal()
        cls.web = Path(cls._tmp.name) / "web"
        cls.web.mkdir()
        (cls.web / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
        (cls.web / "juego.js").write_text("console.log('JUEGO')", encoding="utf-8")
        (cls.web / "estilo.css").write_text("body{}", encoding="utf-8")
        cls.srv = servidor.crear_servidor(ColectorFalso(), puerto=0, web=cls.web)
        cls.puerto = cls.srv.server_address[1]
        cls.hilo = threading.Thread(target=cls.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.hilo.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls._tmp.cleanup()

    def pedir(self, ruta: str, cabeceras: list[tuple[str, str]] | None = None):
        c = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        try:
            c.putrequest("GET", ruta, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", f"127.0.0.1:{self.puerto}")
            for k, v in cabeceras or []:
                c.putheader(k, v)
            c.endheaders()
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

    def test_api_rechaza_peticiones_de_otra_web(self):
        propio = f"http://127.0.0.1:{self.puerto}"
        malos = [[("Sec-Fetch-Site", "cross-site")], [("Sec-Fetch-Site", "same-site")],
                 [("Origin", "http://evil.com")], [("Origin", "null")], [("Origin", f"http://127.0.0.1:{self.puerto + 1}")],
                 [("Origin", propio), ("Origin", "http://evil.com")],
                 [("Sec-Fetch-Site", "cross-site"), ("Origin", propio)]]
        for cab in malos:
            for ruta in ("/api/estado", "/api/salud"):
                codigo, _, cuerpo = self.pedir(ruta, cab)
                self.assertEqual(codigo, 403, (ruta, cab))
                self.assertNotIn(b"agentes", cuerpo)
        buenos = [[], [("Sec-Fetch-Site", "same-origin"), ("Origin", propio)], [("Sec-Fetch-Site", "none")],
                  [("Origin", f"http://localhost:{self.puerto}")]]
        for cab in buenos:
            codigo, _, _ = self.pedir("/api/estado", cab)
            self.assertEqual(codigo, 200, cab)

    def test_la_pagina_se_puede_abrir_desde_un_enlace(self):
        codigo, _, _ = self.pedir("/", [("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Mode", "navigate")])
        self.assertEqual(codigo, 200)

    def test_errores_del_http_server_en_texto_plano_sin_reflejar_nada(self):
        # Versión ilegible o 2.0+: http.server contesta al estilo HTTP/0.9 (solo cuerpo). Antes era una
        # página HTML con la versión pedida dentro; ahora «NNN Error» sin nada de la petición.
        for peticion, codigo in ((b"GET /api/estado HTTP/<script>alert(1)</script>\r\n", b"400"),
                                 (b"GET /api/estado HTTP/9.9\r\n", b"505")):
            r = self.crudo(peticion)
            self.assertEqual(r, codigo + b" Error", peticion)
        # Método desconocido (se leen las cabeceras): respuesta completa en texto plano.
        r = self.crudo(b"<script>alert(1)</script> / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        cabecera, _, cuerpo = r.partition(b"\r\n\r\n")
        self.assertTrue(cabecera.startswith(b"HTTP/1.1 501"), cabecera[:30])
        self.assertIn(b"Content-Type: text/plain", cabecera)
        self.assertIn(b"X-Content-Type-Options: nosniff", cabecera)
        self.assertEqual(cuerpo, b"501 Error")
        self.assertNotIn(b"script", r.lower())

    def test_rutas_de_windows_raras(self):
        rutas = ["/juego.js::$DATA", "/juego.js:$DATA", "/index.html::$DATA", "/JUEGO~1.JS", "/INDEX~1.HTM",
                 "/juego.js.", "/juego.js%20", "/juego.js%2e", "/%2e/juego.js", "/juego%2ejs", "/web%5Cjuego.js",
                 "/%5C%5Cevil%5Cshare%5Cx", "/\\\\evil\\share\\x", "/%2F%2Fevil/x", "/..%5Cweb%5Cjuego.js",
                 "/con", "/aux.js", "/nul", "/juego.js%00.css", "/%E2%80%AEsj.ogeuj", "/?/../juego.js"]
        for ruta in rutas:
            codigo, _, cuerpo = self.pedir(ruta)
            if ruta == "/?/../juego.js":  # la consulta no forma parte de la ruta: es "/"
                self.assertEqual(codigo, 200)
                self.assertNotIn(b"JUEGO", cuerpo)
                continue
            self.assertIn(codigo, (400, 404), ruta)
            self.assertNotIn(b"JUEGO", cuerpo, ruta)

    def test_sin_dns_inverso_al_arrancar(self):
        self.assertEqual(self.srv.server_name, "127.0.0.1")

    def test_escuchando_y_salud_rapida_con_el_puerto_cerrado(self):
        self.assertIs(servidor.escuchando(self.puerto), True)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        libre = s.getsockname()[1]
        s.close()
        self.assertIs(servidor.escuchando(libre), False)
        t0 = time.monotonic()
        self.assertFalse(servidor.salud_ok(libre))
        self.assertLess(time.monotonic() - t0, 0.5)  # sin los ~2 s de conectar a un puerto cerrado
        self.assertTrue(servidor.salud_ok(self.puerto))


class TestSinBytecode(unittest.TestCase):
    def test_importar_no_escribe_pycache(self):
        self.assertTrue(sys.dont_write_bytecode)
        import importlib
        importlib.reload(servidor)
        importlib.reload(colector)
        self.assertTrue(sys.dont_write_bytecode)


class TestAbrirNavegador(unittest.TestCase):
    def test_usa_startfile_y_no_webbrowser(self):
        llamadas = []
        original = os.startfile
        os.startfile = llamadas.append
        try:
            servidor.abrir_navegador("http://127.0.0.1:8300/")
        finally:
            os.startfile = original
        self.assertEqual(llamadas, ["http://127.0.0.1:8300/"])
        self.assertNotIn("webbrowser", servidor.__dict__)


# --------------------------------------------------------------------------- log de OpenClaw

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE]
_k32.CreateFileW.restype = wt.HANDLE
_k32.CloseHandle.argtypes = [wt.HANDLE]


def bloquear(ruta: Path):
    """Abre el archivo SIN compartir nada (como haría un escritor exclusivo)."""
    h = _k32.CreateFileW(str(ruta), 0x80000000, 0, None, 3, 0x80, None)
    assert h and h != ctypes.c_void_p(-1).value, ctypes.get_last_error()
    return h


class TestLecturaCompartida(unittest.TestCase):
    def setUp(self):
        self._tmp = A.dir_temporal()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_leer_no_impide_renombrar_ni_borrar(self):
        ruta = self.dir / "openclaw-2026-09-30.log"
        ruta.write_bytes(b"linea\n" * 100)
        with ocl.abrir_compartido(ruta) as f:
            self.assertEqual(f.read(6), b"linea\n")
            os.replace(ruta, self.dir / "openclaw-2026-09-30.1.log")  # rotación del gateway
            (self.dir / "openclaw-2026-09-30.log").write_bytes(b"nuevo\n")
            os.remove(self.dir / "openclaw-2026-09-30.1.log")  # limpieza de logs viejos
            self.assertEqual(f.read(6), b"linea\n")
        self.assertFalse((self.dir / "openclaw-2026-09-30.1.log").exists())

    def test_abrir_un_archivo_que_no_existe_da_oserror(self):
        with self.assertRaises(OSError):
            ocl.abrir_compartido(self.dir / "no-existe.log")

    def test_arranque_con_el_log_bloqueado_reintenta_y_lee_solo_el_final(self):
        ahora = A.hora(23, 0)
        lineas = [A.l_webchat(A.hora(10, 0) + timedelta(seconds=i), i % 2 == 0) for i in range(3000)]
        ruta = A.escribir_log(self.dir, ahora.date(), lineas)
        self.assertGreater(ruta.stat().st_size, 600_000)
        lector = ocl.LectorLog(self.dir, bytes_arranque=64 * 1024)
        h = bloquear(ruta)
        try:
            self.assertEqual(lector.leer(ahora), [])
            self.assertFalse(lector.iniciado)
            self.assertEqual(lector.leer(ahora), [])
        finally:
            _k32.CloseHandle(h)
        leidas = lector.leer(ahora)
        self.assertTrue(lector.iniciado)
        self.assertLess(sum(len(l) + 1 for l in leidas), 64 * 1024)  # la cola, no desde el byte 0
        self.assertGreater(len(leidas), 10)
        with open(ruta, "ab") as f:
            f.write(A.l_webchat(A.hora(22, 59)).encode() + b"\n")
        self.assertEqual(len(lector.leer(ahora)), 1)


class TestNadaDelLogSale(unittest.TestCase):
    """Un marcador metido en TODOS los campos de texto de las líneas que se analizan no debe
    aparecer nunca en /api/estado: solo salen plantillas fijas y nombres de herramienta conocidos."""

    def lineas_hostiles(self, t0):
        m = MARCA
        t = [t0 + timedelta(seconds=i) for i in range(60)]
        run, ses = A.RUN1, A.SES1
        L = A.linea
        return [
            A.l_chat_send(t[0]),
            A.l_prep(t[1]),
            L("agent/embedded", f"[trace:embedded-run] prep stages: runId={run} sessionId={ses} phase={m}-fase "
              f"pid=1 {m}", t=t[2], nivel="WARN", traza=A.TRAZA1),
            A.l_hito(t[3], hito=f"{m}_hito", clave=f"agent:main:{m}"),
            A.l_hito(t[4], hito="tool_execution_started", clave=f"agent:main:{m}-clave"),
            L("provider-transport-fetch", f"[model-fetch] response provider={m} api={m} model={m}-modelo status=200 "
              f"elapsedMs=5 {m}", t=t[5], traza=A.TRAZA1),
            L("provider-transport-fetch", f"[model-fetch] error provider={m} api={m} model={m} elapsedMs=5 name={m}",
              t=t[6], nivel="WARN", traza=A.TRAZA1),
            L("agent/embedded", f"transient same-model retry 1/8 for {m}/x reason={m}_motivo", t=t[7], traza=A.TRAZA1),
            L(None, f"[tools] {m}_tool failed: {m} raw_params={{\"command\":\"{m}\"}}", t=t[8], nivel="ERROR",
              traza=A.TRAZA1),
            L(None, f"[tools] exec failed: exec denied: {m} raw_params={{}}", t=t[9], nivel="ERROR", traza=A.TRAZA1),
            L(None, f"[tools] ls failed: Path escapes sandbox root ({m}): {m}", t=t[10], nivel="WARN",
              traza=A.TRAZA1),
            L("diagnostic", f"stalled session: sessionId={ses} sessionKey=agent:main:{m} state={m}_estado age=50s "
              f"queueDepth=0 reason={m}_razon classification={m} activeWorkKind={m}_trabajo lastProgress={m} "
              f"activeTool={m}_tool activeToolCallId={m} lastAssistant={m} activeTool=exec {m}", t=t[11], nivel="WARN"),
            A.l_bloqueo(t[12], tool=f"{m}tool", ultimo=f"{m} activeTool=exec "),
            L("agent/embedded", {"event": "embedded_run_agent_end", "runId": run, "isError": True,
                                 "error": f"{m} <script>", "failoverReason": f"{m}_motivo"},
              "embedded run agent end", t=t[13], nivel="WARN", traza=A.TRAZA1),
            L("gateway/ws", f"⇄ res ✗ agent errorCode={m.upper()} errorMessage={m} runId={A.RUN2} conn={m}",
              t=t[14], traza=A.TRAZA2),
            L("agents/agent-command", f"[agent] run {A.RUN2} ended with stopReason={m}", t=t[15], traza=A.TRAZA2),
            L("main-session-restart-recovery", f"main-session restart recovery terminal: session=agent:main:{m} "
              f"run={run} status={m}", t=t[16]),
            L("provider-local-service", f"starting llama-cpp local service: C:\\{m}\\llama-server.exe", t=t[17]),
            L("provider-local-service", f"stopping local model service: reason={m}", t=t[18]),
            L("provider-local-service", f"llama-cpp local service exited: code=1 {m}", t=t[19]),
            L("gateway/ws", f"webchat connected conn={m} remote={m} client={m}", t=t[20]),
            L("diagnostic", {"errorName": m}, f"lane task error: lane=session:agent:main:{m} durationMs=1 "
              f"error=\"{m}\"", t=t[21], nivel="ERROR"),
            L("agent/embedded", {"event": "embedded_run_failover_decision", "runId": run, "decision": "surface_error",
                                 "failoverReason": m}, "x", t=t[22], nivel="WARN", traza=A.TRAZA1),
            L(None, f'{{"subsystem":"gateway/ws"}} {m}', t=t[23]),
            L("gateway", f"{m} gateway ready", t=t[24]),
        ]

    def test_marcador_en_todos_los_campos(self):
        with A.dir_temporal() as tmp:
            dir_log = Path(tmp) / "openclaw"
            dir_log.mkdir()
            ahora = A.hora(23, 0)
            A.escribir_log(dir_log, ahora.date(), self.lineas_hostiles(A.hora(22, 58)))
            reloj = A.reloj_fijo(ahora)
            f = A.FuentesFalsas(dir_log)
            c = colector.Colector(f, ruta_extras=Path(tmp) / "no.json", log=log_silencioso(), reloj=reloj)
            for i in range(4):
                c._prox.clear()
                c.tick()
                if i == 1:  # más líneas hostiles ya en vivo (no solo en el arranque)
                    A.escribir_log(dir_log, ahora.date(), self.lineas_hostiles(A.hora(23, 0, 3)), modo="a")
                reloj.avanzar(2)
            texto = c.json_bytes().decode("ascii").lower()
            self.assertNotIn(MARCA, texto)
            snap = json.loads(texto)
            eventos = [e["texto"] for e in snap["eventos"]]
            self.assertTrue(any("intento fallido (error)" in e for e in eventos), eventos)


class TestEventosDelFuturo(unittest.TestCase):
    def test_una_linea_con_hora_del_futuro_se_descarta(self):
        with A.dir_temporal() as tmp:
            dir_log = Path(tmp) / "openclaw"
            dir_log.mkdir()
            ahora = A.hora(12, 0)
            futuro = ahora + timedelta(days=300)
            A.escribir_log(dir_log, ahora.date(), [A.l_chat_send(futuro), A.l_modelo_ok(futuro)])
            gw = {k: v for k, v in A.respuestas_tipicas().items() if ":18789/" in k}  # solo el gateway vivo
            f = A.FuentesFalsas(dir_log, procesos=[], http=gw)
            f.vigilante = lambda: {}
            f.rutina = lambda hoy: {"log": None, "ultima": None}
            reloj = A.reloj_fijo(ahora)
            c = colector.Colector(f, ruta_extras=Path(tmp) / "no.json", log=log_silencioso(), reloj=reloj)
            for _ in range(2):
                c._prox.clear()
                c.tick()
                reloj.avanzar(1)
            snap = json.loads(c.json_bytes())
            self.assertEqual([e for e in snap["eventos"] if e["agente"] == "openclaw-asistente"], [])
            self.assertFalse(c.maquina.estados["main"].activa)


# --------------------------------------------------------------------------- colector

class TestModeloOcupado(unittest.TestCase):
    def test_slots_que_no_contesta_a_tiempo_cuenta_como_ocupado(self):
        with A.dir_temporal() as tmp:
            dir_log = Path(tmp) / "openclaw"
            dir_log.mkdir()
            f = A.FuentesFalsas(dir_log)
            f.respuestas["http://127.0.0.1:8084/slots"] = (None, b"", "timeout")
            c = colector.Colector(f, ruta_extras=Path(tmp) / "no.json", log=log_silencioso(),
                                  reloj=A.reloj_fijo(A.hora(23, 0)))
            c._prox.clear()
            c.tick()
            mo = [a for a in json.loads(c.json_bytes())["agentes"] if a["id"] == "modelo-openclaw"][0]
            self.assertEqual((mo["estado"], mo["actividad"]), ("trabajando", "Generando texto"))
            self.assertTrue(c.llamas[8084].procesando)
            # /slots vuelve a contestar: se usa lo que diga
            f.respuestas["http://127.0.0.1:8084/slots"] = (200, b'[{"id":0,"is_processing":false}]', "")
            c._prox.clear()
            c.tick()
            self.assertFalse(c.llamas[8084].procesando)

    def test_slots_que_falla_por_otra_cosa_no_es_ocupado(self):
        with A.dir_temporal() as tmp:
            dir_log = Path(tmp) / "openclaw"
            dir_log.mkdir()
            f = A.FuentesFalsas(dir_log)
            f.respuestas["http://127.0.0.1:8084/slots"] = (501, b"", "")
            c = colector.Colector(f, ruta_extras=Path(tmp) / "no.json", log=log_silencioso(),
                                  reloj=A.reloj_fijo(A.hora(23, 0)))
            c._prox.clear()
            c.tick()
            self.assertFalse(c.llamas[8084].procesando)


class TestServicioLento(unittest.TestCase):
    def test_un_servicio_colgado_no_congela_el_log_ni_la_instantanea(self):
        with A.dir_temporal() as tmp:
            dir_log = Path(tmp) / "openclaw"
            dir_log.mkdir()
            f = A.FuentesFalsas(dir_log)
            soltar, bloquear_comfy, colgado = threading.Event(), threading.Event(), threading.Event()
            http_original = f.http

            def http_lento(url, timeout=1.5, max_bytes=2_000_000):
                if url.startswith("http://127.0.0.1:8188") and bloquear_comfy.is_set():
                    colgado.set()
                    soltar.wait(20)  # ComfyUI «colgado»
                return http_original(url, timeout, max_bytes)
            f.http = http_lento
            f.gpu = lambda: None
            c = colector.Colector(f, ruta_extras=Path(tmp) / "no.json", log=log_silencioso())
            c.iniciar()
            try:
                bloquear_comfy.set()
                c._prox.pop("comfy", None)
                self.assertTrue(colgado.wait(5), "el hilo de servicios no llegó a consultar ComfyUI")
                ticks0 = c.ticks
                A.escribir_log(dir_log, c.reloj().date(), [A.l_webchat(c.reloj() - timedelta(seconds=1))], modo="a")
                limite = time.monotonic() + 8
                textos: list[str] = []
                while time.monotonic() < limite:
                    textos = [e["texto"] for e in json.loads(c.json_bytes())["eventos"]]
                    if c.ticks - ticks0 >= 2 and "Chat web abierto" in textos:
                        break
                    time.sleep(0.1)
                self.assertFalse(soltar.is_set())  # ComfyUI sigue colgado...
                self.assertGreaterEqual(c.ticks - ticks0, 2)  # ...y la instantánea se sigue renovando
                self.assertIn("Chat web abierto", textos)  # ...con lo nuevo del log
            finally:
                soltar.set()
                c.detener()


class TestRegexPeligrosas(unittest.TestCase):
    def test_heuristica(self):
        peligrosas = [r"(a+)+", r"((a+))+", r"(?:\w*x)*", r"(x|y+){2,}", r"(a{2,5})+", r"(.*a){3,}", r"([a-z]+\.)*z"]
        buenas = [r"[\\/]sincronizar_imagenes\.py", r'(^|[\s"\\/])mi_bot\.js(["\s]|$)', r"(a|b)+", r"(a+)?",
                  r"worker\.js", r"([+*])+", r"\(a+\)+", r"[(]a+[)]+"]
        for p in peligrosas:
            self.assertTrue(colector.regex_peligrosa(p), p)
        for p in buenas:
            self.assertFalse(colector.regex_peligrosa(p), p)

    def test_agentes_json_con_regex_peligrosa_se_ignora(self):
        with A.dir_temporal() as tmp:
            ruta = Path(tmp) / "agentes.json"
            ruta.write_text(json.dumps({"agentes": [
                {"id": "lento", "nombre": "Lento", "estacion": "taller", "exe": "python.exe", "regex": "(a+)+$"},
                {"id": "bueno", "nombre": "Bueno", "estacion": "taller", "exe": "python.exe", "regex": r"x\.py"}]}),
                encoding="utf-8")
            self.assertEqual([e.id for e in colector.cargar_extras(ruta, log_silencioso())], ["bueno"])


@unittest.skipUnless(colector.sistema.DISPONIBLE, "solo en Windows")
class TestFuentesProcesos(unittest.TestCase):
    """Una sola instantánea por ciclo y líneas de comandos leídas una vez por proceso."""

    def setUp(self):
        self.v = colector.sistema
        self.orig = (self.v.listar_procesos, self.v.linea_comandos)
        self.sistema = [self.v.Proceso(10, 1, "node.exe", None), self.v.Proceso(11, 1, "Python.exe", None),
                        self.v.Proceso(12, 1, "explorer.exe", None)]
        self.lecturas: list[int] = []
        self.snapshots = 0
        self.lineas = {10: "node gateway", 11: None}

        def listar():
            self.snapshots += 1
            return [self.v.Proceso(p.pid, p.ppid, p.nombre, None) for p in self.sistema]

        def linea(pid):
            self.lecturas.append(pid)
            return self.lineas.get(pid)
        self.v.listar_procesos, self.v.linea_comandos = listar, linea
        self.f = colector.Fuentes()

    def tearDown(self):
        self.v.listar_procesos, self.v.linea_comandos = self.orig

    def test_cache_de_lineas_y_una_instantanea(self):
        r = self.f.procesos({"node.exe", "python.exe"})
        self.assertEqual([(p.pid, p.linea) for p in r], [(10, "node gateway"), (11, None)])
        self.assertEqual(len(self.f.todos()), 3)
        self.assertEqual(self.snapshots, 1)  # todos() reaprovecha la instantánea
        self.lineas[11] = "python x.py"
        r = self.f.procesos({"node.exe", "python.exe"})
        self.assertEqual([(p.pid, p.linea) for p in r], [(10, "node gateway"), (11, "python x.py")])
        self.assertEqual(self.lecturas, [10, 11, 11])  # la de 10 no se relee; la ilegible sí
        self.sistema = [self.v.Proceso(10, 5, "node.exe", None)]  # PID reutilizado por otro proceso
        self.lineas[10] = "otro"
        r = self.f.procesos({"node.exe"})
        self.assertEqual([(p.pid, p.linea) for p in r], [(10, "otro")])
        self.assertEqual(set(self.f._lineas), {(10, 5, "node.exe")})


class TestTextosLegibles(unittest.TestCase):
    def test_tarea_programada_del_gateway(self):
        with A.dir_temporal() as tmp:
            dir_log = Path(tmp) / "openclaw"
            dir_log.mkdir()
            c = colector.Colector(A.FuentesFalsas(dir_log), ruta_extras=Path(tmp) / "no.json", log=log_silencioso(),
                                  reloj=A.reloj_fijo(A.hora(23, 0)))
            c._fuente("tareas", c._leer_tareas)
            c._prox.clear()
            c.tick()
            gw = [a for a in json.loads(c.json_bytes())["agentes"] if a["id"] == "openclaw-gateway"][0]
            self.assertEqual(gw["detalles"]["tarea programada"], "en marcha")


if __name__ == "__main__":
    unittest.main()
