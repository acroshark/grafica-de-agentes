"""ComfyUI y vídeos: extracto del prompt (con texto hostil), quién pide cada imagen, última imagen
(/history + /api/comfyui/ultima: validación, tope de tamaño, caché y protecciones) y detalle de los
jobs de vídeo de la fábrica (id con traversal, job enorme o inválido, fases)."""
from __future__ import annotations

import http.client
import json
import logging
import os
import re
import socket
import stat
import struct
import threading
import time
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import apoyo as A
import colector
import comfy_info as ci
import procesos
import servidor
import video_info as vi

def png(ancho: int = 64, alto: int = 96) -> bytes:
    """PNG mínimo con su cabecera IHDR real (el servidor lee de ahí el tamaño en píxeles)."""
    def trozo(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", struct.pack(">IIBBBBB", ancho, alto, 8, 2, 0, 0, 0))
            + trozo(b"IDAT", zlib.compress(b"\x00" * 16)) + trozo(b"IEND", b""))


def jpg(ancho: int = 64, alto: int = 96, exif: bytes = b"") -> bytes:
    """JPEG mínimo: SOI, APP0 (JFIF), APP1 opcional (EXIF, ICC...), SOF0 con el tamaño, SOS y EOI."""
    app1 = b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif if exif else b""
    sof = (b"\xff\xc0\x00\x11\x08" + alto.to_bytes(2, "big") + ancho.to_bytes(2, "big")
           + b"\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00")
    return (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + app1 + sof
            + b"\xff\xda\x00\x02" + b"\x00" * 20 + b"\xff\xd9")


def webp(ancho: int = 64, alto: int = 96, modo: str = "VP8 ") -> bytes:
    if modo == "VP8 ":
        cuerpo = b"\x00\x00\x00\x9d\x01\x2a" + ancho.to_bytes(2, "little") + alto.to_bytes(2, "little") + b"\x00" * 20
    elif modo == "VP8L":
        cuerpo = b"\x2f" + ((ancho - 1) | ((alto - 1) << 14)).to_bytes(4, "little") + b"\x00" * 20
    else:  # VP8X
        cuerpo = b"\x00\x00\x00\x00" + (ancho - 1).to_bytes(3, "little") + (alto - 1).to_bytes(3, "little")
    trozo = modo.encode() + len(cuerpo).to_bytes(4, "little") + cuerpo
    return b"RIFF" + (len(trozo) + 4).to_bytes(4, "little") + b"WEBP" + trozo


PNG = png()
JPG = jpg()
WEBP = webp()
CONTROL = re.compile("[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
URL_HIST = "http://127.0.0.1:8188/history"


def log_silencioso() -> logging.Logger:
    lg = logging.getLogger("pruebas.imagenes")
    lg.handlers[:] = [logging.NullHandler()]
    lg.propagate = False
    return lg


def cola(grafo: dict, pendientes: int = 0, pid: str = "aaaa-1") -> bytes:
    return json.dumps({"queue_running": [[1, pid, grafo, {"client_id": "x"}, ["9"]]],
                       "queue_pending": [[2 + i, f"p{i}", {}, {}, []] for i in range(pendientes)]}).encode()


# --------------------------------------------------------------------------- prompt
class TestExtraerPrompt(unittest.TestCase):
    def test_grafo_de_la_fabrica(self):
        self.assertEqual(ci.extraer_prompt(A.grafo_zimage("a lighthouse at dusk, 35mm")), "a lighthouse at dusk, 35mm")

    def test_texto_hostil_saneado_y_recortado(self):
        hostil = ("\u202eevil\u202c <script>alert(1)</script>\u200b\u2066 woman\x00 in a\r\n straw\x1b[31m hat "
                  "\ufeff" + "x" * 100_000)
        t = ci.extraer_prompt(A.grafo_zimage(hostil))
        self.assertLessEqual(len(t), 90)
        self.assertFalse(CONTROL.search(t), repr(t))
        self.assertTrue(t.endswith("…"))
        self.assertIn("woman in a straw", t.replace("[31m", ""))

    def test_elige_el_positivo_aunque_el_negativo_sea_mas_largo(self):
        g = A.grafo_zimage("a cat", negativo="blurry, lowres, bad anatomy, watermark, text, " * 5)
        self.assertEqual(ci.extraer_prompt(g), "a cat")

    def test_sin_sampler_el_mas_largo(self):
        g = {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "corto"}},
             "2": {"class_type": "CLIPTextEncodeSDXL", "inputs": {"text_g": "un texto bastante más largo"}}}
        self.assertEqual(ci.extraer_prompt(g), "un texto bastante más largo")

    def test_texto_desde_un_nodo_string_y_guidance_de_flux(self):
        g = {"5": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "mountain lake, fog"}},
             "6": {"class_type": "CLIPTextEncode", "inputs": {"text": ["5", 0], "clip": ["1", 0]}},
             "7": {"class_type": "FluxGuidance", "inputs": {"conditioning": ["6", 0], "guidance": 3.5}},
             "8": {"class_type": "CLIPTextEncode", "inputs": {"text": "neg neg neg neg neg neg neg neg neg"}},
             "9": {"class_type": "KSampler", "inputs": {"positive": ["7", 0], "negative": ["8", 0]}}}
        self.assertEqual(ci.extraer_prompt(g), "mountain lake, fog")

    def test_grafos_raros_no_rompen(self):
        ciclo = {"1": {"class_type": "FluxGuidance", "inputs": {"conditioning": ["2", 0]}},
                 "2": {"class_type": "FluxGuidance", "inputs": {"conditioning": ["1", 0]}},
                 "3": {"class_type": "KSampler", "inputs": {"positive": ["1", 0]}},
                 "4": {"class_type": "CLIPTextEncode", "inputs": {"text": ["4", 0]}}}
        for g in (None, [], "texto", 5, {"1": "x"}, {"1": {"class_type": 7, "inputs": []}}, ciclo,
                  {str(i): {"class_type": "CLIPTextEncode", "inputs": {"text": "t" * (i % 7)}} for i in range(5000)}):
            r = ci.extraer_prompt(g)
            self.assertTrue(r is None or (isinstance(r, str) and len(r) <= 90))

    def test_analizar_cola(self):
        r = ci.analizar_cola(json.loads(cola(A.grafo_zimage("playa"), pendientes=2)))
        self.assertEqual((r["en_curso"], r["pendientes"], r["prompt"], r["prefijo"]), (1, 2, "playa", "web/playa-ibicenca"))
        for raro in (None, [], {}, {"queue_running": "x", "queue_pending": []}, {"queue_running": [], "queue_pending": 3}):
            self.assertIsNone(ci.analizar_cola(raro))
        r = ci.analizar_cola({"queue_running": [["x"], 5, None], "queue_pending": []})
        self.assertEqual((r["en_curso"], r["prompt"]), (3, None))
        profundo = {"queue_running": [[1, "id", {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": ["2", 0]}},
                                                 "2": {"inputs": {"value": ["3", 0]}},
                                                 "3": {"inputs": {"value": ["2", 0]}}}, {}, []]],
                    "queue_pending": []}
        self.assertEqual(ci.analizar_cola(profundo)["en_curso"], 1)


