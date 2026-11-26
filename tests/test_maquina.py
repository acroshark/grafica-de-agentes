"""Máquina de estados de los agentes de OpenClaw (Asistente = main, Autónomo = autonomo)."""
from __future__ import annotations

import unittest
from datetime import timedelta

import apoyo as A
import openclaw_log as ocl
import procesos


def ev(linea: str) -> ocl.Evento:
    e = ocl.parsear_linea(linea)
    assert e is not None, linea
    return e


class Base(unittest.TestCase):
    def setUp(self):
        self.m = ocl.MaquinaOpenClaw()
        self.vivos = ocl.Vivos(gateway=True)
        self.feed: list[dict] = []

    def dar(self, *lineas, vivos=True):
        for l in lineas:
            self.feed += self.m.procesar(ev(l), self.vivos if vivos else None)

    def evaluar(self, t):
        self.feed += self.m.evaluar(t, self.vivos)

    def fase(self, ag, t):
        return self.m.fase(ag, t, self.vivos)

    def textos(self):
        return [f["texto"] for f in self.feed]


class TestChat(Base):
    def test_ciclo_completo_de_un_mensaje_del_chat(self):
        t0 = A.hora(15, 3, 47)
        self.dar(A.l_chat_send(t0))
        f = self.fase("main", t0 + timedelta(seconds=5))
        self.assertEqual((f["estado"], f["estacion"], f["actividad"]), ("pensando", "mando", "Preparando el encargo…"))
        self.assertEqual(self.fase("autonomo", t0)["estado"], "dormido")
        self.assertIn("Asistente recibe un mensaje del chat", self.textos())

        # el modelo se carga (bajo demanda) → cargando en el cerebro, con progreso
        t1 = A.hora(15, 4, 9)
        self.dar(A.l_prep(t1), A.l_hito(t1), A.l_mod_arranca(t1))
        self.vivos.modelo_proceso = True
        self.evaluar(t1 + timedelta(seconds=60))
        f = self.fase("main", t1 + timedelta(seconds=60))
        self.assertEqual((f["estado"], f["estacion"]), ("cargando", "cerebro"))
        self.assertTrue(0 < f["progreso"] <= 0.95)

        # listo y respondiendo → pensando en el puesto de mando
        t2 = A.hora(15, 6, 41)
        self.dar(A.l_mod_listo(t2), A.l_modelo_ok(t2))
        self.vivos.modelo_salud, self.vivos.procesando = "listo", True
        self.evaluar(t2 + timedelta(seconds=5))
        f = self.fase("main", t2 + timedelta(seconds=5))
        self.assertEqual((f["estado"], f["estacion"], f["actividad"]), ("pensando", "mando", "Pensando…"))
        self.assertEqual(f["detalles"]["llamadas al modelo"], 1)

        # deja de procesar: a los 20 s sin actividad la ejecución se da por terminada
        self.vivos.procesando = False
        self.evaluar(t2 + timedelta(seconds=15))
        self.assertTrue(self.m.estados["main"].activa)
        self.evaluar(t2 + timedelta(seconds=40))
        f = self.fase("main", t2 + timedelta(seconds=40))
        self.assertEqual((f["estado"], f["estacion"]), ("dormido", "descanso"))
        self.assertIn("Asistente terminó de responder", self.textos())
        self.assertEqual(self.m.estados["main"].resultado, "ok")

    def test_sin_llamada_al_modelo_espera_mas(self):
        t0 = A.hora(15, 0)
        self.dar(A.l_chat_send(t0))
        self.evaluar(t0 + timedelta(seconds=120))  # preparación larga (17-88 s reales)
        self.assertTrue(self.m.estados["main"].activa)
        self.evaluar(t0 + timedelta(seconds=301))
        st = self.m.estados["main"]
        self.assertFalse(st.activa)
        self.assertIsNone(st.resultado)  # no se vio al modelo: no se inventa un «ok»
        self.assertIn("Asistente vuelve a descansar", self.textos())
        self.assertNotIn("Asistente terminó de responder", self.textos())
        self.assertNotIn("último resultado", self.fase("main", t0 + timedelta(seconds=302))["detalles"])

    def test_respuesta_rapida_sin_linea_de_log_la_ve_slots(self):
        t0 = A.hora(23, 6, 42)
        self.dar(A.l_chat_send(t0))
        self.vivos.modelo_proceso, self.vivos.modelo_salud, self.vivos.procesando = True, "listo", True
        self.evaluar(t0 + timedelta(seconds=3))
        self.assertTrue(self.m.estados["main"].modelo_visto)
        self.assertEqual(self.fase("main", t0 + timedelta(seconds=3))["estado"], "pensando")
        self.vivos.procesando = False
        self.evaluar(t0 + timedelta(seconds=12))
        self.assertTrue(self.m.estados["main"].activa)
        self.evaluar(t0 + timedelta(seconds=31))
        self.assertFalse(self.m.estados["main"].activa)
        fin = [f for f in self.feed if f["texto"] == "Asistente terminó de responder"]
        self.assertEqual(fin[0]["t"][11:19], "23:06:45")

    def test_herramienta_tras_hito(self):
        t0 = A.hora(15, 9, 14)
        self.dar(A.l_chat_send(t0), A.l_hito(t0, "tool_execution_started"))
        f = self.fase("main", t0)
        self.assertEqual((f["estado"], f["estacion"], f["actividad"]), ("trabajando", "taller", "Usando una herramienta"))

    def test_hito_de_otro_agente_reatribuye_el_chat(self):
        t0 = A.hora(15, 0)
        self.dar(A.l_chat_send(t0))
        self.assertTrue(self.m.estados["main"].activa)
        self.dar(A.l_hito(t0 + timedelta(seconds=10), clave="agent:autonomo:main"))
        self.assertFalse(self.m.estados["main"].activa)
        self.assertTrue(self.m.estados["autonomo"].activa)
        self.assertEqual(self.m.estados["autonomo"].origen, "chat")

    def test_parada_por_inactividad_del_modelo_termina_el_chat(self):
        t0 = A.hora(14, 42, 33)
        self.dar(A.l_chat_send(t0), A.l_modelo_ok(t0 + timedelta(seconds=60)))
        self.dar(A.l_mod_para(A.hora(14, 52, 23)))
        self.assertFalse(self.m.estados["main"].activa)
        self.assertIn("Modelo apagado por inactividad", self.textos())


