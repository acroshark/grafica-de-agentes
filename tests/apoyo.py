"""Apoyo para los tests: líneas de log con el formato REAL de OpenClaw y fuentes falsas."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True  # ni en tests\ ni en fabrica\lib (solo lectura), aunque falte -B

import json  # noqa: E402
import tempfile  # noqa: E402
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

# Desfase local DEL DÍA de las pruebas (30-09-2026), no el de hoy: si no, con el cambio de hora las
# horas del log (con su desfase) y su conversión a hora local no coinciden.
TZ = datetime(2026, 9, 30, 12).astimezone().tzinfo
DIR_TMP = APP / "datos"  # los tests nunca escriben fuera de la carpeta de la app

RUN1 = "4aa1356a-8fec-4812-b1a6-39382bdc710e"
RUN2 = "a3ca73aa-1f56-4e0c-91b6-d1988c0b1d86"
SES1 = "3ad04de9-3e77-4458-a086-2e896f92477a"
TRAZA1 = "c44203bace725d0c0b4f955074311479"
TRAZA2 = "a6a0bff9e2e0282bbc058d1bd39ef9c7"


def dir_temporal() -> tempfile.TemporaryDirectory:
    DIR_TMP.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix="pruebas-", dir=DIR_TMP)


def hora(h: int, m: int, s: int = 0, ms: int = 0, dia: date | None = None) -> datetime:
    d = dia or date(2026, 9, 30)
    return datetime(d.year, d.month, d.day, h, m, s, ms * 1000, tzinfo=TZ)


def _meta(nivel: str, t: datetime) -> dict:
    ids = {"TRACE": 1, "DEBUG": 2, "INFO": 3, "WARN": 4, "ERROR": 5, "FATAL": 6}
    return {"runtime": "node", "runtimeVersion": "24.21.0", "hostname": "DESKTOP-PRUEBA", "name": "openclaw",
            "parentNames": ["openclaw"], "date": t.astimezone().isoformat(), "logLevelId": ids.get(nivel, 3),
            "logLevelName": nivel}


def linea(sub: str | None, a1, a2=None, *, t: datetime, nivel: str = "INFO", traza: str | None = None,
          extra: dict | None = None) -> str:
    """Una línea JSON como las que escribe el gateway (tslog): "0" = cabecera de subsistema."""
    o: dict = {}
    if sub is not None:
        o["0"] = json.dumps({"subsystem": sub}, separators=(",", ":"))
        o["1"] = a1
        if a2 is not None:
            o["2"] = a2
    else:
        o["0"] = a1
    o["_meta"] = _meta(nivel, t)
    o["time"] = t.isoformat(timespec="milliseconds")
    o["hostname"] = "DESKTOP-PRUEBA"
    o["message"] = a1 if isinstance(a1, str) else (a2 or "")
    if traza:
        o.update({"traceId": traza, "spanId": "e3a1b2c3d4e5f607", "traceFlags": "01"})
    if extra:
        o.update(extra)
    return json.dumps(o, ensure_ascii=False)


# ------------------------------------------------------------------ líneas reales (formato del 30-09-2026)

def l_chat_send(t, run=RUN1, traza=TRAZA1):
    return linea("gateway/ws", f"⇄ res ✓ chat.send 216ms runId={run} conn=69f33493…a30d id=122:7092d3a0…5aca",
                 t=t, traza=traza)


def l_agent_ok(t, run=RUN2, traza=TRAZA2):
    return linea("gateway/ws", f"⇄ res ✓ agent 436ms runId={run} conn=3a686f46…2b0a id=2:4d24c2f0-9…aa33",
                 t=t, traza=traza)


def l_prep(t, run=RUN1, ses=SES1, traza=TRAZA1):
    return linea("agent/embedded", f"[trace:embedded-run] prep stages: runId={run} sessionId={ses} phase=stream-ready "
                 "pid=19728 threadId=0 isMainThread=true totalMs=17165 stages=workspace:12ms", t=t, nivel="WARN",
                 traza=traza)


def l_hito(t, hito="model_call_started", run=RUN1, ses=SES1, clave="agent:main:main", traza=TRAZA1):
    obj = {"runId": run, "sessionId": ses, "sessionKey": clave, "milestone": hito, "totalMs": 17509, "spans": []}
    msg = f"agent turn milestone runId={run} sessionId={ses} sessionKey={clave} milestone={hito} totalMs=17509"
    return linea("auto-reply/agent-turn-timing", obj, msg, t=t, nivel="WARN", traza=traza,
                 extra={"session_id": ses})


def l_mod_arranca(t, traza=TRAZA1):
    return linea("provider-local-service",
                 "starting llama-cpp local service: D:\\OneDrive\\herramientas\\IA local LLM\\llama\\llama-server.exe",
                 t=t, traza=traza)


def l_mod_listo(t, listo_ms=151805, traza=TRAZA1):
    return linea("provider-local-service", f"llama-cpp local service ready: pid=8204 spawnMs=470 readyMs={listo_ms}",
                 t=t, traza=traza)


def l_mod_para(t, razon="idle", traza=TRAZA1):
    return linea("provider-local-service", f"stopping local model service: reason={razon}", t=t, traza=traza)


def l_mod_sale(t, traza=TRAZA1):
    return linea("provider-local-service", "llama-cpp local service exited: code=1", t=t, traza=traza)


def l_modelo_ok(t, traza=TRAZA1):
    return linea("provider-transport-fetch", "[model-fetch] response provider=llama-cpp api=openai-completions "
                 "model=qwen3.5-9b status=200 elapsedMs=2065 dispatcher=reused contentType=text/event-stream",
                 t=t, traza=traza)


def l_modelo_err(t, traza=TRAZA1):
    return linea("provider-transport-fetch", "[model-fetch] error provider=llama-cpp api=openai-completions "
                 "model=qwen3.5-9b elapsedMs=184927 name=Error code=undefined causeName=undefined", t=t,
                 nivel="WARN", traza=traza)


def l_bloqueo(t, clave="agent:main:main", trabajo="tool_call", tool="exec", edad=748, ultimo="<REDACTADO>"):
    progreso = f"tool:{tool}:started" if trabajo == "tool_call" else "model_call:started"
    herr = f" activeTool={tool} activeToolCallId=call_8f2a activeToolAge=122s" if trabajo == "tool_call" else ""
    msg = (f"stalled session: sessionId={SES1} sessionKey={clave} state=processing age={edad}s queueDepth=0 "
           f"reason=blocked_tool_call classification=blocked_tool_call activeWorkKind={trabajo} "
           f"lastProgress={progreso} lastProgressAge=122s{herr} lastAssistant={ultimo} recovery=none")
    return linea("diagnostic", msg, t=t, nivel="WARN")


def l_tool_fallo(t, tool="exec", detalle="exec denied: allowlist miss", traza=TRAZA2, nivel="ERROR"):
    return linea(None, f"[tools] {tool} failed: {detalle} raw_params={{\"command\":{{\"omitted\":true}}}}", t=t,
                 nivel=nivel, traza=traza)


def l_fin_intento(t, run=RUN1, traza=TRAZA1):
    obj = {"event": "embedded_run_agent_end", "runId": run, "isError": True, "error": "LLM request timed out",
           "failoverReason": "timeout"}
    return linea("agent/embedded", obj, "embedded run agent end", t=t, nivel="WARN", traza=traza)


def l_surface(t, run=RUN1, traza=TRAZA1):
    obj = {"event": "embedded_run_failover_decision", "runId": run, "decision": "surface_error",
           "failoverReason": "timeout"}
    return linea("agent/embedded", obj, "embedded run failover decision", t=t, nivel="WARN", traza=traza)


def l_lane(t, clave="agent:main:main"):
    return linea("diagnostic", {"errorName": "FailoverError"},
                 f"lane task error: lane=session:{clave} durationMs=539103 error=\"FailoverError: LLM request timed out\"",
                 t=t, nivel="ERROR")


def l_fin_cli(t, run=RUN2, razon="stop", traza=TRAZA2):
    return linea("agents/agent-command", f"[agent] run {run} ended with stopReason={razon}", t=t, traza=traza)


def l_rpc_err(t, run=RUN2, traza=TRAZA2):
    return linea("gateway/ws", "⇄ res ✗ agent errorCode=UNAVAILABLE errorMessage=LLM request failed: network "
                 f"connection error. runId={run} conn=aaff78af…f190 id=2:8719", t=t, traza=traza)


def l_gw(t, texto):
    return linea("gateway", texto, t=t)


def l_webchat(t, abierto=True):
    conn = "1633f2ce-0a1b-4c2d-8e3f-a4b5c6d7e8f9"
    if abierto:
        return linea("gateway/ws", f"webchat connected conn={conn} remote=127.0.0.1 client=openclaw-control-ui "
                     "webchat v2026.9.6", t=t)
    return linea("gateway/ws", {"cause": "close"}, f"webchat disconnected code=1001 reason=n/a conn={conn}", t=t)


def l_cli_salida(t, texto, nivel="INFO"):
    """Salida del CLI (respuesta del modelo): la cabecera "0" es texto libre."""
    return linea(None, texto, t=t, nivel=nivel)


# ------------------------------------------------------------------ procesos y fuentes falsas

@dataclass
class P:
    pid: int
    ppid: int
    nombre: str
    linea: str | None


NODE = r"D:\OpenClaw-runtime\node\node.exe"
OC_JS = r"D:\OpenClaw-runtime\node\node_modules\openclaw\dist\index.js"
OC_MJS = r"D:\OpenClaw-runtime\node\node_modules\openclaw\openclaw.mjs"
VENV_PY = r"D:\OpenClaw-runtime\venv\Scripts\python.exe"
FAB = r"D:\OneDrive\herramientas\OpenClaw\fabrica"


def procesos_tipicos() -> list[P]:
    return [
        P(26316, 23080, "node.exe", f"{NODE}  --max-old-space-size=8124 {OC_JS} gateway --port 18789 --task-supervisor "),
        P(19728, 17244, "node.exe", f"{NODE}  --max-old-space-size=8124 {OC_JS} gateway --port 18789 "
                                    "--task-supervisor-child=132723962"),
        P(23416, 19728, "node.exe", f"{NODE} {OC_JS.replace('index.js', 'infra')}\\sqlite-readonly-location.worker.js "
                                    "--openclaw-sqlite-readonly-child session"),
        P(30001, 1, "node.exe", f'"{NODE}" "{OC_MJS}" agent --agent autonomo --session-key '
                                'auto-captacion-pr3cise-20261001-0930 --message-file "D:\\x\\tareas\\c.md" --json'),
        P(30002, 1, "node.exe", f'"{NODE}" "{OC_MJS}" agent --agent main --message "<script>alert(1)</script> '
                                'SECRETO haz esto"'),
        P(30010, 19728, "powershell.exe", None),
        P(30011, 30010, "python.exe", f'"{VENV_PY}" -I -B {FAB}\\captacion.py --ws autonomo --accion oportunidades'),
        P(30012, 30011, "python.exe", f'C:\\Python311\\python.exe -I -B {FAB}\\captacion.py --ws autonomo '
                                      '--accion oportunidades'),
        P(30020, 19728, "llama-server.exe", 'D:\\OneDrive\\herramientas\\IA local LLM\\llama\\llama-server.exe '
                                            '-m qwen.gguf --alias qwen3.5-9b --port 8084 -np 1'),
        P(30030, 1, "node.exe", "node  worker.js"),
        P(30031, 30030, "llama-server.exe", "llama-server.exe -m x.gguf --port 8080"),
        P(30040, 1, "python.exe", '"D:\\ComfyUI_windows_portable\\python_embeded\\python.exe" -s ComfyUI\\main.py '
                                  '--windows-standalone-build --disable-auto-launch'),
        P(30050, 1, "python.exe", 'python.exe "D:\\OneDrive\\proyectos\\rutina\\rutina_diaria.py" --real'),
        P(30060, 1, "pythonw.exe", f'"D:\\OpenClaw-runtime\\venv\\Scripts\\pythonw.exe" -I -B {FAB}\\vigilante.py'),
        P(30061, 30060, "pythonw.exe", f'C:\\Python311\\pythonw.exe -I -B {FAB}\\vigilante.py'),
        P(30070, 1, "claude.exe", '"C:\\Program Files\\WindowsApps\\Claude_2.9939.2.0_x64__pzs8sxrjxfjjc\\app\\Claude.exe" '),
        P(30071, 30070, "claude.exe", '"C:\\Program Files\\WindowsApps\\Claude_2.9939.2.0_x64__pzs8sxrjxfjjc\\app\\'
                                      'Claude.exe" --type=renderer --user-data-dir="C:\\x"'),
        P(30072, 30070, "claude.exe", "C:\\Users\\u\\AppData\\Roaming\\Claude\\claude-code\\2.1.281\\claude.exe "
                                      "--output-format stream-json --resume=SECRETO"),
        P(30073, 30070, "claude.exe", "C:\\Users\\u\\AppData\\Roaming\\Claude\\claude-code\\2.1.281\\claude.exe "
                                      "--output-format stream-json"),
        P(30080, 1, "pythonw.exe", '"C:\\Python311\\pythonw.exe" "D:\\OneDrive\\Journi.to\\scripts\\sincronizar_imagenes.py"'),
    ]


class FuentesFalsas:
    """Implementa la interfaz de colector.Fuentes sin tocar el sistema."""

    def __init__(self, dir_log: Path, procesos: list[P] | None = None, http: dict | None = None) -> None:
        self.dir_log = dir_log
        self.lista = procesos if procesos is not None else procesos_tipicos()
        self.respuestas = http if http is not None else respuestas_tipicas()
        self.fallar: set[str] = set()
        self.cpu = {}
        self.llamadas_http: list[str] = []
        self.puertos: dict[int, int] = {}
        self.jobs: dict[tuple, dict] = {}          # (ws, id) → job
        self.trabajos: dict[tuple, list] = {}      # (ws, id) → nombres de la carpeta de trabajo
        self.imagen: tuple = (None, b"", None, "rechazada")   # respuesta de http_imagen
        self.llamadas_imagen: list[str] = []

    def _quizas_falla(self, nombre: str) -> None:
        if nombre in self.fallar:
            raise RuntimeError(f"fallo simulado en {nombre} <script>")

    def procesos(self, exes):
        self._quizas_falla("procesos")
        return [p for p in self.lista if p.nombre.lower() in {e.lower() for e in exes}]

    def todos(self):
        return [P(p.pid, p.ppid, p.nombre, None) for p in self.lista]

    def http(self, url, timeout=1.5, max_bytes=2_000_000):
        self.llamadas_http.append(url)
        self._quizas_falla("http")
        for prefijo, resp in self.respuestas.items():
            if url.startswith(prefijo):
                if isinstance(resp, Exception):
                    raise resp
                return resp
        return None, b"", "rechazada"

    def puertos_pid(self):
        self._quizas_falla("puertos")
        return dict(self.puertos)

    def http_imagen(self, url, timeout=5.0, max_bytes=12_000_000):
        self.llamadas_imagen.append(url)
        self._quizas_falla("imagen")
        return self.imagen

    def job(self, ws, job_id):
        self._quizas_falla("job")
        return self.jobs.get((ws, job_id))

    def trabajo(self, ws, job_id):
        return self.trabajos.get((ws, job_id))

    def cpu_ms(self, pid):
        self.cpu[pid] = self.cpu.get(pid, 0.0) + (400.0 if pid == 30072 else 0.0)
        return self.cpu[pid]

    def gpu(self):
        self._quizas_falla("gpu")
        return {"usada_mib": 6100, "total_mib": 8192, "uso_pct": 87}

    def vigilante(self):
        self._quizas_falla("vigilante")
        return {"estado": "trabajando", "vivo": True, "latido": "2026-09-30T23:00:00+02:00",
                "tarea_actual": "captacion-pr3cise", "ultima_tarea": {"id": "video-pr3cise", "resultado": "ok",
                                                                      "fin": "2026-09-30T20:00:00+02:00"},
                "pausado": False, "proxima_id": "video-pr3cise", "proxima_cuando": None, "existe": True}

    def rutina(self, hoy):
        self._quizas_falla("rutina")
        return {"log": hoy.isoformat(), "ejecuciones": 1,
                "ultima": {"inicio": "14:30:15", "fin": None, "modo": "REAL", "tipo": "completa",
                           "resultado": "sin_terminar", "fallidas": [], "minutos": None, "ultima_etapa": "envio"}}

    def tarea(self, nombre):
        if "diaria" in nombre:
            return {"estado": "listo", "ultima": "2026-09-30T14:30:01", "codigo": 2, "resultado": "fallos_no_criticos",
                    "proxima": "2026-10-01T14:30:00"}
        if "tarde" in nombre:
            return {"estado": "listo", "proxima": "2026-10-01T19:00:00"}
        return {"estado": "en_ejecucion"}

    def dir_log_openclaw(self):
        return self.dir_log


def respuestas_tipicas() -> dict:
    slots_8084 = json.dumps([{"id": 0, "is_processing": True, "prompt": "SECRETO <|im_start|>system <script>",
                              "params": {"temperature": 0.7}, "next_token": [{"n_decoded": 42, "has_next_token": True}]}])
    slots_8080 = json.dumps([{"id": 0, "is_processing": False, "next_token": [{"n_decoded": 0}]}])
    cola = json.dumps({"queue_running": [[1, "abc", grafo_zimage("woman in a straw hat on a sunny terrace"),
                                          {"client_id": "x"}, ["9"]]], "queue_pending": []})
    return {
        "http://127.0.0.1:18789/healthz": (200, b'{"ok":true,"status":"live"}', ""),
        "http://127.0.0.1:18789/readyz": (200, b'{"ready":true,"failing":[]}', ""),
        "http://127.0.0.1:18789/startupz": (200, b'{"ok":true,"status":"started","version":"2026.9.6",'
                                                 b'"uptimeMs":32449168}', ""),
        "http://127.0.0.1:8084/health": (200, b'{"status":"ok"}', ""),
        "http://127.0.0.1:8084/slots": (200, slots_8084.encode(), ""),
        "http://127.0.0.1:8080/health": (200, b'{"status":"ok"}', ""),
        "http://127.0.0.1:8080/slots": (200, slots_8080.encode(), ""),
        "http://127.0.0.1:8188/queue": (200, cola.encode(), ""),
    }


def grafo_zimage(texto: str, prefijo: str = "web/playa-ibicenca", negativo: str | None = None) -> dict:
    """Grafo API como el de la fábrica / el Estudio (Z-Image): CLIPTextEncode → KSampler.positive."""
    g = {
        "28": {"class_type": "UNETLoader", "inputs": {"unet_name": "z.safetensors", "weight_dtype": "default"}},
        "30": {"class_type": "CLIPLoader", "inputs": {"clip_name": "q.safetensors", "type": "lumina2"}},
        "27": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["30", 0], "text": texto}},
        "33": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["27", 0]}},
        "13": {"class_type": "EmptySD3LatentImage", "inputs": {"width": 1152, "height": 2048, "batch_size": 1}},
        "3": {"class_type": "KSampler", "inputs": {"model": ["28", 0], "positive": ["27", 0], "negative": ["33", 0],
                                                    "latent_image": ["13", 0], "seed": 1, "steps": 9, "cfg": 1}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["29", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": prefijo}},
    }
    if negativo is not None:
        g["34"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": ["30", 0], "text": negativo}}
        g["3"]["inputs"]["negative"] = ["34", 0]
    return g


def historial(prompt_id: str = "11111111-2222-3333-4444-555555555555", archivo: str = "playa-ibicenca_00007_.png",
              subcarpeta: str = "web", tipo: str = "output", ok: bool = True, ts: int = 1790800000000,
              prefijo: str = "web/playa-ibicenca") -> bytes:
    """GET /history?max_items=1 con una entrada terminada (formato de ComfyUI 0.27)."""
    evento = "execution_success" if ok else "execution_error"
    entrada = {"prompt": [5, prompt_id, grafo_zimage("SECRETO del historial", prefijo), {}, ["9"]],
               "outputs": {"9": {"images": [{"filename": archivo, "subfolder": subcarpeta, "type": tipo}]}} if ok else {},
               "status": {"status_str": "success" if ok else "error", "completed": ok,
                          "messages": [["execution_start", {"prompt_id": prompt_id, "timestamp": ts - 9000}],
                                       [evento, {"prompt_id": prompt_id, "timestamp": ts}]]},
               "meta": {}}
    return json.dumps({prompt_id: entrada}).encode()


def escribir_log(directorio: Path, dia: date, lineas: list[str], modo: str = "w") -> Path:
    ruta = directorio / f"openclaw-{dia.isoformat()}.log"
    with open(ruta, modo + "b") as f:
        for l in lineas:
            f.write(l.encode("utf-8") + b"\n")
    return ruta


def reloj_fijo(dt: datetime):
    estado = {"t": dt}

    def reloj():
        return estado["t"]

    def avanzar(segundos: float):
        estado["t"] = estado["t"] + timedelta(seconds=segundos)
    reloj.avanzar = avanzar
    return reloj