# --------------------------------------------------------------------------- quién lo pide
class TestQuienPide(unittest.TestCase):
    def test_tabla(self):
        casos = [
            ("openclaw", {"fabrica_video": True, "estudio": True}, ci.FABRICA_VIDEO),
            ("openclaw", {"panel_imagen": True}, ci.PANEL_IMAGEN),
            ("openclaw", {"fabrica_imagen": True}, ci.FABRICA_IMAGEN),
            ("openclaw", {}, ci.FABRICA),
            ("web/playa-ibicenca", {"journi": True}, ci.ESTUDIO),
            ("web\\personaje", {}, ci.ESTUDIO),
            ("generador", {"generador": True, "panel_wf": True}, ci.GENERADOR),
            ("generador", {"panel_wf": True, "journi": True}, ci.PANEL_WF),
            ("generador", {"journi": True}, ci.JOURNI),
            ("generador", {"journi_puntual": True, "panel_wf": True}, ci.JOURNI),
            ("generador", {}, ci.GENERADOR),
            ("ComfyUI", {"estudio": True, "panel_wf": True, "journi": True}, ci.DESCONOCIDO),
            (None, {"estudio": True, "panel_wf": True, "journi": True}, ci.DESCONOCIDO),
            (None, {"fabrica_video": True}, ci.FABRICA_VIDEO),
            (None, {"generador": True}, ci.GENERADOR),
        ]
        for prefijo, cand, esperado in casos:
            self.assertEqual(ci.quien_pide(prefijo, cand), esperado, (prefijo, cand))

    def test_procesos_de_cada_herramienta(self):
        P = A.P
        py = r"C:\Python311\python.exe"
        lista = [
            P(1, 0, "python.exe", f"{A.VENV_PY} -I -B {A.FAB}\\crear_video.py --ws autonomo --job video-ferralla"),
            P(2, 1, "python.exe", f"{py} -I -B {A.FAB}\\crear_video.py --ws autonomo --job video-ferralla"),
            P(3, 0, "python.exe", f"{A.VENV_PY} -I -B {A.FAB}\\generar_imagen.py --ws asistente --job "
                                  "panel-img-20260930233500-1"),
            P(4, 0, "python.exe", f"{A.VENV_PY} -I -B {A.FAB}\\generar_imagen.py --ws asistente --job img-gato"),
            P(5, 0, "pythonw.exe", f'"{py}w" "D:\\OneDrive\\Journi.to\\scripts\\guide-imagenes\\sincronizar_imagenes.py"'),
            P(6, 0, "python.exe", "python ilustrar_articulos.py plan-imagenes.json"),
            P(7, 0, "python.exe", "python servidor.py"),                      # Estudio (web.bat), puerto 8191
            P(8, 0, "pythonw.exe", '"C:\\Python311\\pythonw.exe" "D:\\OneDrive\\herramientas\\panel-workflows\\servidor.py"'),
            P(9, 0, "python.exe", 'python "D:\\OneDrive\\herramientas\\generador-local\\generar_imagen.py" "SECRETO un gato"'),
            P(10, 0, "pythonw.exe", 'D:\\OpenClaw-runtime\\venv\\Scripts\\pythonw.exe -I -B "D:\\OneDrive\\Grafica de agentes\\servidor.py"'),
            P(11, 0, "python.exe", "python servidor.py"),                     # otro servidor.py sin puerto conocido
        ]
        c = procesos.clasificar(lista, puertos={8191: 7, 8300: 10})
        self.assertEqual([(h.pid, h.script, h.job, h.ws, h.agente) for h in c.hijos],
                         [(1, "crear_video", "video-ferralla", "autonomo", "autonomo"),
                          (4, "generar_imagen", "img-gato", "asistente", "main")])
        self.assertEqual([(h.pid, h.job) for h in c.panel_imagen], [(3, "panel-img-20260930233500-1")])
        self.assertEqual((c.journi, c.journi_puntual, c.estudio, c.panel_wf, c.generador), ([5], [6], [7], [8], [9]))
        # sin tabla de puertos, «python servidor.py» no se atribuye a nadie
        self.assertEqual(procesos.clasificar(lista).estudio, [])
        # el Estudio lanzado con ruta completa se reconoce sin puertos
        c2 = procesos.clasificar([P(1, 0, "python.exe", 'python "D:\\OneDrive\\herramientas\\web\\servidor.py"')])
        self.assertEqual(c2.estudio, [1])
        # el panel no hace trabajar al Asistente: su generar_imagen no es un hijo del agente
        self.assertNotIn("main", {h.agente for h in procesos.clasificar([lista[2]]).hijos})


# --------------------------------------------------------------------------- historial e imagen
class TestHistorial(unittest.TestCase):
    def test_entrada_valida(self):
        h = ci.analizar_historial(json.loads(A.historial()))
        self.assertTrue(h["ok"])
        self.assertEqual(h["imagen"], {"filename": "playa-ibicenca_00007_.png", "subfolder": "web", "type": "output"})
        self.assertTrue(re.fullmatch(r"[0-9a-f]{12}", h["id"]))
        self.assertEqual(h["prefijo"], "web/playa-ibicenca")
        self.assertIsNotNone(h["hora"].tzinfo)

    def test_nombres_y_carpetas_peligrosos(self):
        malos = [("../x.png", "web"), ("..\\x.png", ""), ("a/b.png", ""), ("C:\\x.png", ""), ("x.png.exe", ""),
                 ("x.svg", ""), (".png", ""), ("x..png", ""), ("", ""), ("x.png", ".."), ("x.png", "../.."),
                 ("x.png", "/abs"), ("x.png", "C:\\Windows"), ("x.png", "a\\..\\b"), ("x.png", "a/./b"),
                 ("x.png", "\\\\srv\\c"), ("x.png", "a/b/c/d/e"), ("x.png", "web "), ("x.png", "web."),
                 ("con\x00.png", ""), ("x\u202e.png", ""), (5, ""), ("x.png", 5)]
        for nombre, sub in malos:
            self.assertIsNone(ci.imagen_valida({"filename": nombre, "subfolder": sub, "type": "output"}), (nombre, sub))
        for tipo in ("temp", "input", None, "OUTPUT"):
            self.assertIsNone(ci.imagen_valida({"filename": "x.png", "subfolder": "", "type": tipo}))
        self.assertIsNotNone(ci.imagen_valida({"filename": "ComfyUI_00001_.png", "subfolder": "a\\b", "type": "output"}))
        self.assertIsNotNone(ci.imagen_valida({"filename": "x (1).webp", "type": "output"}))

    def test_fallo_y_basura(self):
        h = ci.analizar_historial(json.loads(A.historial(ok=False)))
        self.assertEqual((h["ok"], h["error"], h["imagen"]), (False, True, None))
        for raro in (None, [], {}, {"x": []}, {"<script>": {}}, {"a" * 200: {}}):
            self.assertIsNone(ci.analizar_historial(raro))

    def test_tipo_real_de_la_imagen(self):
        self.assertEqual(ci.tipo_imagen(PNG, "image/png"), "image/png")
        self.assertEqual(ci.tipo_imagen(JPG, "image/jpeg"), "image/jpeg")
        self.assertEqual(ci.tipo_imagen(WEBP, "image/webp; q=1"), "image/webp")
        for datos, tipo in ((PNG, "image/jpeg"), (b"<svg onload=alert(1)>" + b" " * 40, "image/png"),
                            (b"<html>" + b" " * 40, "text/html"), (PNG, "application/octet-stream"), (PNG, None),
                            (PNG[:10], "image/png"), (PNG, "image/svg+xml")):
            self.assertIsNone(ci.tipo_imagen(datos, tipo), (datos[:10], tipo))