class TestBloqueos(Base):
    def test_exec_del_asistente_espera_permiso(self):
        t = A.hora(15, 16, 37)
        self.dar(A.l_chat_send(t - timedelta(minutes=10)), A.l_bloqueo(t))
        f = self.fase("main", t + timedelta(seconds=10))
        self.assertEqual((f["estado"], f["estacion"]), ("esperando", "mando"))
        self.assertEqual(f["actividad"], "Esperando tu permiso para ejecutar")
        self.assertIn("Asistente espera tu permiso para ejecutar un comando", self.textos())
        # sigue bloqueado aunque el modelo se apague por inactividad
        self.dar(A.l_mod_para(t + timedelta(seconds=20)))
        self.assertTrue(self.m.estados["main"].activa)
        # nuevas líneas de bloqueo cada 30 s: un solo aviso por episodio
        antes = len(self.feed)
        self.dar(A.l_bloqueo(t + timedelta(seconds=30)), A.l_bloqueo(t + timedelta(seconds=60)))
        self.assertEqual(len(self.feed), antes)

    def test_exec_del_autonomo_trabaja_en_el_taller(self):
        t = A.hora(10, 0)
        self.dar(A.l_bloqueo(t, clave="agent:autonomo:auto-x-20261001-0930"))
        f = self.fase("autonomo", t + timedelta(seconds=5))
        self.assertEqual((f["estado"], f["estacion"], f["actividad"]), ("trabajando", "taller", "Ejecutando un comando"))

    def test_bloqueo_web_va_a_la_biblioteca(self):
        t = A.hora(10, 0)
        self.dar(A.l_bloqueo(t, clave="agent:autonomo:x", tool="web_fetch"))
        self.assertEqual(self.fase("autonomo", t)["estacion"], "web")

    def test_bloqueo_de_modelo_es_pensar(self):
        t = A.hora(13, 33, 2)
        self.dar(A.l_bloqueo(t, clave="agent:main:prueba-instalacion-1", trabajo="model_call", edad=376))
        self.assertEqual(self.fase("main", t)["estado"], "pensando")

    def test_bloqueo_viejo_no_mantiene_viva_la_ejecucion(self):
        t = A.hora(10, 0)
        self.dar(A.l_bloqueo(t))
        self.evaluar(t + timedelta(seconds=44))
        self.assertTrue(self.m.estados["main"].activa)
        self.evaluar(t + timedelta(seconds=400))
        self.assertFalse(self.m.estados["main"].activa)

    def test_bloqueo_rezagado_tras_el_final_se_ignora(self):
        t = A.hora(11, 46, 12)
        self.dar(A.l_chat_send(t - timedelta(minutes=9), run=A.RUN1), A.l_surface(t, run=A.RUN1))
        self.assertFalse(self.m.estados["main"].activa)
        self.dar(A.l_bloqueo(t + timedelta(seconds=20)))
        self.assertFalse(self.m.estados["main"].activa)


