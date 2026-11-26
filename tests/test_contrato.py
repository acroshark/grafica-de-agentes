"""Forma de /api/estado según el contrato, firmas de procesos, agentes.json y aislamiento de fuentes."""
from __future__ import annotations

import json
import logging
import re
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import apoyo as A
import colector
import procesos

CLAVES_AGENTE = {"id", "nombre", "tipo", "presente", "estado", "actividad", "estacion", "progreso", "desde",
                 "detalles"}
# Ampliación compatible del contrato: campos OPCIONALES (ComfyUI y vídeos de la fábrica).
CONTROL = re.compile("[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
CLAVES_OPCIONALES = {"en_cola", "prompt", "pedido_por", "ultima_imagen", "video"}
CLAVES_VIDEO = {"tipo", "titulo", "prompt", "marca", "escenas", "idiomas", "aspecto", "fase", "fase_texto", "hechas",
                "total"}
IDS = set(colector.IDS_FIJOS)
PROHIBIDO = ("SECRETO", "<", ">", "alert", "im_start", "script", "onerror", "haz esto", "--message", "--resume",
             "raw_params", "lastAssistant", "OneDrive", "AppData")


def log_silencioso() -> logging.Logger:
    lg = logging.getLogger("pruebas.colector")
    lg.handlers[:] = [logging.NullHandler()]
    lg.propagate = False
    return lg


class ConFuentes(unittest.TestCase):
    def setUp(self):
        self._tmp = A.dir_temporal()
        self.dir = Path(self._tmp.name)
        self.dir_log = self.dir / "openclaw"
        self.dir_log.mkdir()
        self.ahora = A.hora(23, 0)
        self.reloj = A.reloj_fijo(self.ahora)
        self.f = A.FuentesFalsas(self.dir_log)
        self.extras = self.dir / "agentes.json"

    def tearDown(self):
        self._tmp.cleanup()

    def colector(self) -> colector.Colector:
        c = colector.Colector(self.f, ruta_extras=self.extras, log=log_silencioso(), reloj=self.reloj)
        c._fuente("gpu", c._leer_gpu)        # lo hace el hilo lento en producción
        c._fuente("tareas", c._leer_tareas)
        return c

    def ciclos(self, c, n=3, paso=2.1):
        for _ in range(n):
            c._prox.clear()  # que todas las fuentes toquen en cada ciclo
            c.tick()
            self.reloj.avanzar(paso)
        return json.loads(c.json_bytes())

    def validar_contrato(self, crudo: bytes):
        texto = crudo.decode("ascii")  # ensure_ascii: nunca bytes no ASCII
        for p in PROHIBIDO:
            self.assertNotIn(p, texto, p)
        snap = json.loads(texto)
        self.assertEqual(set(snap), {"hora", "gpu", "agentes", "eventos"})
        self.assertIsNotNone(datetime.fromisoformat(snap["hora"]).tzinfo)
        if snap["gpu"] is not None:
            self.assertEqual(set(snap["gpu"]), {"usada_mib", "total_mib", "uso_pct"})
            self.assertTrue(all(isinstance(v, int) for v in snap["gpu"].values()))
        ids = [a["id"] for a in snap["agentes"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(IDS <= set(ids))
        for a in snap["agentes"]:
            self.assertTrue(CLAVES_AGENTE <= set(a) <= CLAVES_AGENTE | CLAVES_OPCIONALES, (a["id"], set(a)))
            self.validar_opcionales(a)
            self.assertTrue(isinstance(a["id"], str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", a["id"]))
            self.assertTrue(isinstance(a["nombre"], str) and 0 < len(a["nombre"]) <= 30)
            self.assertIn(a["tipo"], colector.TIPOS)
            self.assertIsInstance(a["presente"], bool)
            self.assertIn(a["estado"], colector.ESTADOS)
            self.assertTrue(isinstance(a["actividad"], str) and len(a["actividad"]) <= 60)
            self.assertIn(a["estacion"], colector.ESTACIONES)
            self.assertTrue(a["progreso"] is None or (isinstance(a["progreso"], (int, float)) and 0 <= a["progreso"] <= 1))
            self.assertIsNotNone(datetime.fromisoformat(a["desde"]).tzinfo)
            self.assertIsInstance(a["detalles"], dict)
            for k, v in a["detalles"].items():
                self.assertLessEqual(len(k), 24)
                self.assertTrue(isinstance(v, (int, float)) and not isinstance(v, bool) or
                                (isinstance(v, str) and len(v) <= 40), (k, v))
        self.assertLessEqual(len(snap["eventos"]), 60)
        self.assertEqual(len([a for a in snap["agentes"] if "ultima_imagen" in a or "en_cola" in a]) <=
                         1, True)  # solo ComfyUI
        tiempos = [e["t"] for e in snap["eventos"]]
        self.assertEqual(tiempos, sorted(tiempos))
        for e in snap["eventos"]:
            self.assertEqual(set(e), {"t", "agente", "texto", "nivel"})
            self.assertIsNotNone(datetime.fromisoformat(e["t"]).tzinfo)
            self.assertTrue(0 < len(e["texto"]) <= 80)
            self.assertIn(e["nivel"], ("info", "ok", "aviso", "error"))
            self.assertTrue(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", e["agente"]))
        return snap


    def validar_opcionales(self, a: dict):
        if "en_cola" in a:
            self.assertTrue(isinstance(a["en_cola"], int) and a["en_cola"] >= 0)
        for k, n in (("prompt", 90), ("pedido_por", 40)):
            if k in a:
                self.assertTrue(isinstance(a[k], str) and 0 < len(a[k]) <= n, (k, a[k]))
                self.assertFalse(CONTROL.search(a[k]), (k, a[k]))
        if "ultima_imagen" in a:
            u = a["ultima_imagen"]
            self.assertTrue(set(u) <= {"id", "hora", "pedido_por"} and re.fullmatch(r"[0-9a-f]{12}", u["id"]), u)
            self.assertTrue(u["hora"] is None or datetime.fromisoformat(u["hora"]).tzinfo)
        if "video" in a:
            v = a["video"]
            self.assertTrue(set(v) <= CLAVES_VIDEO and v["tipo"] in ("video", "imagen"), v)
            self.assertLessEqual(len(v.get("titulo", "")), 60)
            self.assertLessEqual(len(v.get("prompt", "")), 90)


class TestContrato(ConFuentes):
    def test_forma_y_contenido_con_todo_en_marcha(self):
        hostil = [A.l_cli_salida(A.hora(22, 50), "<script>alert(1)</script> SECRETO"),
                  A.l_tool_fallo(A.hora(22, 51), "exec", "exec denied: allowlist miss <img src=x onerror=alert(1)>"),
                  A.l_bloqueo(A.hora(22, 59, 50), clave="agent:autonomo:auto-captacion-pr3cise-20261001-0930",
                              ultimo='"<|im_start|>SECRETO <script>alert(1)</script>"'),
                  "{ basura no json SECRETO <script>",
                  A.linea("gateway", "gateway ready", t=A.hora(22, 52), extra={"x": "SECRETO" * 20_000})]
        A.escribir_log(self.dir_log, self.ahora.date(), [A.l_gw(A.hora(22, 0), "gateway ready")] + hostil)
        c = self.colector()
        snap = self.validar_contrato(json.dumps(self.ciclos(c), ensure_ascii=True).encode())
        self.validar_contrato(c.json_bytes())
        por_id = {a["id"]: a for a in snap["agentes"]}

        au = por_id["openclaw-autonomo"]
        self.assertEqual((au["estado"], au["estacion"]), ("trabajando", "captacion"))
        self.assertEqual(au["actividad"], "Ejecutando captacion.py · oportunidades")
        self.assertEqual(au["detalles"]["tarea"], "captacion-pr3cise")
        self.assertEqual(au["detalles"]["encargo"], "vigilante")
        self.assertTrue(au["presente"])
        # main tiene un CLI manual (con --message): se ve activo pero sin el mensaje
        self.assertEqual(por_id["openclaw-asistente"]["detalles"]["encargo"], "línea de comandos")

        gw = por_id["openclaw-gateway"]
        self.assertEqual((gw["estado"], gw["detalles"]["PID"], gw["detalles"]["versión"]),
                         ("trabajando", 19728, "2026.9.6"))
        mo = por_id["modelo-openclaw"]
        self.assertEqual((mo["estado"], mo["actividad"], mo["estacion"]),
                         ("trabajando", "Generando texto (42 tokens)", "cerebro"))
        co = por_id["comfyui"]
        self.assertEqual(co["actividad"], "Pintando: «woman in a straw hat on a sunny terrace»")
        self.assertEqual((co["prompt"], co["pedido_por"], co["en_cola"]),
                         ("woman in a straw hat on a sunny terrace", "Estudio Z-Image", 1))
        self.assertEqual(co["detalles"]["pedido por"], "Estudio Z-Image")
        ji = por_id["journi-imagenes"]
        self.assertEqual((ji["presente"], ji["estado"], ji["estacion"]), (True, "esperando", "descanso"))
        ru = por_id["rutina-pr3cise"]
        self.assertEqual((ru["estado"], ru["actividad"], ru["estacion"]), ("trabajando", "Etapa: envío", "captacion"))
        self.assertTrue(0 < ru["progreso"] < 1)
        self.assertEqual(ru["desde"][11:19], "14:30:15")
        self.assertEqual(por_id["llm-8080"]["detalles"]["usado por"], "bots de chat")
        self.assertEqual(por_id["llm-8080"]["estado"], "esperando")
        self.assertEqual(por_id["llm-8082"]["estado"], "apagado")
        self.assertEqual(por_id["bots-chat"]["estado"], "esperando")
        vi = por_id["vigilante"]
        self.assertEqual((vi["estado"], vi["actividad"]), ("trabajando", "Vigilando la tarea captacion-pr3cise"))
        self.assertEqual(vi["detalles"]["PID"], 30060)
        cl = por_id["claude"]
        self.assertEqual((cl["presente"], cl["detalles"]["sesiones"], cl["detalles"]["app"]), (True, 2, "abierta"))
        self.assertEqual(cl["estado"], "trabajando")  # la sesión 30072 consume CPU en las pruebas
        self.assertEqual(por_id["panel"]["estado"], "apagado")
        self.assertEqual(snap["gpu"], {"usada_mib": 6100, "total_mib": 8192, "uso_pct": 87})
        textos = [e["texto"] for e in snap["eventos"]]
        self.assertIn("Autónomo empieza una tarea (captacion-pr3cise)", textos)
        self.assertIn("OpenClaw: comando denegado (exec)", textos)

    def test_todo_apagado(self):
        self.f.lista = []
        self.f.respuestas = {}
        self.f.vigilante = lambda: {"estado": "detenido", "vivo": False, "tarea_actual": None, "ultima_tarea": None,
                                    "pausado": False, "proxima_id": None, "proxima_cuando": None, "existe": False}
        self.f.rutina = lambda hoy: {"log": None, "ultima": None}
        snap = self.validar_contrato(json.dumps(self.ciclos(self.colector()), ensure_ascii=True).encode())
        for a in snap["agentes"]:
            self.assertFalse(CLAVES_OPCIONALES & set(a), a["id"])
            if a["id"] == "rutina-pr3cise":
                self.assertEqual(a["estado"], "dormido")
                self.assertEqual(a["actividad"], "Durmiendo · próxima mañana 14:30")
            else:
                self.assertEqual(a["estado"], "apagado", a["id"])
            self.assertFalse(a["presente"], a["id"])

    def test_desde_se_mantiene_mientras_no_cambia_el_estado(self):
        c = self.colector()
        s1 = {a["id"]: a for a in self.ciclos(c, 1)["agentes"]}
        s2 = {a["id"]: a for a in self.ciclos(c, 3)["agentes"]}
        self.assertEqual(s1["comfyui"]["desde"], s2["comfyui"]["desde"])

    def test_transiciones_generan_eventos(self):
        c = self.colector()
        self.ciclos(c, 1)
        self.f.lista = [p for p in self.f.lista if p.pid != 30040]  # ComfyUI se cierra
        self.f.respuestas.pop("http://127.0.0.1:8188/queue")
        self.f.lista = [p for p in self.f.lista if p.pid != 30073]  # se cierra una sesión de Claude
        snap = self.ciclos(c, 1)
        textos = [e["texto"] for e in snap["eventos"]]
        self.assertIn("ComfyUI se apaga", textos)
        self.assertIn("Se cierra una sesión de Claude", textos)

    def test_estados_del_vigilante(self):
        casos = [({"estado": "detenido", "vivo": False, "existe": False}, "cargando", "Arrancando…"),
                 ({"estado": "detenido", "vivo": False, "existe": True, "latido": "x"}, "error", "No da señales de vida"),
                 ({"estado": "usuario_activo", "vivo": True}, "esperando", "Esperando a que te ausentes"),
                 ({"estado": "gpu_ocupada", "vivo": True}, "esperando", "Esperando VRAM libre"),
                 ({"estado": "config_invalida", "vivo": True}, "error", "Su configuración no es válida"),
                 ({"estado": "esperando", "vivo": True, "pausado": True}, "dormido", "En pausa"),
                 ({"estado": "raro<script>", "vivo": True}, "esperando", "Vigilando")]
        for datos, estado, actividad in casos:
            self.f.vigilante = lambda d=datos: dict(d)
            snap = self.validar_contrato(json.dumps(self.ciclos(self.colector(), 1), ensure_ascii=True).encode())
            vi = [a for a in snap["agentes"] if a["id"] == "vigilante"][0]
            self.assertEqual((vi["estado"], vi["actividad"], vi["estacion"]), (estado, actividad, "puerta"), datos)

    def test_eventos_acotados_a_60(self):
        lineas = [A.l_webchat(A.hora(20, 0, 0) + timedelta(seconds=i), i % 2 == 0) for i in range(200)]
        A.escribir_log(self.dir_log, self.ahora.date(), lineas)
        snap = self.ciclos(self.colector(), 1)
        self.assertEqual(len(snap["eventos"]), 60)


class TestAislamiento(ConFuentes):
    def test_una_fuente_que_falla_solo_afecta_a_sus_agentes(self):
        c = self.colector()
        self.f.respuestas["http://127.0.0.1:8188/queue"] = RuntimeError("boom <script>")
        self.f.fallar.add("vigilante")
        self.f.fallar.add("gpu")
        c._bucle_lento = lambda: None
        c._fuente("gpu", c._leer_gpu)
        snap = self.validar_contrato(json.dumps(self.ciclos(c, 2), ensure_ascii=True).encode())
        por_id = {a["id"]: a for a in snap["agentes"]}
        self.assertEqual(por_id["comfyui"]["estado"], "error")
        self.assertEqual(por_id["comfyui"]["actividad"], "Sin datos (error al leer)")
        self.assertEqual(por_id["vigilante"]["estado"], "error")
        self.assertEqual(por_id["modelo-openclaw"]["estado"], "trabajando")
        self.assertIsNone(snap["gpu"])
        self.assertIn("comfy", c.errores)
        # al recuperarse, vuelve a la normalidad
        self.f.respuestas["http://127.0.0.1:8188/queue"] = A.respuestas_tipicas()["http://127.0.0.1:8188/queue"]
        self.f.fallar.discard("vigilante")
        por_id = {a["id"]: a for a in self.ciclos(c, 1)["agentes"]}
        self.assertEqual(por_id["comfyui"]["estado"], "trabajando")
        self.assertNotIn("comfy", c.errores)

    def test_si_fallan_los_procesos_todo_en_error_pero_sigue_vivo(self):
        self.f.fallar.add("procesos")
        c = self.colector()
        snap = self.validar_contrato(json.dumps(self.ciclos(c, 2), ensure_ascii=True).encode())
        self.assertTrue(all(a["estado"] == "error" for a in snap["agentes"]))
        self.f.fallar.discard("procesos")
        snap = self.ciclos(c, 1)
        self.assertFalse(all(a["estado"] == "error" for a in snap["agentes"]))

    def test_sin_fuentes(self):
        class Rota:
            def __getattr__(self, nombre):
                raise RuntimeError("rota")
        c = colector.Colector(Rota(), ruta_extras=self.extras, log=log_silencioso(), reloj=self.reloj)
        c.tick()
        self.validar_contrato(c.json_bytes())


class TestExtras(ConFuentes):
    def escribir(self, obj):
        self.extras.write_text(json.dumps(obj), encoding="utf-8")

    def test_validacion(self):
        self.escribir({"_ayuda": "x", "agentes": [
            {"id": "sincro", "nombre": "Sincronizador", "tipo": "otro", "estacion": "taller", "exe": "pythonw.exe",
             "regex": r"[\\/]sincronizar_imagenes\.py"},
            {"id": "apagado", "nombre": "X", "estacion": "taller", "exe": "a.exe", "regex": "x", "activo": False},
            {"id": "Mayus", "nombre": "X", "estacion": "taller", "exe": "a.exe", "regex": "x"},
            {"id": "claude", "nombre": "X", "estacion": "taller", "exe": "a.exe", "regex": "x"},
            {"id": "sincro", "nombre": "Repetido", "estacion": "taller", "exe": "a.exe", "regex": "x"},
            {"id": "sin-nombre", "estacion": "taller", "exe": "a.exe", "regex": "x"},
            {"id": "estacion-mala", "nombre": "X", "estacion": "cocina", "exe": "a.exe", "regex": "x"},
            {"id": "exe-malo", "nombre": "X", "estacion": "taller", "exe": "..\\a.bat", "regex": "x"},
            {"id": "regex-mala", "nombre": "X", "estacion": "taller", "exe": "a.exe", "regex": "(("},
            {"id": "tipo-malo", "nombre": "X", "tipo": "openclaw", "estacion": "taller", "exe": "a.exe", "regex": "x"},
            {"id": "activo-raro", "nombre": "X", "estacion": "taller", "exe": "a.exe", "regex": "x", "activo": "sí"},
            "no soy un objeto",
            {"id": "html", "nombre": "<b>Hola</b>\u202e", "estacion": "bots", "exe": "node.exe", "regex": "zzz"},
        ]})
        registros = []

        class Captura(logging.Handler):
            def emit(self, r):
                registros.append(r.getMessage())
        lg = logging.getLogger("pruebas.extras")
        lg.handlers[:] = [Captura()]
        lg.propagate = False
        extras = colector.cargar_extras(self.extras, lg)
        self.assertEqual([e.id for e in extras], ["sincro", "html"])
        self.assertEqual(extras[1].nombre, "<b>Hola</b>")
        self.assertEqual(len([r for r in registros if "ignorada" in r]), 10)

    def test_extra_detectado_en_la_instantanea(self):
        self.escribir({"agentes": [{"id": "sincro", "nombre": "Sincronizador", "tipo": "otro", "estacion": "taller",
                                    "exe": "pythonw.exe", "regex": r"[\\/]sincronizar_imagenes\.py"}]})
        snap = self.validar_contrato(json.dumps(self.ciclos(self.colector(), 1), ensure_ascii=True).encode())
        sincro = [a for a in snap["agentes"] if a["id"] == "sincro"][0]
        self.assertEqual((sincro["tipo"], sincro["estado"], sincro["estacion"], sincro["detalles"]["PID"]),
                         ("otro", "trabajando", "taller", 30080))

    def test_json_roto_o_ausente(self):
        self.extras.write_text("{ no json", encoding="utf-8")
        self.assertEqual(colector.cargar_extras(self.extras, log_silencioso()), [])
        self.assertEqual(colector.cargar_extras(self.dir / "no-existe.json", log_silencioso()), [])
        self.extras.write_text("[" * 50_000 + "]" * 50_000, encoding="utf-8")
        self.assertEqual(colector.cargar_extras(self.extras, log_silencioso()), [])

    def test_el_agentes_ejemplo_json_es_valido(self):
        ruta = A.APP / "agentes.ejemplo.json"
        obj = json.loads(ruta.read_text(encoding="utf-8"))
        self.assertIn("_ayuda", obj)
        self.assertTrue(all(e.get("activo") is False for e in obj["agentes"]))
        for e in obj["agentes"]:  # los ejemplos serían válidos si se activaran
            e["activo"] = True
        self.extras.write_text(json.dumps(obj), encoding="utf-8")
        self.assertEqual(len(colector.cargar_extras(self.extras, log_silencioso())), len(obj["agentes"]))


class TestFirmasDeProcesos(unittest.TestCase):
    def test_clasificacion_tipica(self):
        c = procesos.clasificar(A.procesos_tipicos())
        self.assertEqual(c.gateway, [19728])
        self.assertEqual([(x.pid, x.agente, x.tarea) for x in c.cli], [(30001, "autonomo", "captacion-pr3cise"),
                                                                        (30002, "main", None)])
        self.assertEqual([(h.pid, h.agente, h.script, h.accion) for h in c.hijos],
                         [(30011, "autonomo", "captacion", "oportunidades")])
        self.assertEqual(c.llama_openclaw().pid, 30020)
        self.assertTrue(c.llama_puerto(8080).de_bots)
        self.assertIsNone(c.llama_puerto(8082))
        self.assertEqual(c.bots, [30030])
        self.assertEqual(c.comfy, [30040])
        self.assertEqual(c.rutina, [30050])
        self.assertEqual(c.vigilante, [30060])
        self.assertEqual(c.claude_code, [30072, 30073])
        self.assertEqual(c.claude_app, [30070])

    def test_variantes(self):
        P = A.P
        casos = [
            (P(1, 0, "node.exe", f'"{A.NODE}" "{A.OC_MJS}" gateway run'), "gateway"),
            (P(2, 0, "node.exe", f"{A.NODE} {A.OC_JS} gateway"), "gateway"),
            (P(3, 0, "node.exe", f"{A.NODE} {A.OC_JS} gateways"), None),
            (P(4, 0, "node.exe", f"{A.NODE} {A.OC_JS} agent --agent=main --json"), "cli"),
            (P(5, 0, "node.exe", "node sqlite-readonly-location.worker.js"), None),
            (P(6, 0, "node.exe", "node C:\\bots\\worker.js"), "bots"),
            (P(7, 0, "python.exe", f"{A.VENV_PY} {A.FAB}\\leer_web.py --ws=asistente --job x"), "hijo"),
            (P(8, 0, "python.exe", f"{A.VENV_PY} {A.FAB}\\otro.py --ws asistente"), None),
            (P(9, 0, "python.exe", f"{A.VENV_PY} {A.FAB}\\crear_video.py --ws intruso"), None),
            (P(10, 0, "pythonw.exe", f"{A.VENV_PY} {A.FAB}\\panel.py"), "panel"),
            (P(11, 0, "python.exe", "python puente.py"), "puente"),
            (P(12, 0, "llama-server.exe", "llama-server --port=8082 -m x"), "llama8082"),
            (P(13, 0, "llama-server.exe", 'llama-server --alias "qwen3.5-9b" --port 8084'), "llama_oc"),
            (P(14, 0, "claude.exe", '"C:\\Program Files\\WindowsApps\\Claude_1_x64__a\\app\\Claude.exe" --type=gpu'),
             None),
            (P(15, 0, "node.exe", None), None),
            (P(16, 0, "python.exe", "python.exe x" + " " * 100_000 + "rutina_diaria.py"), None),
        ]
        for proc, esperado in casos:
            c = procesos.clasificar([proc])
            encontrado = ("gateway" if c.gateway else "cli" if c.cli else "bots" if c.bots else "hijo" if c.hijos
                          else "panel" if c.panel else "puente" if c.puente
                          else "llama_oc" if c.llama_openclaw() else "llama8082" if c.llama_puerto(8082)
                          else "claude" if (c.claude_app or c.claude_code) else None)
            self.assertEqual(encontrado, esperado, proc.linea and proc.linea[:80])

    def test_bot_de_trading(self):
        P = A.P
        lanzador = P(40, 1, "python.exe", "D:\\BotFundamental-runtime\\venv\\Scripts\\python.exe -X utf8 -m bot")
        hijo = P(41, 40, "python.exe", '"C:\\Python311\\python.exe" -X utf8 -m bot')
        self.assertEqual(procesos.clasificar([lanzador, hijo]).trading, [40])
        # «-m bot» a secas no basta: hace falta la ruta de su venv o ser dueño del puerto 8765
        self.assertEqual(procesos.clasificar([hijo]).trading, [])
        self.assertEqual(procesos.clasificar([hijo], puertos={8765: 41}).trading, [41])
        self.assertEqual(procesos.clasificar([P(42, 1, "python.exe", "python -m bots")]).trading, [])
        propio = P(43, 41, "llama-server.exe", "llama-server.exe -m q.gguf --alias qwen-trading --port 8094")
        self.assertTrue(procesos.clasificar([propio]).llama_puerto(8094).de_trading)


class TestBotDeTrading(ConFuentes):
    """Bot de trading: /health (solo números) → agente en la Sala de trading y quién usa el 8082."""

    def setUp(self):
        super().setUp()
        P = A.P
        self.f.lista = [
            P(40, 1, "python.exe", "D:\\BotFundamental-runtime\\venv\\Scripts\\python.exe -X utf8 -m bot"),
            P(41, 40, "python.exe", '"C:\\Python311\\python.exe" -X utf8 -m bot'),
            P(50, 1, "llama-server.exe", "llama-server.exe -m Qwen3.5-9B-Q4_K_M.gguf --port 8082"),
        ]
        self.f.respuestas.update({
            "http://127.0.0.1:8082/health": (200, b'{"status":"ok"}', ""),
            "http://127.0.0.1:8082/slots": (200, b'[{"id":0,"is_processing":false}]', ""),
        })
        self.salud(queue=120, done=192)

    def salud(self, queue: int, done: int, cod: int = 200) -> None:
        cuerpo = {"phase": 2, "sources": [{"id": "fed", "name": "SECRETO <script>", "ok": True},
                                          {"id": "ecb", "ok": False}],
                  "market": {"ok": {"prices": True, "flow": True}, "err": {"prices": ""}},
                  "feeds": {"totals": {"feeds": 5732, "ok": 5613, "failing": 119, "items_last_hour": 13909,
                                       "relevant_last_hour": 1754},
                            "regions": [{"name": "SECRETO <script>alert(1)</script>"}]},
                  "local_ai": {"queue": queue, "done": done}, "clients": 1}
        self.f.respuestas["http://127.0.0.1:8765/health"] = (cod, json.dumps(cuerpo).encode(), "")

    def agentes(self, c, n=1) -> dict:
        snap = self.validar_contrato(json.dumps(self.ciclos(c, n), ensure_ascii=True).encode())
        return {a["id"]: a for a in snap["agentes"]}

    def test_clasificando_con_el_8082_compartido(self):
        c = self.colector()
        self.agentes(c)
        self.salud(queue=118, done=195)       # ha clasificado tres noticias desde la lectura anterior
        a = self.agentes(c)
        t, ll = a["bot-trading"], a["llm-8082"]
        self.assertEqual((t["estado"], t["estacion"], t["presente"]), ("trabajando", "trading", True))
        self.assertEqual(t["actividad"], "Clasificando noticias con la IA (8082) · 118 en cola")
        self.assertEqual(t["detalles"]["IA local"], "compartida (8082)")
        self.assertEqual(t["detalles"]["feeds"], "5.613 ok · 119 fallan")
        self.assertEqual(t["detalles"]["fuentes directas"], "1/2 responden")
        self.assertEqual(t["detalles"]["PID"], 40)
        self.assertEqual(ll["detalles"]["usado por"], "bot de trading (compartido)")
        self.assertIn("aviso", ll["detalles"])   # sin rutina en marcha y el 8082 sigue encendido

    def test_cola_parada_sin_ia_y_vigilando(self):
        self.f.lista = self.f.lista[:2]           # sin ningún llama-server encendido
        c = self.colector()
        t = self.agentes(c, 2)["bot-trading"]
        self.assertEqual((t["estado"], t["actividad"]), ("esperando", "120 noticias sin IA local libre"))
        self.assertEqual(t["detalles"]["IA local"], "ninguna encendida")
        self.salud(queue=0, done=192)
        t = self.agentes(c)["bot-trading"]
        self.assertEqual((t["estado"], t["actividad"]), ("esperando", "Vigilando 5.732 fuentes · 13.909 noticias/h"))

    def test_8082_generando_con_cola_cuenta_como_clasificando(self):
        self.f.respuestas["http://127.0.0.1:8082/slots"] = (200, b'[{"id":0,"is_processing":true,'
                                                                 b'"next_token":[{"n_decoded":40}]}]', "")
        t = self.agentes(self.colector(), 2)["bot-trading"]
        self.assertEqual(t["estado"], "trabajando")

    def test_8082_de_la_rutina_no_se_atribuye_al_bot(self):
        self.f.lista.append(A.P(60, 1, "python.exe", "python.exe rutina_diaria.py --real"))
        self.f.respuestas["http://127.0.0.1:8082/slots"] = (200, b'[{"id":0,"is_processing":true}]', "")
        a = self.agentes(self.colector(), 2)
        self.assertEqual(a["bot-trading"]["estado"], "esperando")
        self.assertEqual(a["llm-8082"]["detalles"]["usado por"], "rutina de Pr3cise")
        self.assertNotIn("aviso", a["llm-8082"]["detalles"])

    def test_sin_web_arrancando_y_despues_error(self):
        self.f.respuestas["http://127.0.0.1:8765/health"] = (None, b"", "conexion")
        c = self.colector()
        t = self.agentes(c)["bot-trading"]
        self.assertEqual(t["estado"], "cargando")
        c._trading_visto = (40, c._trading_visto[1] - colector.TRADING_ARRANQUE_S - 1)
        t = self.agentes(c)["bot-trading"]
        self.assertEqual((t["estado"], t["actividad"]), ("error", "No responde en 127.0.0.1:8765"))

    def test_apagado_y_eventos(self):
        c = self.colector()
        self.agentes(c)
        self.f.lista = self.f.lista[2:]
        a = self.agentes(c)
        t = a["bot-trading"]
        self.assertEqual((t["estado"], t["presente"]), ("apagado", False))
        self.assertNotIn("PID", t["detalles"])
        snap = json.loads(c.json_bytes())
        self.assertIn("Bot de trading se apaga", [e["texto"] for e in snap["eventos"]])

    def test_servidor_propio(self):
        self.f.lista.append(A.P(70, 41, "llama-server.exe", "llama-server.exe -m q.gguf --alias qwen-trading "
                                                            "--port 8094"))
        t = self.agentes(self.colector(), 2)["bot-trading"]
        self.assertEqual(t["detalles"]["IA local"], "propia (8094)")


if __name__ == "__main__":
    unittest.main()