class ConColector(unittest.TestCase):
    def setUp(self):
        self._tmp = A.dir_temporal()
        self.dir = Path(self._tmp.name)
        (self.dir / "openclaw").mkdir()
        self.reloj = A.reloj_fijo(A.hora(23, 0))
        self.f = A.FuentesFalsas(self.dir / "openclaw")

    def tearDown(self):
        self._tmp.cleanup()

    def colector(self):
        return colector.Colector(self.f, ruta_extras=self.dir / "no.json", log=log_silencioso(), reloj=self.reloj)

    def ciclo(self, c):
        c._prox.clear()
        c.tick()
        self.reloj.avanzar(2.1)
        snap = json.loads(c.json_bytes())
        return snap, {a["id"]: a for a in snap["agentes"]}


class TestComfyEnVivo(ConColector):
    def test_empieza_termina_y_ultima_imagen(self):
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, cola(A.grafo_zimage("vieja"), pid="viejo-1"), "")
        self.f.respuestas[URL_HIST] = (200, A.historial("previo-0", "previa_00001_.png"), "")
        c = self.colector()
        snap, a = self.ciclo(c)
        textos = [e["texto"] for e in snap["eventos"]]
        self.assertFalse([t for t in textos if t.startswith("ComfyUI")], textos)   # lo de antes no es noticia
        id_previa = a["comfyui"]["ultima_imagen"]["id"]
        # Empieza una imagen del Estudio
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, cola(A.grafo_zimage("woman in a straw hat"),
                                                                      pendientes=1, pid="nuevo-2"), "")
        snap, a = self.ciclo(c)
        co = a["comfyui"]
        self.assertEqual((co["estado"], co["estacion"], co["en_cola"]), ("trabajando", "pintura", 2))
        self.assertEqual(co["actividad"], "Pintando: «woman in a straw hat» · 2 en cola")
        self.assertIn("ComfyUI empieza una imagen (Estudio Z-Image)", [e["texto"] for e in snap["eventos"]])
        # Termina: el historial trae una imagen nueva
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, json.dumps({"queue_running": [],
                                                                             "queue_pending": []}).encode(), "")
        self.f.respuestas[URL_HIST] = (200, A.historial("nuevo-2", "playa-ibicenca_00008_.png"), "")
        snap, a = self.ciclo(c)
        eventos = [(e["texto"], e["nivel"]) for e in snap["eventos"]]
        self.assertIn(("ComfyUI terminó una imagen (Estudio Z-Image)", "ok"), eventos)
        u = a["comfyui"]["ultima_imagen"]
        self.assertNotEqual(u["id"], id_previa)
        self.assertEqual(u["pedido_por"], "Estudio Z-Image")
        self.assertEqual(a["comfyui"]["estado"], "esperando")
        self.assertNotIn("prompt", a["comfyui"])
        # Una imagen que falla (un workflow cargado a mano en ComfyUI: prefijo por defecto)
        vacia = self.f.respuestas["http://127.0.0.1:8188/queue"]
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, cola(A.grafo_zimage("x", "ComfyUI"), pid="roto-3"), "")
        snap, a = self.ciclo(c)
        self.assertEqual(a["comfyui"]["pedido_por"], "Desconocido (ComfyUI directo)")
        self.assertIn("ComfyUI empieza una imagen (directo)", [e["texto"] for e in snap["eventos"]])
        self.f.respuestas["http://127.0.0.1:8188/queue"] = vacia
        self.f.respuestas[URL_HIST] = (200, A.historial("roto-3", ok=False, prefijo="ComfyUI"), "")
        snap, a = self.ciclo(c)
        self.assertIn(("ComfyUI falló una imagen (directo)", "error"), [(e["texto"], e["nivel"]) for e in snap["eventos"]])
        self.assertEqual(a["comfyui"]["ultima_imagen"]["id"], u["id"])   # se conserva la última buena
        # ComfyUI se apaga: la última imagen sigue siendo la última (real) que terminó
        self.f.respuestas.pop("http://127.0.0.1:8188/queue")
        self.f.respuestas.pop(URL_HIST)
        self.f.lista = [p for p in self.f.lista if p.pid != 30040]
        _, a = self.ciclo(c)
        self.assertEqual((a["comfyui"]["estado"], a["comfyui"]["ultima_imagen"]["id"]), ("apagado", u["id"]))

    def test_trabajo_sin_imagen_tambien_termina(self):
        """Revisión: un trabajo que acaba bien sin imagen que enseñar (un vídeo .mp4) decía «empieza»
        pero nunca «terminó», y el caballete tiene que seguir con la última imagen de verdad."""
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, cola(A.grafo_zimage("vieja"), pid="viejo-1"), "")
        self.f.respuestas[URL_HIST] = (200, A.historial("previo-0", "previa_00001_.png"), "")
        c = self.colector()
        _, a = self.ciclo(c)
        id_previa = a["comfyui"]["ultima_imagen"]["id"]
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, cola(A.grafo_zimage("olas", "openclaw"), pid="clip-2"), "")
        self.ciclo(c)
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, b'{"queue_running":[],"queue_pending":[]}', "")
        self.f.respuestas[URL_HIST] = (200, A.historial("clip-2", "clip_00001_.mp4", prefijo="openclaw"), "")
        snap, a = self.ciclo(c)
        eventos = [(e["texto"], e["nivel"]) for e in snap["eventos"]]
        self.assertIn(("ComfyUI terminó un trabajo (Fábrica OpenClaw)", "ok"), eventos)
        self.assertFalse([t for t, _ in eventos if "terminó una imagen" in t or "falló" in t], eventos)
        self.assertEqual(a["comfyui"]["ultima_imagen"]["id"], id_previa)

    def test_prompt_hostil_no_rompe_el_json(self):
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, cola(A.grafo_zimage(
            "<img src=x onerror=alert(1)>\u202e\u0000 & \"comillas\" \n\t" + "z" * 5000)), "")
        c = self.colector()
        self.ciclo(c)
        crudo = c.json_bytes()
        self.assertNotIn(b"<", crudo)
        self.assertNotIn(b">", crudo)
        self.assertNotIn(b"&", crudo)
        a = {x["id"]: x for x in json.loads(crudo)["agentes"]}["comfyui"]
        self.assertLessEqual(len(a["prompt"]), 90)
        self.assertLessEqual(len(a["actividad"]), 60)
        self.assertFalse(CONTROL.search(a["prompt"] + a["actividad"]))

    def test_quien_pide_segun_procesos_vivos(self):
        P = A.P
        self.f.lista = [P(1, 0, "python.exe", f"{A.VENV_PY} -I -B {A.FAB}\\crear_video.py --ws autonomo --job v1"),
                        P(5, 0, "pythonw.exe", "pythonw D:\\OneDrive\\Journi.to\\scripts\\guide-imagenes\\"
                                               "sincronizar_imagenes.py")]
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, cola(A.grafo_zimage("escena 1", "openclaw")), "")
        _, a = self.ciclo(self.colector())
        self.assertEqual(a["comfyui"]["pedido_por"], "Fábrica OpenClaw (vídeo)")
        self.assertEqual(a["journi-imagenes"]["estado"], "esperando")
        # Ahora la imagen es de Journi (prefijo del generador local y solo Journi abierto)
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, cola(A.grafo_zimage("ibiza cove", "generador")), "")
        _, a = self.ciclo(self.colector())
        self.assertEqual(a["comfyui"]["pedido_por"], "Journi · imágenes de guías")
        ji = a["journi-imagenes"]
        self.assertEqual((ji["estado"], ji["estacion"], ji["actividad"]),
                         ("trabajando", "pintura", "Ilustrando: «ibiza cove»"))