class TestFinales(Base):
    def test_error_final_visible_90_s(self):
        t = A.hora(11, 46, 11)
        self.dar(A.l_chat_send(t - timedelta(minutes=9)), A.l_fin_intento(t - timedelta(seconds=2)))
        self.assertTrue(self.m.estados["main"].activa)  # un intento fallido no es el final
        self.assertIn("Asistente: intento fallido (tiempo agotado)", self.textos())
        self.dar(A.l_surface(t), A.l_lane(t + timedelta(seconds=1)))
        self.assertEqual(self.textos().count("Asistente terminó con error"), 1)
        f = self.fase("main", t + timedelta(seconds=30))
        self.assertEqual((f["estado"], f["estacion"], f["actividad"]), ("error", "descanso", "El último encargo falló"))
        self.assertEqual(self.fase("main", t + timedelta(seconds=200))["estado"], "dormido")

    def test_error_rpc_de_una_ejecucion_cli(self):
        t = A.hora(13, 26, 12)
        self.vivos.cli = {"main": procesos.Cli(1, "main", None)}
        self.evaluar(t)
        self.dar(A.l_agent_ok(t))
        self.assertEqual(self.m.estados["main"].run, A.RUN2)
        self.dar(A.l_rpc_err(t + timedelta(minutes=8)))
        self.assertEqual(self.m.estados["main"].resultado, "error")

    def test_reinicio_del_gateway_interrumpe(self):
        t = A.hora(13, 42, 51)
        self.dar(A.l_chat_send(t - timedelta(minutes=1)), A.l_gw(t, "starting..."))
        self.assertEqual(self.m.estados["main"].resultado, "interrumpida")
        self.assertIn("Arrancando el gateway de OpenClaw", self.textos())

    def test_gateway_apagado(self):
        t = A.hora(10, 0)
        self.dar(A.l_chat_send(t))
        self.vivos.gateway = False
        self.evaluar(t + timedelta(seconds=1))
        f = self.fase("main", t + timedelta(seconds=1))
        self.assertEqual((f["estado"], f["actividad"]), ("apagado", "OpenClaw está apagado"))


class TestProcesosVivos(Base):
    def test_tarea_del_vigilante_con_scripts_de_la_fabrica(self):
        t = A.hora(9, 30)
        self.vivos.cli = {"autonomo": procesos.Cli(30001, "autonomo", "captacion-pr3cise")}
        self.evaluar(t)
        st = self.m.estados["autonomo"]
        self.assertTrue(st.activa)
        self.assertEqual(st.origen, "vigilante")
        self.assertIn("Autónomo empieza una tarea (captacion-pr3cise)", self.textos())
        # la ejecución del CLI no deja sessionKey: se atribuye por proceso
        self.dar(A.l_agent_ok(t + timedelta(seconds=1)), A.l_modelo_ok(t + timedelta(seconds=5)))
        self.assertEqual(st.run, A.RUN2)
        self.assertEqual(st.llamadas, 1)

        casos = [("captacion", "oportunidades", "captacion", "Ejecutando captacion.py · oportunidades"),
                 ("crear_video", None, "video", "Ejecutando crear_video.py"),
                 ("generar_imagen", None, "video", "Ejecutando generar_imagen.py"),
                 ("leer_web", None, "web", "Ejecutando leer_web.py"),
                 ("estado", None, "mando", "Ejecutando estado.py")]
        for i, (script, accion, estacion, texto) in enumerate(casos):
            self.vivos.hijos = {"autonomo": procesos.Hijo(40000 + i, "autonomo", script, accion)}
            self.evaluar(t + timedelta(seconds=10 + i))
            f = self.fase("autonomo", t + timedelta(seconds=10 + i))
            self.assertEqual((f["estado"], f["estacion"], f["actividad"]), ("trabajando", estacion, texto))
        self.vivos.hijos = {}
        self.evaluar(t + timedelta(seconds=30))
        self.assertIn("Autónomo acabó con estado.py", self.textos())
        self.assertTrue(st.activa)

        # termina el CLI
        self.dar(A.l_fin_cli(t + timedelta(minutes=5)))
        self.vivos.cli = {}
        self.evaluar(t + timedelta(minutes=5, seconds=1))
        self.assertFalse(st.activa)
        self.assertEqual(st.resultado, "ok")
        self.assertEqual(self.textos().count("Autónomo terminó el encargo"), 1)

    def test_cli_que_desaparece_sin_linea_de_fin(self):
        t = A.hora(9, 30)
        self.vivos.cli = {"main": procesos.Cli(1, "main", None)}
        self.evaluar(t)
        self.vivos.cli = {}
        self.evaluar(t + timedelta(seconds=2))
        self.assertFalse(self.m.estados["main"].activa)

    def test_el_cli_no_termina_por_inactividad(self):
        t = A.hora(9, 30)
        self.vivos.cli = {"autonomo": procesos.Cli(1, "autonomo", "x")}
        self.evaluar(t)
        self.dar(A.l_modelo_ok(t))
        self.evaluar(t + timedelta(minutes=10))
        self.assertTrue(self.m.estados["autonomo"].activa)

    def test_atribucion_por_hijo_si_no_hay_cli(self):
        t = A.hora(9, 30)
        self.vivos.hijos = {"main": procesos.Hijo(5, "main", "leer_web", None)}
        self.dar(A.l_tool_fallo(t, "ls", "Path escapes sandbox root (x): y"))
        self.assertIn("Asistente: ruta fuera de su zona (ls)", self.textos())