class TestImagenUltima(ConColector):
    def preparar(self):
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, b'{"queue_running":[],"queue_pending":[]}', "")
        self.f.respuestas[URL_HIST] = (200, A.historial(archivo="a b (1).png", subcarpeta="web"), "")
        c = self.colector()
        self.ciclo(c)
        return c

    def test_cache_por_id_y_url(self):
        c = self.preparar()
        self.f.imagen = (200, PNG, "image/png", "")
        self.assertEqual(c.imagen_ultima(), (PNG, "image/png"))
        self.assertEqual(c.imagen_ultima(), (PNG, "image/png"))
        self.assertEqual(len(self.f.llamadas_imagen), 1)  # la segunda sale de memoria
        url = self.f.llamadas_imagen[0]
        self.assertEqual(url, "http://127.0.0.1:8188/view?filename=a+b+%281%29.png&subfolder=web&type=output")

    def test_tope_de_tamano_tipo_y_reintento(self):
        c = self.preparar()
        for respuesta in ((200, PNG + b"\x00" * colector.MAX_IMAGEN, "image/png", ""),
                          (200, PNG, "image/jpeg", ""), (200, b"<html>" + b"x" * 50, "text/html", ""),
                          (404, b"", None, "http"), (None, b"", None, "timeout")):
            self.f.imagen = respuesta
            c._fallo_img = None
            self.assertIsNone(c.imagen_ultima(), respuesta[2:])
        # tras un fallo no se insiste enseguida con la misma imagen
        self.f.imagen = (200, PNG, "image/png", "")
        n = len(self.f.llamadas_imagen)
        self.assertIsNone(c.imagen_ultima())
        self.assertEqual(len(self.f.llamadas_imagen), n)

    def test_sin_historial_no_hay_imagen(self):
        self.assertIsNone(self.colector().imagen_ultima())
        self.assertEqual(self.f.llamadas_imagen, [])

    def test_http_imagen_real_solo_hacia_view_de_comfyui(self):
        f = colector.Fuentes.__new__(colector.Fuentes)  # sin __init__: solo se prueba la lista blanca de URL
        for url in ("http://evil.com/view", "http://127.0.0.1:8188/prompt", "file:///c:/x.png",
                    "http://127.0.0.1:8189/view?filename=x.png", "http://127.0.0.1:8188@evil.com/view"):
            self.assertEqual(f.http_imagen(url)[3], "url", url)


class ColectorImagen:
    def __init__(self):
        self.respuesta = (PNG, "image/png")
        self.llamadas = 0

    def json_bytes(self):
        return b'{"hora":null,"gpu":null,"agentes":[],"eventos":[]}'

    def imagen_ultima(self):
        self.llamadas += 1
        if isinstance(self.respuesta, Exception):
            raise self.respuesta
        return self.respuesta


class TestRutaImagen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        servidor.log.handlers[:] = [logging.NullHandler()]
        servidor.log.propagate = False
        cls.col = ColectorImagen()
        cls.srv = servidor.crear_servidor(cls.col, puerto=0)
        cls.puerto = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.col.respuesta = (PNG, "image/png")

    def pedir(self, ruta="/api/comfyui/ultima?v=0123456789ab", cabeceras=(), metodo="GET", host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        try:
            c.putrequest(metodo, ruta, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", host or f"127.0.0.1:{self.puerto}")
            for k, v in cabeceras:
                c.putheader(k, v)
            c.endheaders()
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def test_sirve_la_imagen_sin_cache(self):
        for datos, tipo in ((PNG, "image/png"), (JPG, "image/jpeg"), (WEBP, "image/webp")):
            self.col.respuesta = (datos, tipo)
            codigo, cab, cuerpo = self.pedir(cabeceras=[("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Dest", "image")])
            self.assertEqual((codigo, cuerpo, cab["Content-Type"]), (200, datos, tipo))
            self.assertEqual(cab["Cache-Control"], "no-store")
            self.assertEqual(cab["X-Content-Type-Options"], "nosniff")
            self.assertEqual(cab["Cross-Origin-Resource-Policy"], "same-origin")
            self.assertIn("sandbox", cab["Content-Security-Policy"])

    def test_sin_imagen_o_respuesta_rara_404(self):
        for r in (None, (PNG, "text/html"), (PNG, "image/svg+xml"), ("texto", "image/png"),
                  (b"\x00" * (servidor.MAX_IMAGEN + 1), "image/png"), RuntimeError("boom <script>")):
            self.col.respuesta = r
            codigo, cab, cuerpo = self.pedir()
            self.assertEqual(codigo, 404, repr(r)[:40])
            self.assertNotIn(b"boom", cuerpo)
            self.assertTrue(cab["Content-Type"].startswith("text/plain"))

    def test_protecciones_como_el_resto_de_la_api(self):
        n = self.col.llamadas
        for cab in ([("Sec-Fetch-Site", "cross-site")], [("Sec-Fetch-Site", "same-site")], [("Origin", "http://evil.com")],
                    [("Origin", "null")]):
            codigo, _, cuerpo = self.pedir(cabeceras=cab)
            self.assertEqual(codigo, 403, cab)
            self.assertNotEqual(cuerpo[:8], PNG[:8])
        codigo, _, _ = self.pedir(host="evil.com")
        self.assertEqual(codigo, 421)
        codigo, _, _ = self.pedir(host=f"127.0.0.1.nip.io:{self.puerto}")
        self.assertEqual(codigo, 421)
        self.assertEqual(self.col.llamadas, n)  # ni siquiera se llega al colector
        codigo, cab, _ = self.pedir(metodo="POST")
        self.assertEqual((codigo, cab["Allow"]), (405, "GET, HEAD"))
        codigo, cab, cuerpo = self.pedir(metodo="HEAD")
        self.assertEqual((codigo, cuerpo), (200, b""))
        for ruta in ("/api/comfyui/ultima/", "/api/comfyui/ultima/../estado", "/api/comfyui/ultima%2f..%2festado",
                     "/api/comfyui", "/api/comfyui/view?filename=x.png"):
            codigo, _, cuerpo = self.pedir(ruta)
            self.assertIn(codigo, (400, 404), ruta)
            self.assertNotEqual(cuerpo[:8], PNG[:8], ruta)


# --------------------------------------------------------------------------- vídeo
class TestJobDeVideo(unittest.TestCase):
    def setUp(self):
        self._tmp = A.dir_temporal()
        self.base = Path(self._tmp.name)
        self.jobs = self.base / "workspace" / "jobs"
        self.jobs.mkdir(parents=True)
        (self.base / "workspace" / "fuera.json").write_text('{"titulo": "FUERA"}', encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def escribir(self, nombre: str, datos) -> None:
        crudo = datos if isinstance(datos, bytes) else json.dumps(datos, ensure_ascii=False).encode("utf-8")
        (self.jobs / nombre).write_bytes(crudo)

    def test_job_valido_y_resumen(self):
        self.escribir("video-ferralla.json", {"marca": "pr3cise", "titulo": "Ferralla medida como se dibuja",
                                              "idiomas": ["es", "en", "<x>"], "escenas": [{}] * 6})
        r = vi.resumen_job(vi.leer_job(self.jobs, "video-ferralla"), "crear_video")
        self.assertEqual(r, {"marca": "pr3cise", "titulo": "Ferralla medida como se dibuja", "escenas": 6,
                             "idiomas": ["es", "en"]})
        self.escribir("img.json", b"\xef\xbb\xbf" + json.dumps({"prompt": "gato\u202e " + "p" * 500,
                                                                  "aspecto": "9:16", "marca": "MAL"}).encode())
        r = vi.resumen_job(vi.leer_job(self.jobs, "img"), "generar_imagen")
        self.assertEqual((len(r["prompt"]), r["aspecto"], "marca" in r), (90, "9:16", False))
        self.assertFalse(CONTROL.search(r["prompt"]))

    def test_titulo_hostil(self):
        self.escribir("t.json", {"titulo": "\u202e<script>alert(1)</script>\x00\n" + "t" * 300, "escenas": "x",
                                 "idiomas": "es", "marca": "a" * 50})
        r = vi.resumen_job(vi.leer_job(self.jobs, "t"), "crear_video")
        self.assertLessEqual(len(r["titulo"]), 60)
        self.assertFalse(CONTROL.search(r["titulo"]))
        self.assertEqual(set(r), {"titulo"})

    def test_ids_con_traversal_y_archivos_malos(self):
        self.escribir("grande.json", b'{"titulo": "' + b"x" * 70_000 + b'"}')
        self.escribir("roto.json", b"{ no json")
        self.escribir("lista.json", b"[1, 2]")
        self.escribir("latin.json", "{\"titulo\": \"a\u00f1o\"}".encode("latin-1"))
        self.escribir("hondo.json", b"[" * 100_00 + b"]" * 100_00)
        (self.jobs / "carpeta.json").mkdir()
        for job in ("../fuera", "..\\fuera", "..", "a/b", "C:\\x", "CON", "Mayus", "", None, 5, "x" * 41,
                    "grande", "roto", "lista", "latin", "hondo", "carpeta", "no-existe", "fuera\u0000"):
            self.assertIsNone(vi.leer_job(self.jobs, job), repr(job)[:30])
        self.assertEqual(vi.resumen_job(None, "crear_video"), {})

    def test_leer_no_impide_que_el_panel_borre_su_job(self):
        self.escribir("panel-img-20260930233500-1.json", {"prompt": "x"})
        ruta = self.jobs / "panel-img-20260930233500-1.json"
        from openclaw_log import abrir_compartido
        with abrir_compartido(ruta) as f:
            f.read(1)
            os.remove(ruta)   # el panel borra el job mientras lo leemos: no falla
        self.assertFalse(ruta.exists())

    def test_fases(self):
        casos = [(None, 6, 2, "preparando", "preparando"),
                 ([], 6, 2, "imagenes", "imágenes 0/6"),
                 (["en_curso.json", "img_01.png", "img_02.png", "imagenes.json"], 6, 2, "imagenes", "imágenes 2/6"),
                 ([f"img_{i:02d}.png" for i in range(1, 7)], 6, 2, "voces", "voces"),
                 ([f"img_{i:02d}.png" for i in range(1, 7)] + ["voz_es_01.wav", "voz_en_01.wav"], 6, 2, "voces",
                  "voces 2"),
                 ([f"img_{i:02d}.png" for i in range(1, 7)] + ["kb_01.mp4", "kb_02.mp4"], 6, 2, "clips", "clips 2/6"),
                 (["kb_01.mp4", "portada.jpg", "video_es.mp4"], 6, 2, "montaje", "montando 1/2"),
                 (["video.mp4"], 6, None, "montaje", "montando 1/1"),
                 (["_paquete", "video_es.mp4"], 6, 2, "empaquetando", "empaquetando"),
                 (["img_01.png"], None, None, "imagenes", "imágenes 1"),
                 (["img_1.png", "img_01.png.tmp", "IMG_01.PNG", "../img_02.png"], 6, 2, "imagenes", "imágenes 0/6")]
        for nombres, n, s, fase, texto in casos:
            r = vi.fase_trabajo(nombres, n, s)
            self.assertEqual((r["fase"], r["texto"]), (fase, texto), nombres)
            self.assertTrue(r["progreso"] is None or 0 <= r["progreso"] <= 1)

    def test_listar_trabajo(self):
        trabajo = self.base / "trabajo"
        (trabajo / "autonomo-v1").mkdir(parents=True)
        (trabajo / "autonomo-v1" / "img_01.png").write_bytes(b"x")
        self.assertEqual(vi.listar_trabajo(trabajo, "autonomo", "v1"), ["img_01.png"])
        for ws, job in (("autonomo", "../autonomo-v1"), ("intruso", "v1"), ("autonomo", "no-existe")):
            self.assertIsNone(vi.listar_trabajo(trabajo, ws, job))


class TestVideoEnLaInstantanea(ConColector):
    def test_autonomo_creando_video_y_panel_con_imagen_directa(self):
        P = A.P
        self.f.lista = [
            P(26316, 1, "node.exe", f"{A.NODE} {A.OC_JS} gateway --port 18789"),
            P(40, 26316, "python.exe", f"{A.VENV_PY} -I -B {A.FAB}\\crear_video.py --ws autonomo --job video-ferralla"),
            P(50, 1, "pythonw.exe", f"{A.VENV_PY} -I -B {A.FAB}\\panel.py"),
            P(51, 50, "python.exe", f"{A.VENV_PY} -I -B {A.FAB}\\generar_imagen.py --ws asistente --job "
                                    "panel-img-20260930233500-1"),
        ]
        self.f.jobs[("autonomo", "video-ferralla")] = {"marca": "pr3cise", "titulo": "Ferralla medida como se dibuja",
                                                       "idiomas": ["es", "en"], "escenas": [{}] * 6}
        self.f.trabajos[("autonomo", "video-ferralla")] = ["img_01.png", "img_02.png"]
        self.f.jobs[("asistente", "panel-img-20260930233500-1")] = {"prompt": "retrato de un gato naranja",
                                                                    "aspecto": "1:1"}
        c = self.colector()
        _, a = self.ciclo(c)
        au = a["openclaw-autonomo"]
        self.assertEqual((au["estado"], au["estacion"]), ("trabajando", "video"))
        # ≤ 60 caracteres: se recorta el título (entero en video.titulo y en los detalles), nunca la fase
        self.assertEqual(au["actividad"], "Creando vídeo «Ferralla medida como se dibu…» · imágenes 2/6")
        self.assertEqual(au["video"], {"tipo": "video", "titulo": "Ferralla medida como se dibuja", "marca": "pr3cise",
                                       "escenas": 6, "idiomas": ["es", "en"], "fase": "imagenes",
                                       "fase_texto": "imágenes 2/6", "hechas": 2, "total": 6})
        self.assertAlmostEqual(au["progreso"], 0.25)
        self.assertEqual((au["detalles"]["marca"], au["detalles"]["fase"]), ("pr3cise", "imágenes 2/6"))
        pa = a["panel"]
        self.assertEqual((pa["estado"], pa["estacion"], pa["actividad"]),
                         ("trabajando", "pintura", "Imagen directa: «retrato de un gato naranja»"))
        self.assertEqual(pa["video"]["tipo"], "imagen")
        self.assertNotEqual(a["openclaw-asistente"]["estado"], "trabajando")  # el panel no es el Asistente
        # Avanza: montaje
        self.f.trabajos[("autonomo", "video-ferralla")] = ["kb_01.mp4", "portada.jpg", "video_es.mp4"]
        _, a = self.ciclo(c)
        self.assertEqual(a["openclaw-autonomo"]["actividad"],
                         "Creando vídeo «Ferralla medida como se dibu…» · montando 1/2")
        # Título larguísimo: se recorta la cita, no el sufijo
        self.f.jobs[("autonomo", "video-ferralla")]["titulo"] = "T" * 80
        c.videos.clear()
        _, a = self.ciclo(c)
        act = a["openclaw-autonomo"]["actividad"]
        self.assertLessEqual(len(act), 60)
        self.assertTrue(act.endswith("…» · montando 1/2"), act)

    def test_job_ilegible_no_rompe(self):
        P = A.P
        self.f.lista = [P(26316, 1, "node.exe", f"{A.NODE} {A.OC_JS} gateway --port 18789"),
                        P(40, 1, "python.exe", f"{A.VENV_PY} -I -B {A.FAB}\\crear_video.py --ws asistente --job x1")]
        self.f.fallar.add("job")
        _, a = self.ciclo(self.colector())
        # Sin job no hay título, pero se sigue viendo que crea un vídeo (la fase sale de los archivos)
        self.assertEqual(a["openclaw-asistente"]["actividad"], "Creando vídeo · preparando")
        self.assertNotIn("titulo", a["openclaw-asistente"]["video"])

    def test_job_se_lee_una_vez_y_sin_insistir(self):
        """Revisión: el job se leía de disco en CADA vuelta (2 s) mientras no se pudiera leer; y una
        excepción en un job dejaba sin datos a todos los vídeos."""
        P = A.P
        self.f.lista = [P(26316, 1, "node.exe", f"{A.NODE} {A.OC_JS} gateway --port 18789"),
                        P(40, 1, "python.exe", f"{A.VENV_PY} -I -B {A.FAB}\\crear_video.py --ws autonomo --job v1"),
                        P(41, 1, "python.exe", f"{A.VENV_PY} -I -B {A.FAB}\\crear_video.py --ws asistente --job malo")]
        llamadas = []

        def job(ws, job_id):
            llamadas.append(job_id)
            if job_id == "malo":
                raise RuntimeError("job roto")
            return self.f.jobs.get((ws, job_id))
        self.f.job = job
        c = self.colector()
        _, a = self.ciclo(c)
        self.assertEqual(a["openclaw-autonomo"]["actividad"], "Creando vídeo · preparando")
        self.assertEqual(a["openclaw-asistente"]["actividad"], "Creando vídeo · preparando")
        self.f.jobs[("autonomo", "v1")] = {"titulo": "Ya existe", "escenas": [{}] * 3}
        for _ in range(3):
            _, a = self.ciclo(c)
        self.assertEqual(llamadas.count("v1"), 1)          # no se relee en cada vuelta
        self.assertEqual(llamadas.count("malo"), 1)
        for v in c.videos.values():                          # pasados 10 s, sí
            v["t_job"] -= 11
        _, a = self.ciclo(c)
        self.assertEqual(a["openclaw-autonomo"]["actividad"], "Creando vídeo «Ya existe» · preparando")
        self.assertEqual(llamadas.count("v1"), 2)
        _, a = self.ciclo(c)
        self.assertEqual(llamadas.count("v1"), 2)          # leído bien: nunca más en esta ejecución


# --------------------------------------------------------------------------- revisión adversarial
class TestTamanoRealDeLaImagen(unittest.TestCase):
    """Revisión: solo se miraban los primeros bytes; una «bomba» (PNG de 60000×60000 en pocos KB)
    habría colgado el navegador al decodificarla."""

    def test_dimensiones_de_cada_formato(self):
        exif = b"Exif\x00\x00" + b"\xff" * 3000   # segmento grande antes del SOF
        casos = [(png(1152, 2048), (1152, 2048)), (jpg(1024, 1536), (1024, 1536)),
                 (jpg(800, 600, exif), (800, 600)), (webp(1000, 700), (1000, 700)),
                 (webp(4000, 3000, "VP8L"), (4000, 3000)), (webp(8000, 9000, "VP8X"), (8000, 9000))]
        for datos, dims in casos:
            self.assertEqual(ci.dimensiones(datos), dims)
        for raro in (b"", b"\x89PNG\r\n\x1a\n" + b"\x00" * 30, b"\xff\xd8\xff" + b"\x00" * 30,
                     b"\xff\xd8\xff\xd9", b"\xff\xd8\xff\xe0\x00\x01", b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 30,
                     jpg(10, 10)[:25], None, "texto"):
            self.assertIsNone(ci.dimensiones(raro), raro[:12] if raro else raro)

    def test_bombas_y_tamanos_absurdos_rechazados(self):
        for datos, tipo in ((png(60000, 60000), "image/png"), (png(20000, 10), "image/png"),
                            (png(9000, 9000), "image/png"), (png(0, 100), "image/png"),
                            (jpg(16385, 100), "image/jpeg"), (jpg(100, 0), "image/jpeg"),
                            (webp(16384, 16384, "VP8X"), "image/webp"), (b"\x89PNG\r\n\x1a\n" + b"\x00" * 90, "image/png")):
            self.assertIsNone(ci.tipo_imagen(datos, tipo), (ci.dimensiones(datos), tipo))
        self.assertEqual(ci.tipo_imagen(png(4096, 6144), "image/png"), "image/png")   # un reescalado 4x normal

    def test_alias_de_tipo_de_windows(self):
        """mimetypes de Python lee el registro de Windows: puede decir image/x-png o image/pjpeg."""
        self.assertEqual(ci.tipo_imagen(PNG, "image/x-png"), "image/png")
        self.assertEqual(ci.tipo_imagen(JPG, "image/pjpeg"), "image/jpeg")
        self.assertIsNone(ci.tipo_imagen(PNG, "image/pjpeg"))   # el alias no cambia el tipo real

    def test_nombres_de_dispositivo_de_windows(self):
        for nombre, sub in (("con.png", ""), ("NUL.png", ""), ("com1.png", ""), ("lpt9.jpg", ""),
                            ("aux.tar.png", ""), ("x.png", "aux"), ("x.png", "web/CON"), ("x.png", "a\\com3")):
            self.assertIsNone(ci.imagen_valida({"filename": nombre, "subfolder": sub, "type": "output"}), (nombre, sub))
        for nombre, sub in (("console.png", ""), ("com10.png", ""), ("x.png", "conexion"), ("nula.png", "auxiliar")):
            self.assertIsNotNone(ci.imagen_valida({"filename": nombre, "subfolder": sub, "type": "output"}), nombre)

    def test_imagen_ultima_rechaza_una_bomba(self):
        with A.dir_temporal() as tmp:
            (Path(tmp) / "openclaw").mkdir()
            f = A.FuentesFalsas(Path(tmp) / "openclaw")
            f.respuestas["http://127.0.0.1:8188/queue"] = (200, b'{"queue_running":[],"queue_pending":[]}', "")
            f.respuestas[URL_HIST] = (200, A.historial(), "")
            c = colector.Colector(f, ruta_extras=Path(tmp) / "no.json", log=log_silencioso(),
                                  reloj=A.reloj_fijo(A.hora(23, 0)))
            c.tick()
            f.imagen = (200, png(60000, 60000), "image/png", "")
            self.assertIsNone(c.imagen_ultima())


class TestJobsSinColgarse(unittest.TestCase):
    """Revisión: un id de job «com1» o «aux» abría el dispositivo de Windows (1,4 s colgado cada vez);
    un job «solo en la nube» (OneDrive) o un enlace se habría abierto igualmente."""

    def setUp(self):
        self._tmp = A.dir_temporal()
        self.jobs = Path(self._tmp.name) / "jobs"
        self.jobs.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_ids_de_dispositivo_sin_tocar_el_disco(self):
        with mock.patch.object(vi.os, "lstat", side_effect=AssertionError("no debe mirar el disco")), \
                mock.patch.object(vi, "abrir_compartido", side_effect=AssertionError("no debe abrir")):
            for job in ("con", "prn", "aux", "nul", "com1", "com9", "lpt1", "lpt0"):
                t0 = time.monotonic()
                self.assertIsNone(vi.leer_job(self.jobs, job))
                self.assertLess(time.monotonic() - t0, 0.1)
        (self.jobs / "com10.json").write_text('{"titulo": "vale"}', encoding="utf-8")
        self.assertEqual(vi.leer_job(self.jobs, "com10"), {"titulo": "vale"})

    def test_archivos_en_la_nube_o_enlaces_no_se_abren(self):
        (self.jobs / "nube.json").write_text('{"titulo": "x"}', encoding="utf-8")
        for atributo in (0x400, 0x1000, 0x40000, 0x400000):
            falso = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_size=20, st_file_attributes=atributo | 0x20)
            with mock.patch.object(vi.os, "lstat", return_value=falso), \
                    mock.patch.object(vi, "abrir_compartido", side_effect=AssertionError("no debe abrir")):
                self.assertIsNone(vi.leer_job(self.jobs, "nube"), hex(atributo))
        self.assertEqual(vi.leer_job(self.jobs, "nube"), {"titulo": "x"})   # el archivo normal sí


class ServidorCrudo:
    """Servidor TCP de pruebas en 127.0.0.1:<libre>: a cada conexión le aplica `guion(conexión)`."""

    def __init__(self, guion):
        self.guion = guion
        self.peticiones: list[bytes] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.puerto = self.sock.getsockname()[1]
        self.hilo = threading.Thread(target=self._aceptar, daemon=True)
        self.hilo.start()

    def _aceptar(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._atender, args=(conn,), daemon=True).start()

    def _atender(self, conn):
        try:
            conn.settimeout(10)
            crudo = b""
            while b"\r\n\r\n" not in crudo and len(crudo) < 65536:
                t = conn.recv(4096)
                if not t:
                    break
                crudo += t
            self.peticiones.append(crudo)
            self.guion(conn)
        except OSError:
            pass
        finally:
            conn.close()

    def cerrar(self):
        self.sock.close()


class TestDescargaDeLaImagen(unittest.TestCase):
    """Revisión: el plazo de 5 s no era total (urllib: cada recv tenía 5 s y un read(256 KB) espera a
    llenar el búfer, así que un envío gota a gota lo alargaba sin límite)."""

    def servidor(self, guion) -> ServidorCrudo:
        s = ServidorCrudo(guion)
        self.addCleanup(s.cerrar)
        return s

    def test_imagen_normal_y_peticion_limpia(self):
        cuerpo = png(640, 960)
        s = self.servidor(lambda c: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: "
                                               + str(len(cuerpo)).encode() + b"\r\n\r\n" + cuerpo))
        cod, datos, tipo, err = colector.descargar(s.puerto, "/view?filename=x.png&type=output", 2.0, 100_000)
        self.assertEqual((cod, datos, tipo, err), (200, cuerpo, "image/png", ""))
        pet = s.peticiones[0].decode("latin-1")
        self.assertTrue(pet.startswith("GET /view?filename=x.png&type=output HTTP/1.1\r\n"), pet)
        self.assertIn("Accept-Encoding: identity", pet)
        self.assertNotIn("Proxy", pet)

    def test_goteo_del_cuerpo_y_de_las_cabeceras_respeta_el_plazo_total(self):
        def goteo_cuerpo(c):
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: 100000\r\n\r\n")
            for _ in range(400):
                c.sendall(b"x")
                time.sleep(0.02)

        def goteo_cabeceras(c):
            c.sendall(b"HTTP/1.1 200 OK\r\n")
            for _ in range(400):
                c.sendall(b"X-A: b\r\n"[:1])
                time.sleep(0.02)
        for guion in (goteo_cuerpo, goteo_cabeceras):
            s = self.servidor(guion)
            t0 = time.monotonic()
            cod, datos, _, err = colector.descargar(s.puerto, "/view?filename=x.png", 1.0, 1_000_000)
            dur = time.monotonic() - t0
            self.assertEqual((cod, datos, err), (None, b"", "timeout"), guion.__name__)
            self.assertLess(dur, 1.8, guion.__name__)

    def test_demasiado_grande_con_y_sin_content_length(self):
        s = self.servidor(lambda c: (c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\n"
                                               b"Content-Length: 50000000\r\n\r\n"), time.sleep(3)))
        t0 = time.monotonic()
        cod, datos, _, err = colector.descargar(s.puerto, "/view?x=1", 5.0, 100_000)
        self.assertEqual((cod, datos, err), (200, b"", "grande"))
        self.assertLess(time.monotonic() - t0, 1.0)   # ni se espera ni se lee el cuerpo

        def troceado(c):
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nTransfer-Encoding: chunked\r\n\r\n")
            for _ in range(200):
                c.sendall(b"4000\r\n" + b"x" * 0x4000 + b"\r\n")
        s = self.servidor(troceado)
        cod, datos, _, err = colector.descargar(s.puerto, "/view?x=1", 5.0, 100_000)
        self.assertEqual((cod, len(datos), err), (200, 100_001, ""))   # se corta: imagen_ultima la descarta

    def test_sin_redirecciones_ni_compresion(self):
        otro = self.servidor(lambda c: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"))
        s = self.servidor(lambda c: c.sendall(b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:%d/secreto\r\n"
                                              b"Content-Length: 0\r\n\r\n" % otro.puerto))
        cod, datos, _, err = colector.descargar(s.puerto, "/view?x=1", 2.0, 100_000)
        self.assertEqual((cod, datos, err), (302, b"", "http"))
        time.sleep(0.1)
        self.assertEqual(otro.peticiones, [])
        s = self.servidor(lambda c: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Encoding: gzip\r\n"
                                              b"Content-Length: 10\r\n\r\n" + b"\x1f\x8b" + b"\x00" * 8))
        self.assertEqual(colector.descargar(s.puerto, "/view?x=1", 2.0, 100_000)[3], "comprimida")
        s = self.servidor(lambda c: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n" + b"x" * 10))
        self.assertEqual(colector.descargar(s.puerto, "/view?x=1", 2.0, 100_000)[3], "incompleta")

    def test_proxy_del_entorno_no_se_usa(self):
        cuerpo = png()
        s = self.servidor(lambda c: c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: "
                                              + str(len(cuerpo)).encode() + b"\r\n\r\n" + cuerpo))
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}):
            self.assertEqual(colector.descargar(s.puerto, "/view?x=1", 2.0, 100_000)[1], cuerpo)

    def test_lista_blanca_de_la_url(self):
        f = colector.Fuentes.__new__(colector.Fuentes)
        for url in ("http://127.0.0.1:8188/view", "http://127.0.0.1:8188/view?x=1#y",
                    "http://127.0.0.1:8188/view?filename=a b.png", "http://127.0.0.1:8188/view?x=\r\nHost: evil",
                    "http://127.0.0.1:8188/view/../prompt?x=1", "http://127.0.0.1:8188/view?x=é"):
            self.assertEqual(f.http_imagen(url)[3], "url", url)