class TestArranque(Base):
    def test_dos_pasadas_atribuyen_preparacion_por_sesion(self):
        lineas = [A.l_prep(A.hora(11, 39, 6), traza="b33de7" + "0" * 26),
                  A.l_mod_arranca(A.hora(11, 39, 7), traza="b33de7" + "0" * 26),
                  A.l_hito(A.hora(15, 4, 9))]
        evs = [ev(l) for l in lineas]
        for e in evs:
            self.m.aprender(e)
        for e in evs:
            self.feed += self.m.procesar(e, None)
        self.assertEqual(self.m.por_sesion.get(A.SES1), "main")
        self.assertEqual(self.m.por_traza.get("b33de7" + "0" * 26), "main")

    def test_ejecucion_vieja_del_log_se_cierra_al_evaluar(self):
        self.dar(A.l_chat_send(A.hora(15, 3, 47)), A.l_modelo_ok(A.hora(15, 6, 41)), vivos=False)
        self.evaluar(A.hora(22, 40))
        self.assertFalse(self.m.estados["main"].activa)
        fin = [f for f in self.feed if f["texto"] == "Asistente terminó de responder"]
        self.assertEqual(fin[0]["t"][11:19], "15:06:41")  # con la hora de la última actividad

    def test_webchat_abierto_y_cerrado(self):
        t = A.hora(22, 25)
        self.dar(A.l_webchat(t, True))
        self.assertTrue(self.m.webchats)
        self.dar(A.l_webchat(t, False))
        self.assertFalse(self.m.webchats)

    def test_carga_tipica_del_modelo(self):
        for ms in (55431, 151805, 33110):
            self.dar(A.l_mod_listo(A.hora(12, 0), listo_ms=ms))
        self.dar(A.l_mod_arranca(A.hora(12, 10)))
        self.assertAlmostEqual(self.m.progreso_carga(A.hora(12, 10, 27)), 0.49, places=2)
        self.assertEqual(self.m.progreso_carga(A.hora(12, 20)), 0.95)


class TestTextos(Base):
    def test_textos_de_herramientas_fallidas(self):
        t = A.hora(13, 48, 20)
        self.dar(A.l_tool_fallo(t), A.l_tool_fallo(t, "rarisima", "boom"))
        self.assertIn("OpenClaw: comando denegado (exec)", self.textos())
        self.assertIn("OpenClaw: falló una herramienta", self.textos())
        self.assertNotIn("rarisima", " ".join(self.textos()))

    def test_cli_que_sigue_vivo_tras_su_linea_de_fin_no_reabre(self):
        t = A.hora(13, 47, 4)
        self.vivos.cli = {"autonomo": procesos.Cli(77, "autonomo", None)}
        self.evaluar(t)
        self.dar(A.l_agent_ok(t), A.l_fin_cli(t + timedelta(minutes=2)))
        self.evaluar(t + timedelta(minutes=2, seconds=1))  # el proceso aún no ha salido
        self.assertFalse(self.m.estados["autonomo"].activa)
        self.vivos.cli = {}
        self.evaluar(t + timedelta(minutes=2, seconds=3))
        self.assertEqual(self.textos().count("Autónomo terminó el encargo"), 1)
        self.assertEqual(self.textos().count("Autónomo empieza una tarea"), 1)

    def test_todo_el_feed_es_corto_y_con_niveles_validos(self):
        t = A.hora(10, 0)
        self.dar(A.l_chat_send(t), A.l_modelo_err(t), A.l_mod_arranca(t), A.l_mod_para(t, "startup-failed"),
                 A.l_bloqueo(t), A.l_fin_intento(t), A.l_surface(t), A.l_webchat(t), A.l_gw(t, "gateway ready"))
        self.assertTrue(self.feed)
        for f in self.feed:
            self.assertEqual(set(f), {"t", "agente", "texto", "nivel"})
            self.assertLessEqual(len(f["texto"]), 80)
            self.assertIn(f["nivel"], ("info", "ok", "aviso", "error"))


if __name__ == "__main__":
    unittest.main()