class TestHerramientasDinamicas(ConColector):
    def test_se_abren_y_se_cierran(self):
        P = A.P
        c = self.colector()
        _, a = self.ciclo(c)
        self.assertNotIn("estudio-zimage", a)
        self.f.lista = self.f.lista + [P(7, 1, "python.exe", "python servidor.py")]
        self.f.puertos = {8191: 7}
        snap, a = self.ciclo(c)
        es = a["estudio-zimage"]
        # la cola típica pinta con prefijo web/…: es del Estudio
        self.assertEqual((es["tipo"], es["estado"], es["estacion"]), ("otro", "trabajando", "pintura"))
        self.assertIn("Se abre Estudio Z-Image", [e["texto"] for e in snap["eventos"]])
        self.f.respuestas["http://127.0.0.1:8188/queue"] = (200, b'{"queue_running":[],"queue_pending":[]}', "")
        _, a = self.ciclo(c)
        self.assertEqual((a["estudio-zimage"]["estado"], a["estudio-zimage"]["estacion"],
                          a["estudio-zimage"]["actividad"]), ("esperando", "descanso", "Abierto en 127.0.0.1:8191"))
        self.f.lista = [p for p in self.f.lista if p.pid != 7]
        snap, a = self.ciclo(c)
        self.assertNotIn("estudio-zimage", a)
        self.assertIn("Se cierra Estudio Z-Image", [e["texto"] for e in snap["eventos"]])

    def test_ids_reservados_en_agentes_json(self):
        ruta = self.dir / "agentes.json"
        ruta.write_text(json.dumps({"agentes": [{"id": i, "nombre": "X", "estacion": "taller", "exe": "a.exe",
                                                 "regex": "x"} for i in colector.IDS_RESERVADOS]}), encoding="utf-8")
        self.assertEqual(colector.cargar_extras(ruta, log_silencioso()), [])


if __name__ == "__main__":
    unittest.main()
