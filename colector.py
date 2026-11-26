"""Colector de la Gráfica de agentes: hilos en segundo plano que mantienen una instantánea
(/api/estado) de todos los agentes y servicios del PC.

SOLO LECTURA: lista procesos (API de Windows, sistema.py), consulta GET a servicios locales (gateway de
OpenClaw, llama-server, ComfyUI) y lee el log de OpenClaw. Si la variable GRAFICA_FABRICA apunta a la
biblioteca de la fábrica de OpenClaw (opcional, no incluida en el repositorio), lee además vigilante.json,
el log de la rutina de Pr3cise y las tareas programadas (schtasks /query). Nunca escribe fuera de la
carpeta de la app, nunca hace POST, nunca arranca ni para nada.

ComfyUI: además de la cola, qué está pintando (extracto del prompt), quién lo pidió (según los procesos
vivos) y la última imagen terminada (/history, GET). /api/comfyui/ultima la sirve desde memoria.
Vídeos de la fábrica: título, marca y fase del job en curso (lectura del job y de los NOMBRES de su
carpeta de trabajo; nada más).

Cada fuente está aislada: si falla, solo se marcan en "error" los agentes que dependen de ella.
Hilos: «colector» (log de OpenClaw y procesos, instantánea cada 1 s), «colector-modelo» (llama-server
8084, 1 s), «colector-servicios» (gateway, 8080/8082, ComfyUI, vigilante, rutina) y «colector-lento»
(GPU cada 5 s, tareas programadas cada 5 min): un servicio que tarda no congela a los demás.
"""
from __future__ import annotations

import sys

# fabrica\lib es de SOLO LECTURA: importarla nunca debe crear __pycache__ allí (aunque falte -B).
sys.dont_write_bytecode = True

import ctypes  # noqa: E402
import ctypes.wintypes as wt
import json
import logging
import os
import re
import statistics
import subprocess
import threading
import time
import http.client
import socket
import urllib.parse
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))
# Biblioteca de la fábrica de OpenClaw: OPCIONAL y no incluida. Si la variable de entorno GRAFICA_FABRICA
# apunta a su carpeta (la que contiene lib\), de ella salen el vigilante, la rutina y las tareas programadas.
_RUTA_FABRICA = os.environ.get("GRAFICA_FABRICA", "").strip()
FABRICA = Path(_RUTA_FABRICA) if _RUTA_FABRICA else None
if FABRICA is not None and str(FABRICA) not in sys.path:
    sys.path.insert(1, str(FABRICA))

import comfy_info as ci  # noqa: E402
import openclaw_log as ocl  # noqa: E402
import procesos  # noqa: E402
import saneo  # noqa: E402
import sistema  # noqa: E402
import video_info as vi  # noqa: E402

pr3cise = vigilancia = None
ERROR_LIB = None if FABRICA is not None else "sin_configurar"
if FABRICA is not None:
    try:  # librería de la fábrica (solo lectura; importarla no escribe nada)
        from lib import pr3cise, vigilancia  # noqa: E402
    except Exception as e:  # noqa: BLE001 - la app sigue viva: solo faltan el vigilante y la rutina
        pr3cise = vigilancia = None
        ERROR_LIB = type(e).__name__

ESTADOS = ("apagado", "dormido", "esperando", "pensando", "trabajando", "cargando", "error")
ESTACIONES = ("mando", "video", "captacion", "web", "taller", "cerebro", "pintura", "bots", "claude", "puerta",
              "descanso", "trading")
TIPOS = ("openclaw", "gateway", "modelo", "comfyui", "rutina", "bots", "vigilante", "panel", "claude", "otro")
IDS_FIJOS = ("openclaw-asistente", "openclaw-autonomo", "openclaw-gateway", "modelo-openclaw", "vigilante", "panel",
             "comfyui", "rutina-pr3cise", "llm-8082", "llm-8080", "bots-chat", "claude", "journi-imagenes",
             "bot-trading")
# Herramientas de imágenes que solo aparecen mientras están abiertas.
IDS_DINAMICOS = ("estudio-zimage", "panel-workflows", "generador-local")
IDS_RESERVADOS = IDS_FIJOS + IDS_DINAMICOS
MAX_EVENTOS = 60
MAX_IMAGEN = 12_000_000        # /api/comfyui/ultima: como mucho 12 MB
TIMEOUT_IMAGEN = 5.0
R_ID_IMAGEN = re.compile(r"[0-9a-f]{12}")
FASES_VIDEO = ("preparando", "imagenes", "voces", "clips", "montaje", "empaquetando")

URL_GW = "http://127.0.0.1:18789"
URL_COMFY = "http://127.0.0.1:8188"
# Bot de trading fundamental: web y /health en 8765 (solo GET). Su IA local: servidor propio en 8094 (alias
# qwen-trading) o, sin VRAM para él, el llama-server de otro (8082, 8080 u 8084) mientras está libre.
URL_TRADING = "http://127.0.0.1:8765"
PUERTO_IA_TRADING = 8094
PUERTOS_IA_COMPARTIDA = (8082, 8080, 8084)
TRADING_ARRANQUE_S = 90        # sin /health durante este tiempo se ve «arrancando»; después, error
TRADING_RECIENTE_S = 60        # clasificó algo hace menos de esto → sigue «trabajando» (va a ~1 noticia/18 s)
TAREAS_WIN =(("diaria", r"\Pr3cise - Rutina diaria"), ("tarde", r"\Pr3cise - Rutina tarde"),
              ("gateway", "OpenClaw Gateway"))
# Etapas de la rutina: id que escribe en su registro → texto que se muestra (las demás no se nombran).
NOMBRES_ETAPA = {
    "llm": "arrancar la IA", "bandeja": "revisar la bandeja", "eventos": "eventos", "senales": "buscar señales",
    "limpiar": "limpiar datos", "enriquecer": "enriquecer", "puntuar": "puntuar", "envio": "envío",
    "triaje": "triaje de respuestas", "resumen": "resumen", "llm_parar": "parar la IA", "registro": "registro",
}
ETAPAS_TARDE = ("llm", "bandeja", "eventos", "envio", "triaje", "resumen", "llm_parar", "registro")
ESTADOS_VIGILANTE = {
    "iniciando": ("cargando", "Arrancando…"),
    "esperando": ("esperando", "Vigilando"),
    "trabajando": ("trabajando", "Vigilando una tarea"),
    "iniciando_gateway": ("cargando", "Arrancando el gateway de OpenClaw"),
    "pausado": ("dormido", "En pausa"),
    "desactivado": ("dormido", "Modo autónomo desactivado"),
    "usuario_activo": ("esperando", "Esperando a que te ausentes"),
    "otro_llm": ("esperando", "Otro modelo ocupa la GPU"),
    "comfyui_ocupado": ("esperando", "ComfyUI está ocupado"),
    "gpu_ocupada": ("esperando", "Esperando VRAM libre"),
    "sin_tareas": ("dormido", "Sin tareas activas"),
    "config_invalida": ("error", "Su configuración no es válida"),
    "error": ("error", "Ha tenido un error"),
    "rutina_pr3cise": ("esperando", "Esperando a la rutina de Pr3cise"),
}
ESTADOS_TAREA = {"listo": "lista", "en_ejecucion": "en marcha", "deshabilitada": "deshabilitada",
                 "en_cola": "en cola"}
_MARCA = "\x01"  # sustituye a un grupo interno que ya lleva cuantificador
_R_CUANT = re.compile(r"[+*]|\{\d*,\d*\}|\x01")
_R_REPITE = re.compile(r"[+*]|\{\d*,\d*\}")


def regex_peligrosa(patron: str) -> bool:
    """¿Grupo con cuantificador dentro que a su vez se repite? ((a+)+, ((\\w*))*, (x|y+){2,}...).
    Con una línea de comandos larga provoca retroceso catastrófico y congelaría el colector
    (el módulo re no tiene tiempo límite). Heurística conservadora."""
    s = re.sub(r"\\.", "e", patron.replace(_MARCA, "e"))  # escapes → un átomo
    s = re.sub(r"\[\]?[^\]]*\]", "c", s)      # clases de caracteres → un átomo
    for _ in range(100):
        m = re.search(r"\(([^()]*)\)", s)     # grupo más interno
        if not m:
            return False
        tiene = bool(_R_CUANT.search(m.group(1)))
        if tiene and _R_REPITE.match(s, m.end()):
            return True
        s = s[:m.start()] + (_MARCA if tiene else "g") + s[m.end():]
    return True


R_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
R_VERSION = re.compile(r"[0-9][0-9A-Za-z.+-]{0,19}")
R_EXE = re.compile(r"[A-Za-z0-9 _.()-]{1,60}\.exe", re.I)

CREATE_NO_WINDOW = 0x08000000


# --------------------------------------------------------------------------- agentes extra

@dataclass
class Extra:
    id: str
    nombre: str
    estacion: str
    exe: str
    regex: re.Pattern


def cargar_extras(ruta: Path, log: logging.Logger) -> list[Extra]:
    """agentes.json → lista de Extra válidos. Las entradas no válidas se saltan con una línea de log."""
    try:
        if not ruta.is_file():
            return []
        if ruta.stat().st_size > 256_000:
            log.warning("agentes.json: demasiado grande, se ignora")
            return []
        with ruta.open("r", encoding="utf-8-sig") as f:
            obj = json.load(f)
    except (OSError, ValueError, RecursionError) as e:
        log.warning("agentes.json: no se puede leer (%s), se ignora", type(e).__name__)
        return []
    lista = obj.get("agentes") if isinstance(obj, dict) else None
    if not isinstance(lista, list):
        log.warning("agentes.json: falta la lista \"agentes\"")
        return []
    res: list[Extra] = []
    vistos: set[str] = set(IDS_RESERVADOS)
    for i, e in enumerate(lista[:40]):
        def mal(motivo: str) -> None:
            log.warning("agentes.json: entrada %d ignorada (%s)", i, motivo)
        if not isinstance(e, dict):
            mal("no es un objeto")
            continue
        if e.get("activo", True) is False:
            continue
        if e.get("activo", True) is not True:
            mal("activo debe ser true o false")
            continue
        id_ = saneo.ident(e.get("id"), R_ID)
        if id_ is None:
            mal("id inválido: minúsculas, números y guiones, hasta 40")
            continue
        if id_ in vistos:
            mal(f"id repetido o reservado: {id_}")
            continue
        nombre = saneo.limpiar(e.get("nombre"), 24)
        if not nombre:
            mal("falta el nombre")
            continue
        if e.get("tipo", "otro") != "otro":
            mal("tipo debe ser \"otro\"")
            continue
        estacion = e.get("estacion")
        if estacion not in ESTACIONES:
            mal("estacion desconocida")
            continue
        exe = e.get("exe")
        if not (isinstance(exe, str) and R_EXE.fullmatch(exe)):
            mal("exe inválido (p. ej. \"python.exe\")")
            continue
        patron = e.get("regex")
        if not isinstance(patron, str) or not 1 <= len(patron) <= 300:
            mal("regex vacía o demasiado larga")
            continue
        if regex_peligrosa(patron):
            mal("regex con cuantificadores anidados (p. ej. (a+)+): podría colgar el colector")
            continue
        try:
            rx = re.compile(patron, re.IGNORECASE)
        except re.error:
            mal("regex no compila")
            continue
        vistos.add(id_)
        res.append(Extra(id_, nombre, estacion, exe.lower(), rx))
    return res


# --------------------------------------------------------------------------- fuentes reales

class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", wt.DWORD), ("hi", wt.DWORD)]


def descargar(puerto: int, ruta_query: str, timeout: float, max_bytes: int, host: str = "127.0.0.1", *,
              aceptar: str = "image/png, image/jpeg, image/webp", solo_200: bool = True) -> tuple:
    """GET http://host:puerto<ruta_query> → (código, bytes, Content-Type, error) con plazo TOTAL `timeout`.

    - http.client a pelo: sin proxy (no mira HTTP_PROXY) y sin seguir redirecciones (un 3xx es un error).
    - Un vigilante cierra el socket al cumplirse el plazo: ni un servidor que manda las cabeceras o el
      cuerpo gota a gota alarga la espera (cada recv tiene además su propio tiempo límite).
    - Solo cuerpo sin comprimir (Accept-Encoding: identity) y como mucho max_bytes: si Content-Length
      ya dice más no se lee nada; si no lo dice, se corta al pasar de max_bytes (se devuelven max_bytes+1).
    - Con solo_200=False también se lee el cuerpo de las demás respuestas (p. ej. un 503 con JSON).
    """
    limite = time.monotonic() + timeout
    conn = http.client.HTTPConnection(host, puerto, timeout=max(0.1, timeout))
    cortado = threading.Event()

    def cortar() -> None:
        cortado.set()
        s = conn.sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    vigia = threading.Timer(timeout, cortar)
    vigia.daemon = True
    vigia.start()
    try:
        conn.connect()
        sock = conn.sock

        def plazo() -> None:
            quedan = limite - time.monotonic()
            if quedan <= 0 or cortado.is_set():
                raise TimeoutError
            sock.settimeout(quedan)
        plazo()
        conn.request("GET", ruta_query, headers={"Accept": aceptar, "Accept-Encoding": "identity",
                                                 "Connection": "close"})
        plazo()
        r = conn.getresponse()
        tipo = r.getheader("Content-Type")
        if r.status != 200 and solo_200:
            return r.status, b"", tipo, "http"
        if (r.getheader("Content-Encoding") or "identity").strip().lower() != "identity":
            return r.status, b"", tipo, "comprimida"
        largo = (r.getheader("Content-Length") or "").strip()
        if largo and not re.fullmatch(r"[0-9]{1,15}", largo):
            return r.status, b"", tipo, "largo"
        if largo and int(largo) > max_bytes:
            return r.status, b"", tipo, "grande"
        trozos, total = [], 0
        while total <= max_bytes:
            plazo()
            t = r.read1(min(262_144, max_bytes + 1 - total))
            if not t:
                break
            trozos.append(t)
            total += len(t)
        if cortado.is_set():
            raise TimeoutError
        if largo and total < int(largo):
            return None, b"", tipo, "incompleta"
        return r.status, b"".join(trozos), tipo, ""
    except TimeoutError:
        return None, b"", None, "timeout"
    except (http.client.HTTPException, OSError, ValueError):
        return None, b"", None, "timeout" if cortado.is_set() else "otro"
    finally:
        vigia.cancel()
        conn.close()


class Fuentes:
    """Acceso de SOLO LECTURA al sistema. Los tests la sustituyen por una falsa.

    Procesos, puertos, CPU, GPU y servicios HTTP locales salen de la biblioteca estándar (sistema.py);
    el vigilante, la rutina y las tareas programadas, solo de la biblioteca de la fábrica (opcional)."""

    def __init__(self) -> None:
        if not sistema.DISPONIBLE:
            raise RuntimeError("la Gráfica de agentes solo funciona en Windows")
        self.rutas_vig = vigilancia.Rutas() if vigilancia is not None else None
        self.cfg_pr3 = pr3cise.Config() if pr3cise is not None else None
        self._rutina_clave = None
        self._rutina_res = None
        self._lineas: dict[tuple, str] = {}
        self._todos: tuple[float, list] = (-1e9, [])
        self._puertos: tuple[float, dict] = (-1e9, {})
        self._iphlp = None
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        self._k32.OpenProcess.restype = wt.HANDLE
        self._k32.CloseHandle.argtypes = [wt.HANDLE]
        self._k32.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(_FILETIME)] * 4
        self._k32.GetProcessTimes.restype = wt.BOOL

    def procesos(self, exes: set[str]) -> list:
        """Procesos de esos exe con su línea de comandos, de UNA sola instantánea del sistema (que
        todos() reaprovecha). La línea de comandos de un proceso no cambia: se guarda por
        (pid, ppid, exe) mientras siga vivo, así no se vuelve a abrir cada proceso cada 2 s."""
        filtro = {e.lower() for e in exes}
        todos = sistema.listar_procesos()  # sin líneas de comandos: rápido
        self._todos = (time.monotonic(), todos)
        res, vistas = [], {}
        for p in todos:
            nombre = (p.nombre or "").lower()
            if nombre not in filtro:
                continue
            clave = (p.pid, p.ppid, nombre)
            linea = self._lineas.get(clave)
            if linea is None:
                linea = sistema.linea_comandos(p.pid)
            if linea is not None:
                vistas[clave] = linea
            res.append(sistema.Proceso(p.pid, p.ppid, p.nombre, linea))
        self._lineas = vistas
        return res

    def todos(self) -> list:
        t, lista = self._todos
        if time.monotonic() - t < 1.0:
            return lista
        return sistema.listar_procesos()

    def http(self, url: str, timeout: float = 1.5, max_bytes: int = 2_000_000) -> tuple:
        """GET a un servicio LOCAL (http://127.0.0.1:puerto/…) → (código, cuerpo, error), con el cuerpo
        también en las respuestas que no son 200 (un 503 con JSON). Sin proxy ni redirecciones y con un
        plazo TOTAL de `timeout` s. Si nadie escucha en ese puerto ni se intenta: en Windows, conectar a
        un puerto cerrado de 127.0.0.1 tarda ~2 s."""
        partes = urllib.parse.urlsplit(url)
        try:
            puerto = partes.port
        except ValueError:
            puerto = None
        if (not puerto or partes.scheme != "http" or partes.netloc != f"127.0.0.1:{puerto}" or partes.fragment
                or re.search(r"[\x00-\x20\x7f-\uffff]", url)):
            return None, b"", "url"
        try:
            if puerto not in self.puertos_pid():
                return None, b"", "rechazada"
        except OSError:
            pass
        ruta = (partes.path or "/") + (f"?{partes.query}" if partes.query else "")
        cod, cuerpo, _, err = descargar(puerto, ruta, timeout, max_bytes, aceptar="application/json",
                                        solo_200=False)
        return cod, cuerpo, err

    def puertos_pid(self) -> dict[int, int]:
        """{puerto TCP IPv4 en escucha: PID dueño} (GetExtendedTcpTable, TCP_TABLE_OWNER_PID_LISTENER)."""
        t, previo = self._puertos
        if time.monotonic() - t < 1.0:
            return previo
        res: dict[int, int] = {}
        if self._iphlp is None:
            self._iphlp = ctypes.WinDLL("iphlpapi")
        iphlp = self._iphlp
        tam = wt.DWORD(0)
        iphlp.GetExtendedTcpTable(None, ctypes.byref(tam), False, 2, 3, 0)
        for _ in range(3):
            buf = ctypes.create_string_buffer(tam.value + 4096)
            tam = wt.DWORD(len(buf))
            ret = iphlp.GetExtendedTcpTable(buf, ctypes.byref(tam), False, 2, 3, 0)
            if ret == 0:
                break
            if ret != 122:  # ERROR_INSUFFICIENT_BUFFER
                raise OSError(ret, "GetExtendedTcpTable")
        else:
            raise OSError(122, "GetExtendedTcpTable")
        n = int.from_bytes(buf.raw[0:4], "little")
        for i in range(min(n, 20_000)):
            base = 4 + i * 24  # MIB_TCPROW_OWNER_PID: estado, ip, puerto, ip remota, puerto remoto, pid
            crudo = int.from_bytes(buf.raw[base + 8: base + 12], "little") & 0xFFFF
            puerto = ((crudo & 0xFF) << 8) | (crudo >> 8)
            res.setdefault(puerto, int.from_bytes(buf.raw[base + 20: base + 24], "little"))
        self._puertos = (time.monotonic(), res)
        return res

    def http_imagen(self, url: str, timeout: float = TIMEOUT_IMAGEN, max_bytes: int = MAX_IMAGEN) -> tuple:
        """GET de una imagen de ComfyUI → (código, bytes (≤ max_bytes+1), Content-Type, error).
        Solo http://127.0.0.1:8188/view?…; sin proxy ni redirecciones y con un plazo TOTAL de `timeout` s."""
        partes = urllib.parse.urlsplit(url)
        if (partes.scheme != "http" or partes.netloc != "127.0.0.1:8188" or partes.path != "/view"
                or not partes.query or partes.fragment or re.search(r"[\x00-\x20\x7f-￿]", url)):
            return None, b"", None, "url"
        try:
            if 8188 not in self.puertos_pid():
                return None, b"", None, "rechazada"
        except OSError:
            pass
        return descargar(8188, f"{partes.path}?{partes.query}", timeout, max_bytes)

    def job(self, ws: str, job_id: str) -> dict | None:
        if ws not in vi.WORKSPACES:
            return None
        return vi.leer_job(vi.WORKSPACES[ws] / "jobs", job_id)

    def trabajo(self, ws: str, job_id: str) -> list[str] | None:
        return vi.listar_trabajo(vi.DIR_TRABAJO, ws, job_id)

    def cpu_ms(self, pid: int) -> float | None:
        h = self._k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            c, e, k, u = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            if not self._k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return None
            return (((k.hi << 32) | k.lo) + ((u.hi << 32) | u.lo)) / 10_000
        finally:
            self._k32.CloseHandle(h)

    def gpu(self) -> dict | None:
        programas = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files"
        candidatos = [sistema.system32() / "nvidia-smi.exe",
                      Path(programas) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe"]
        exe = next((str(p) for p in candidatos if p.is_file()), None)
        if exe is None:
            return None
        r = subprocess.run([exe, "--query-gpu=memory.used,memory.total,utilization.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10,
                           creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL, env=sistema.env_limpio(),
                           cwd=str(sistema.system32()))
        if r.returncode != 0 or not r.stdout.strip():
            return None
        partes = [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")]
        if len(partes) < 3:
            return None

        def num(x: str) -> int | None:
            return int(x) if re.fullmatch(r"\d{1,7}", x) else None
        usada, total, uso = num(partes[0]), num(partes[1]), num(partes[2])
        if usada is None or total is None:
            return None
        return {"usada_mib": usada, "total_mib": total, "uso_pct": min(100, uso) if uso is not None else 0}

    def vigilante(self) -> dict:
        if vigilancia is None:
            return {"existe": False}  # sin la fábrica: «Apagado (no instalado)»
        r = dict(vigilancia.resumen_vigilante(self.rutas_vig))
        d = vigilancia.leer_estado_vigilante(self.rutas_vig)
        prox = d.get("proxima") if isinstance(d.get("proxima"), dict) else {}
        r["proxima_id"] = saneo.ident(prox.get("id"), R_ID)
        cuando = prox.get("cuando")
        try:
            r["proxima_cuando"] = datetime.fromisoformat(cuando).astimezone() if isinstance(cuando, str) \
                and len(cuando) < 40 else None
        except ValueError:
            r["proxima_cuando"] = None
        r["existe"] = self.rutas_vig.vigilante_json.exists()
        return r

    def rutina(self, hoy: date) -> dict:
        """pr3cise.estado_rutina, releyendo el log solo si cambia (ruta, mtime, tamaño, día)."""
        if pr3cise is None:
            return {"log": None, "ultima": None}
        logs = pr3cise.logs_rutina(self.cfg_pr3.dir_logs)
        if not logs:
            return {"log": None, "ultima": None}
        _, ruta = logs[0]
        st = os.stat(ruta)
        clave = (str(ruta), st.st_mtime_ns, st.st_size, hoy)
        if clave != self._rutina_clave:
            self._rutina_res = pr3cise.estado_rutina(self.cfg_pr3, hoy)
            self._rutina_clave = clave
        return self._rutina_res

    def tarea(self, nombre: str) -> dict:
        if pr3cise is None:
            return {"resultado": "no_consultable"}
        return pr3cise.consultar_tarea(nombre)

    def dir_log_openclaw(self) -> Path:
        candidatos = []
        temp = os.environ.get("TEMP") or os.environ.get("TMP")
        if temp:
            candidatos.append(Path(temp) / "openclaw")
        candidatos.append(Path.home() / "AppData" / "Local" / "Temp" / "openclaw")
        for c in candidatos:
            if c.is_dir():
                return c
        return candidatos[-1]


# --------------------------------------------------------------------------- colector

def _con_cita(antes: str, cita: str | None, despues: str, maximo: int = saneo.MAX_ACTIVIDAD) -> str:
    """«antes«cita»después» en ≤ maximo caracteres, recortando solo la cita (con «…»)."""
    cita = saneo.limpiar(cita, 200)
    hueco = maximo - len(antes) - len(despues) - 2
    if not cita or hueco < 6:
        return (antes.rstrip(" :") + despues)[:maximo]
    if len(cita) > hueco:
        cita = cita[:hueco - 1].rstrip() + "…"
    return f"{antes}«{cita}»{despues}"


def _quien_corto(pedido: str | None) -> str:
    return "directo" if not pedido or pedido == ci.DESCONOCIDO else pedido


def _extra_seguro(e: object) -> dict:
    """Campos opcionales del contrato (ComfyUI y vídeo), con tipos y longitudes fijos."""
    if not isinstance(e, dict):
        return {}
    res: dict = {}

    def entero(v: object, maximo: int) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= maximo else None
    if entero(e.get("en_cola"), 100_000) is not None:
        res["en_cola"] = e["en_cola"]
    for k, n in (("prompt", ci.MAX_PROMPT), ("pedido_por", 40)):
        t = saneo.limpiar(e.get(k), n)
        if t:
            res[k] = t
    u = e.get("ultima_imagen")
    if isinstance(u, dict) and saneo.ident(u.get("id"), R_ID_IMAGEN, 12):
        ui = {"id": u["id"], "hora": saneo.iso(u["hora"]) if isinstance(u.get("hora"), datetime) else None}
        pp = saneo.limpiar(u.get("pedido_por"), 40)
        if pp:
            ui["pedido_por"] = pp
        res["ultima_imagen"] = ui
    v = e.get("video")
    if isinstance(v, dict):
        vv: dict = {"tipo": v.get("tipo") if v.get("tipo") in ("video", "imagen") else "video"}
        for k, n in (("titulo", vi.MAX_TITULO), ("prompt", vi.MAX_PROMPT), ("fase_texto", 30)):
            t = saneo.limpiar(v.get(k), n)
            if t:
                vv[k] = t
        if saneo.ident(v.get("marca"), R_ID):
            vv["marca"] = v["marca"]
        if isinstance(v.get("aspecto"), str) and vi.R_ASPECTO.fullmatch(v["aspecto"]):
            vv["aspecto"] = v["aspecto"]
        if v.get("fase") in FASES_VIDEO:
            vv["fase"] = v["fase"]
        for k in ("escenas", "hechas", "total"):
            if entero(v.get(k), 999) is not None:
                vv[k] = v[k]
        if isinstance(v.get("idiomas"), list):
            vv["idiomas"] = [i for i in v["idiomas"][:4] if isinstance(i, str) and vi.R_IDIOMA.fullmatch(i)]
        res["video"] = vv
    return res


def _json_http(cuerpo: bytes) -> object:
    try:
        return json.loads(cuerpo)
    except (ValueError, RecursionError, UnicodeDecodeError):
        return None


def _slots(cuerpo: bytes) -> tuple[bool | None, int | None]:
    """GET /slots de llama-server: SOLO is_processing y next_token[0].n_decoded."""
    j = _json_http(cuerpo)
    if isinstance(j, dict):
        j = [j]
    if not isinstance(j, list):
        return None, None
    procesando, tokens = False, None
    for s in j[:16]:
        if not isinstance(s, dict):
            continue
        activo = s.get("is_processing") is True
        procesando = procesando or activo
        nt = s.get("next_token")
        if isinstance(nt, list) and nt:
            nt = nt[0]
        n = nt.get("n_decoded") if isinstance(nt, dict) else None
        if activo and isinstance(n, int) and not isinstance(n, bool):
            tokens = (tokens or 0) + max(0, min(n, 10_000_000))
    return procesando, tokens


@dataclass
class EstadoLlama:
    salud: str | None = None          # "listo" | "cargando" | None
    procesando: bool = False
    tokens: int | None = None


@dataclass
class EstadoComfy:
    activo: bool = False
    escucha: bool = False
    en_curso: int = 0
    pendientes: int = 0
    error: str | None = None
    prompt_id: str | None = None      # trabajo EN CURSO (solo para detectar cambios; no se muestra)
    prompt: str | None = None         # extracto del prompt positivo (≤ 90, saneado)
    prefijo: str | None = None        # filename_prefix (solo para saber quién lo pidió)


@dataclass
class EstadoGateway:
    vivo: bool = False
    listo: bool = False
    estado: str | None = None         # started | starting | draining
    version: str | None = None
    uptime_s: int | None = None


@dataclass
class EstadoTrading:
    vivo: bool = False                # /health contesta 200 con JSON
    fase: int | None = None
    feeds: int | None = None          # feeds masivos registrados
    feeds_fallan: int | None = None
    noticias_h: int | None = None     # piezas leídas en la última hora
    relevantes_h: int | None = None
    directas_ok: int | None = None    # fuentes directas (bancos centrales, exchanges...) que responden
    directas: int | None = None
    mercado_ok: bool | None = None
    cola_ia: int | None = None        # noticias esperando a la IA local
    hechas_ia: int | None = None      # noticias clasificadas por la IA local desde que arrancó
    ultima_ia: float | None = None    # monotonic de la última vez que subió hechas_ia


def _entero(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10 ** 9 else None


def _miles(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _salud_trading(j: object, previo: EstadoTrading, ahora_mono: float) -> EstadoTrading:
    """/health del bot de trading → EstadoTrading. SOLO números y banderas (nunca titulares ni nombres)."""
    if not isinstance(j, dict):
        return EstadoTrading()
    n = EstadoTrading(vivo=True, fase=_entero(j.get("phase")))
    feeds = j.get("feeds")
    tot = feeds.get("totals") if isinstance(feeds, dict) else None
    if isinstance(tot, dict):
        n.feeds, n.feeds_fallan = _entero(tot.get("feeds")), _entero(tot.get("failing"))
        n.noticias_h, n.relevantes_h = _entero(tot.get("items_last_hour")), _entero(tot.get("relevant_last_hour"))
    fuentes = j.get("sources")
    if isinstance(fuentes, list):
        dicts = [s for s in fuentes[:500] if isinstance(s, dict)]
        n.directas, n.directas_ok = len(dicts), sum(1 for s in dicts if s.get("ok") is True)
    mercado = j.get("market")
    ok = mercado.get("ok") if isinstance(mercado, dict) else None
    if isinstance(ok, dict) and ok:
        n.mercado_ok = all(v is True for v in ok.values())
    ia = j.get("local_ai")
    if isinstance(ia, dict):
        n.cola_ia, n.hechas_ia = _entero(ia.get("queue")), _entero(ia.get("done"))
    n.ultima_ia = previo.ultima_ia
    if n.hechas_ia is not None and previo.hechas_ia is not None and n.hechas_ia > previo.hechas_ia:
        n.ultima_ia = ahora_mono
    return n


class Colector:
    def __init__(self, fuentes: object | None = None, *, ruta_extras: Path | None = None,
                 log: logging.Logger | None = None, reloj=None) -> None:
        self.log = log or logging.getLogger("grafica.colector")
        self.reloj = reloj or (lambda: datetime.now().astimezone())
        self.ruta_extras = ruta_extras if ruta_extras is not None else APP / "agentes.json"
        self.errores: dict[str, str] = {}
        self._ultimo_log_error: dict[str, float] = {}
        try:
            self.f = fuentes if fuentes is not None else Fuentes()
        except Exception as e:  # noqa: BLE001
            self.f = None
            self.errores["procesos"] = type(e).__name__
            self.log.error("fuentes no disponibles: %s", saneo.limpiar(str(e), 200))
        if fuentes is None and FABRICA is not None and ERROR_LIB:
            self.log.warning("GRAFICA_FABRICA: no se pudo cargar la biblioteca de la fábrica (%s); "
                             "sin vigilante ni rutina", ERROR_LIB)
        self.maquina = ocl.MaquinaOpenClaw()
        self.lector: ocl.LectorLog | None = None
        self.eventos: deque = deque(maxlen=MAX_EVENTOS)
        self._lock = threading.Lock()
        self._json = b'{"hora":null,"gpu":null,"agentes":[],"eventos":[]}'
        self._snapshot: dict | None = None
        self._parar = threading.Event()
        self._prox: dict[str, float] = {}
        self._hilos: list[threading.Thread] = []
        # datos por fuente
        self.clasif = procesos.Clasificacion()
        self.gpu: dict | None = None
        self.comfy = EstadoComfy()
        self.gw = EstadoGateway()
        self.llamas = {8084: EstadoLlama(), 8080: EstadoLlama(), 8082: EstadoLlama()}
        self.trading = EstadoTrading()
        self._trading_visto: tuple[int, float] | None = None   # (PID, monotonic) desde que se ve el proceso
        self.vig: dict | None = None
        self.rutina: dict | None = None
        self.tareas: dict[str, dict] = {}
        self.claude_cpu: dict[int, tuple[float, float]] = {}
        self.claude_activas = 0
        self.extras: list[Extra] = []
        self._extras_mtime = None
        self.desde: dict[str, tuple] = {}
        self.previos: dict[str, dict] = {}
        self.ticks = 0
        # ComfyUI: última imagen terminada, quién pidió cada trabajo y eventos que genera el hilo de servicios
        self.ultima: dict | None = None            # {"id", "imagen", "hora", "pedido_por", "prompt_id"}
        self._hist_pid: str | None = None          # prompt_id de la última entrada del historial vista
        self._hist_base = False                    # ya hay una referencia (lo anterior no genera eventos)
        self._hist_t = -1e9
        self._hist_clave = None
        self._comfy_run_pid: str | None = None
        self._comfy_base = False
        self._pedidos: OrderedDict = OrderedDict()   # prompt_id → quién lo pidió (acotado)
        self._eventos_hilos: deque = deque(maxlen=40)
        self._lock_img = threading.Lock()
        self._cache_img: tuple | None = None        # (id, bytes, tipo)
        self._fallo_img: tuple | None = None        # (id, monotonic) para no insistir
        # Vídeos e imágenes de la fábrica en curso: (ws, job, script) → {"resumen", "fase"}
        self.videos: dict[tuple, dict] = {}

    # ---------------------------------------------------------------- hilos
    def iniciar(self) -> None:
        try:
            self.tick()  # primera instantánea antes de servir (con todas las fuentes)
        except Exception:  # noqa: BLE001 - el bucle lo reintentará
            self._log_error("tick", True)
        # Cada grupo de fuentes en su hilo: un servicio que tarda en contestar (ComfyUI cargando un
        # modelo, el gateway ocupado...) nunca congela el log de OpenClaw ni la instantánea.
        for nombre, fn in (("colector", self._bucle), ("colector-modelo", self._bucle_modelo),
                           ("colector-servicios", self._bucle_servicios), ("colector-lento", self._bucle_lento)):
            h = threading.Thread(target=fn, name=nombre, daemon=True)
            h.start()
            self._hilos.append(h)

    def detener(self) -> None:
        self._parar.set()

    def _bucle(self) -> None:
        while not self._parar.is_set():
            t0 = time.monotonic()
            try:
                self.tick(servicios=False)
            except Exception:  # noqa: BLE001 - el bucle nunca muere
                self._log_error("tick", True)
            self._parar.wait(max(0.2, 1.0 - (time.monotonic() - t0)))

    def _bucle_modelo(self) -> None:
        while not self._parar.is_set():
            t0 = time.monotonic()
            self._tick_modelo()
            self._parar.wait(max(0.2, 1.0 - (time.monotonic() - t0)))

    def _bucle_servicios(self) -> None:
        while not self._parar.is_set():
            self._tick_servicios()
            self._parar.wait(0.5)

    def _bucle_lento(self) -> None:
        while not self._parar.is_set():
            if self._toca("gpu", 5):  # nvidia-smi cuesta ~25 ms de CPU por llamada
                self._fuente("gpu", self._leer_gpu)
            if self._toca("tareas", 300):
                self._fuente("tareas", self._leer_tareas)
            self._parar.wait(0.5)

    def _tick_modelo(self) -> None:
        if self._toca("llama8084", 1):
            self._fuente("llama8084", lambda: self._leer_llama(8084))

    def _tick_servicios(self) -> None:
        if self._toca("gateway", 3):
            self._fuente("gateway", self._leer_gateway)
        if self._toca("llamas", 3):
            self._fuente("llamas", lambda: (self._leer_llama(8080), self._leer_llama(8082)))
        if self._toca("comfy", 3):
            self._fuente("comfy", self._leer_comfy)
        if self._toca("trading", 3):
            self._fuente("trading", self._leer_trading)
        if self._toca("vigilante", 3):
            self._fuente("vigilante", self._leer_vigilante)
        if self._toca("rutina", 10):
            self._fuente("rutina", lambda: self._leer_rutina(self.reloj()))

    def _toca(self, nombre: str, intervalo: float) -> bool:
        ahora = time.monotonic()
        if ahora >= self._prox.get(nombre, 0.0):
            self._prox[nombre] = ahora + intervalo
            return True
        return False

    def _log_error(self, fuente: str, con_traza: bool = False) -> None:
        ahora = time.monotonic()
        if ahora - self._ultimo_log_error.get(fuente, -1e9) >= 300:
            self._ultimo_log_error[fuente] = ahora
            self.log.warning("fuente %s: error %s", fuente, saneo.limpiar(self.errores.get(fuente, "?"), 200),
                             exc_info=con_traza)

    def _fuente(self, nombre: str, fn) -> None:
        if self.f is None:
            self.errores[nombre] = "sin_fuentes"
            return
        try:
            fn()
            if nombre in self.errores:
                self.log.info("fuente %s: recuperada", nombre)
            self.errores.pop(nombre, None)
        except Exception as e:  # noqa: BLE001 - cada fuente aislada
            self.errores[nombre] = f"{type(e).__name__}: {e}"[:200]
            self._log_error(nombre, True)

    # ---------------------------------------------------------------- un ciclo
    def tick(self, servicios: bool = True) -> None:
        """Un ciclo. Con servicios=True (arranque y tests) también sondea los servicios HTTP; en
        marcha lo hacen sus propios hilos."""
        ahora = self.reloj()
        feed: list[dict] = []
        if self._toca("extras", 10):
            self._fuente("extras", self._leer_extras)
        if self._toca("procesos", 2):
            self._fuente("procesos", self._leer_procesos)
            self._fuente("video", self._leer_video)
        if servicios:
            self._tick_modelo()
            self._tick_servicios()
        while self._eventos_hilos:  # eventos que dejan los otros hilos (ComfyUI empieza/termina una imagen)
            try:
                feed.append(self._eventos_hilos.popleft())
            except IndexError:
                break
        if self._toca("log", 1):
            self._fuente("log", lambda: feed.extend(self._leer_log(ahora)))
        vivos = self._vivos()
        try:
            feed += self.maquina.evaluar(ahora, vivos)
        except Exception:  # noqa: BLE001
            self.errores["log"] = "evaluar"
            self._log_error("log", True)
        snap = self._construir(ahora, vivos, feed)
        texto = json.dumps(snap, ensure_ascii=True, separators=(",", ":"))
        texto = texto.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        with self._lock:
            self._snapshot = snap
            self._json = texto.encode("ascii")
        self.ticks += 1

    def json_bytes(self) -> bytes:
        with self._lock:
            return self._json

    def instantanea(self) -> dict | None:
        with self._lock:
            return self._snapshot

    # ---------------------------------------------------------------- fuentes
    def _leer_extras(self) -> None:
        try:
            mtime = self.ruta_extras.stat().st_mtime_ns
        except OSError:
            mtime = None
        if mtime != self._extras_mtime:
            self._extras_mtime = mtime
            self.extras = cargar_extras(self.ruta_extras, self.log) if mtime is not None else []
            if mtime is not None:
                self.log.info("agentes.json: %d agentes extra activos", len(self.extras))

    def _leer_procesos(self) -> None:
        exes = set(procesos.EXES) | {e.exe for e in self.extras}
        lista = self.f.procesos(exes)
        try:
            puertos = self.f.puertos_pid()
        except Exception:  # noqa: BLE001 - sin la tabla de puertos solo se pierde «python servidor.py» sin ruta
            puertos = None
        self.clasif = procesos.clasificar(lista, self.extras, puertos)
        self._medir_claude()

    def _medir_claude(self) -> None:
        raices = self.clasif.claude_code
        if not raices:
            self.claude_cpu, self.claude_activas = {}, 0
            return
        hijos = defaultdict(list)
        for p in self.f.todos():
            if p.pid != p.ppid:
                hijos[p.ppid].append(p.pid)
        mono = self.reloj().timestamp()
        nuevo: dict[int, tuple[float, float]] = {}
        activas = 0
        for raiz in raices:
            arbol, pila, vistos = [], [(raiz, 0)], {raiz}
            while pila and len(arbol) < 200:
                pid, prof = pila.pop()
                arbol.append(pid)
                if prof < 5:
                    for h in hijos.get(pid, ()):
                        if h not in vistos:
                            vistos.add(h)
                            pila.append((h, prof + 1))
            total = sum(x for x in (self.f.cpu_ms(p) for p in arbol) if x is not None)
            nuevo[raiz] = (mono, total)
            previo = self.claude_cpu.get(raiz)
            if previo:
                dt_ms = (mono - previo[0]) * 1000
                if dt_ms > 500 and (total - previo[1]) / dt_ms > 0.04:
                    activas += 1
        self.claude_cpu, self.claude_activas = nuevo, activas

    def _leer_gateway(self) -> None:
        # Se construye un estado nuevo y se publica de una vez (lo lee otro hilo).
        previo = self.gw
        nuevo = EstadoGateway(version=previo.version, estado=previo.estado, uptime_s=previo.uptime_s)
        cod, cuerpo, _ = self.f.http(URL_GW + "/healthz", 1.5, 4000)
        j = _json_http(cuerpo) if cod == 200 else None
        nuevo.vivo = isinstance(j, dict) and j.get("ok") is True
        if nuevo.vivo:
            cod_r, _, _ = self.f.http(URL_GW + "/readyz", 1.5, 16000)
            nuevo.listo = cod_r == 200
        if nuevo.vivo and (self._toca("gw_startupz", 15) or not nuevo.listo or nuevo.version is None):
            cod_s, cuerpo_s, _ = self.f.http(URL_GW + "/startupz", 1.5, 4000)
            js = _json_http(cuerpo_s) if cod_s in (200, 503) else None
            if isinstance(js, dict):
                nuevo.estado = js.get("status") if js.get("status") in ("started", "starting", "draining") else None
                nuevo.version = saneo.ident(js.get("version"), R_VERSION, 20)
                up = js.get("uptimeMs")
                nuevo.uptime_s = int(up // 1000) if isinstance(up, (int, float)) and not isinstance(up, bool) \
                    and 0 <= up < 10 ** 12 else None
        if not nuevo.vivo:
            nuevo.estado, nuevo.uptime_s = None, None
        self.gw = nuevo

    def _leer_llama(self, puerto: int) -> None:
        previo = self.llamas[puerto]
        hay = (self.clasif.llama_openclaw() is not None) if puerto == 8084 else \
            (self.clasif.llama_puerto(puerto) is not None)
        if not hay:
            self.llamas[puerto] = EstadoLlama()
            return
        cod, _, _ = self.f.http(f"http://127.0.0.1:{puerto}/health", 1.0, 4000)
        salud = "listo" if cod == 200 else "cargando" if cod == 503 else None
        procesando, tokens = False, None
        if salud == "listo":
            # /slots pasa por la cola de tareas de llama-server: mientras procesa un lote grande
            # (prompt largo) puede tardar más de 1 s. Si se agota el tiempo, está OCUPADO.
            cod_s, cuerpo, err_s = self.f.http(f"http://127.0.0.1:{puerto}/slots", 2.5, 8_000_000)
            if cod_s == 200:
                p, tokens = _slots(cuerpo)
                procesando = bool(p)
            elif cod_s is None and err_s == "timeout":
                procesando, tokens = True, previo.tokens
        self.llamas[puerto] = EstadoLlama(salud, procesando, tokens)

    def _leer_trading(self) -> None:
        if not self.clasif.trading:
            self.trading = EstadoTrading()
            return
        cod, cuerpo, _ = self.f.http(URL_TRADING + "/health", 1.5, 200_000)
        j = _json_http(cuerpo) if cod == 200 else None
        self.trading = _salud_trading(j, self.trading, time.monotonic())

    def _leer_comfy(self) -> None:
        c = EstadoComfy(activo=bool(self.clasif.comfy))
        cod, cuerpo, err = self.f.http(URL_COMFY + "/queue", 1.0, 16_000_000)
        if cod == 200:
            c.activo = c.escucha = True
            cola = ci.analizar_cola(_json_http(cuerpo))
            if cola is not None:
                c.en_curso, c.pendientes = cola["en_curso"], cola["pendientes"]
                c.prompt_id, c.prompt, c.prefijo = cola["prompt_id"], cola["prompt"], cola["prefijo"]
            else:
                c.error = "respuesta_rara"
        elif cod is not None:
            c.activo = c.escucha = True
            c.error = f"http_{cod}"
        elif err != "rechazada":
            c.error = err or "otro"
        # Quién pidió el trabajo en curso (se recuerda para el evento de «terminó»).
        if c.prompt_id:
            pedido = ci.quien_pide(c.prefijo, self._candidatos())
            self._pedidos[c.prompt_id] = pedido
            self._pedidos.move_to_end(c.prompt_id)
            while len(self._pedidos) > 50:
                self._pedidos.popitem(last=False)
            if c.prompt_id != self._comfy_run_pid and self._comfy_base:
                self._evento_hilo("comfyui", f"ComfyUI empieza una imagen ({_quien_corto(pedido)})")
        if c.escucha:
            self._comfy_base = True
        self._comfy_run_pid = c.prompt_id
        self.comfy = c
        if c.escucha and cod == 200:
            clave = (c.prompt_id, c.en_curso, c.pendientes)
            if clave != self._hist_clave or time.monotonic() - self._hist_t > 15:
                self._hist_clave, self._hist_t = clave, time.monotonic()
                self._leer_historial()

    def _leer_historial(self) -> None:
        """GET /history?max_items=1: la última entrada terminada (solo nombre de la imagen y hora)."""
        cod, cuerpo, _ = self.f.http(URL_COMFY + "/history?max_items=1", 1.5, 16_000_000)
        if cod != 200:
            return
        h = ci.analizar_historial(_json_http(cuerpo))
        if h is None or h["prompt_id"] == self._hist_pid:
            return
        primera = not self._hist_base
        self._hist_pid, self._hist_base = h["prompt_id"], True
        pedido = self._pedidos.get(h["prompt_id"]) or ci.pedido_por_prefijo(h["prefijo"]) or ci.DESCONOCIDO
        if h["imagen"] and h["id"]:
            self.ultima = {"id": h["id"], "imagen": h["imagen"], "hora": h["hora"] or self.reloj(),
                           "pedido_por": pedido}
        if primera:
            return  # lo que ya estaba en el historial al arrancar no es noticia
        if h["ok"]:
            self._evento_hilo("comfyui", f"ComfyUI terminó una imagen ({_quien_corto(pedido)})", "ok")
        elif h["error"]:
            self._evento_hilo("comfyui", f"ComfyUI falló una imagen ({_quien_corto(pedido)})", "error")
        else:  # acabó bien pero sin imagen que enseñar (un vídeo .mp4, un archivo temporal...)
            self._evento_hilo("comfyui", f"ComfyUI terminó un trabajo ({_quien_corto(pedido)})", "ok")

    def _evento_hilo(self, id_: str, texto: str, nivel: str = "info") -> None:
        self._eventos_hilos.append({"t": saneo.iso(self.reloj()), "agente": id_,
                                    "texto": saneo.limpiar(texto, saneo.MAX_EVENTO), "nivel": nivel})

    def _candidatos(self) -> dict:
        c = self.clasif
        return {"fabrica_video": any(h.script == "crear_video" for h in c.hijos),
                "fabrica_imagen": any(h.script == "generar_imagen" for h in c.hijos),
                "panel_imagen": bool(c.panel_imagen), "estudio": bool(c.estudio), "panel_wf": bool(c.panel_wf),
                "generador": bool(c.generador), "journi": bool(c.journi), "journi_puntual": bool(c.journi_puntual)}

    def pedido_actual(self) -> str | None:
        """Quién ha pedido la imagen que ComfyUI pinta AHORA (None si no pinta)."""
        c = self.comfy
        if not c.escucha or c.en_curso <= 0:
            return None
        return ci.quien_pide(c.prefijo, self._candidatos())

    def imagen_ultima(self) -> tuple[bytes, str] | None:
        """(bytes, tipo MIME) de la última imagen terminada, para /api/comfyui/ultima. GET a ComfyUI
        /view solo la primera vez que se pide cada imagen (luego, desde memoria)."""
        u = self.ultima
        with self._lock_img:  # una sola descarga a la vez
            if u is None:
                return None
            if self._cache_img and self._cache_img[0] == u["id"]:
                return self._cache_img[1], self._cache_img[2]
            if self._fallo_img and self._fallo_img[0] == u["id"] and time.monotonic() - self._fallo_img[1] < 10:
                return None
            img = ci.imagen_valida(u.get("imagen"))
            if img is None or self.f is None:
                return None
            url = URL_COMFY + "/view?" + urllib.parse.urlencode(
                {"filename": img["filename"], "subfolder": img["subfolder"], "type": "output"})
            try:
                cod, datos, tipo_http, _ = self.f.http_imagen(url, TIMEOUT_IMAGEN, MAX_IMAGEN)
            except Exception:  # noqa: BLE001
                cod, datos, tipo_http = None, b"", None
            tipo = ci.tipo_imagen(datos, tipo_http) if cod == 200 and len(datos) <= MAX_IMAGEN else None
            if tipo is None:
                self._fallo_img = (u["id"], time.monotonic())
                return None
            self._cache_img = (u["id"], bytes(datos), tipo)
            return self._cache_img[1], tipo

    def _leer_vigilante(self) -> None:
        self.vig = self.f.vigilante()

    def _leer_video(self) -> None:
        """Job y fase de los crear_video / generar_imagen de la fábrica en curso (solo lectura)."""
        c = self.clasif
        nuevos: dict[tuple, dict] = {}
        for h in list(c.hijos) + list(c.panel_imagen):
            if h.script not in ("crear_video", "generar_imagen") or not h.job or h.ws not in vi.WORKSPACES:
                continue
            clave = (h.ws, h.job, h.script)
            previo = self.videos.get(clave) or {}
            resumen, t_job = previo.get("resumen") or {}, previo.get("t_job", -1e9)
            ahora = time.monotonic()
            # El job se lee UNA vez por ejecución; si no se pudo (aún no existe, ilegible...), se
            # reintenta como mucho cada 10 s: nunca una lectura de disco fallida en cada vuelta.
            if not resumen and ahora - t_job >= 10:
                t_job = ahora
                try:
                    resumen = vi.resumen_job(self.f.job(h.ws, h.job), h.script)
                except Exception:  # noqa: BLE001 - un job roto no estropea los demás
                    resumen = {}
            fase = previo.get("fase")
            if h.script == "crear_video":
                try:
                    n_sal = len(resumen.get("idiomas") or []) or None
                    fase = vi.fase_trabajo(self.f.trabajo(h.ws, h.job), resumen.get("escenas"), n_sal)
                except Exception:  # noqa: BLE001
                    pass
            nuevos[clave] = {"resumen": resumen, "fase": fase, "t_job": t_job}
        self.videos = nuevos

    def _info_video(self, h) -> tuple[str, float | None, dict, dict] | None:
        """(actividad, progreso, detalles, extra) de un hijo crear_video/generar_imagen, o None."""
        if h is None or h.script not in ("crear_video", "generar_imagen"):
            return None
        info = self.videos.get((h.ws, h.job, h.script))
        if info is None:
            return None
        r, fase = info["resumen"], info["fase"]
        det: dict = {}
        extra: dict = {"tipo": "video" if h.script == "crear_video" else "imagen"}
        for k in ("titulo", "prompt", "marca", "escenas", "aspecto"):
            if r.get(k) is not None:
                extra[k] = r[k]
        if r.get("idiomas"):
            extra["idiomas"] = list(r["idiomas"])
        if h.job:
            det["job"] = h.job
        if r.get("marca"):
            det["marca"] = r["marca"]
        progreso = None
        if h.script == "crear_video":
            if r.get("titulo"):
                det["vídeo"] = r["titulo"]
            if r.get("escenas"):
                det["escenas"] = r["escenas"]
            if r.get("idiomas"):
                det["idiomas"] = ", ".join(r["idiomas"])
            sufijo = ""
            if fase:
                extra.update({"fase": fase["fase"], "fase_texto": fase["texto"], "hechas": fase["hechas"],
                              "total": fase["total"]})
                det["fase"] = fase["texto"]
                progreso = fase["progreso"]
                sufijo = f" · {fase['texto']}"
            actividad = _con_cita("Creando vídeo ", r.get("titulo"), sufijo) if r.get("titulo") \
                else "Creando vídeo" + sufijo
        else:
            if r.get("aspecto"):
                det["aspecto"] = r["aspecto"]
            actividad = _con_cita("Generando imagen ", r.get("prompt"), "") if r.get("prompt") \
                else "Generando una imagen"
        return actividad, progreso, det, extra

    def _leer_rutina(self, ahora: datetime) -> None:
        self.rutina = self.f.rutina(ahora.date())

    def _leer_gpu(self) -> None:
        try:
            self.gpu = self.f.gpu()
        except Exception:
            self.gpu = None  # mejor null que un dato viejo
            raise

    def _leer_tareas(self) -> None:
        res = {}
        for clave, nombre in TAREAS_WIN:
            try:
                res[clave] = self.f.tarea(nombre)
            except Exception:  # noqa: BLE001
                res[clave] = {"resultado": "no_consultable"}
        self.tareas = res

    def _leer_log(self, ahora: datetime) -> list[dict]:
        if self.lector is None:
            self.lector = ocl.LectorLog(self.f.dir_log_openclaw())
        arranque = not self.lector.iniciado
        # Una línea con hora del futuro dejaría a un agente «trabajando» para siempre y fija en el feed.
        limite = ahora + timedelta(minutes=10)
        eventos = [e for e in (ocl.parsear_linea(l) for l in self.lector.leer(ahora))
                   if e is not None and e.t <= limite]
        feed: list[dict] = []
        if arranque:
            for e in eventos:
                self.maquina.aprender(e)
            for e in eventos:
                feed += self.maquina.procesar(e, None)
        else:
            vivos = self._vivos()
            for e in eventos:
                feed += self.maquina.procesar(e, vivos)
        return feed

    # ---------------------------------------------------------------- instantánea
    def _vivos(self) -> ocl.Vivos:
        c = self.clasif
        cli, hijos = {}, {}
        for x in c.cli:
            if x.agente in ocl.AGENTES_OC:
                cli.setdefault(x.agente, x)
        for h in c.hijos:
            hijos.setdefault(h.agente, h)
        ll = self.llamas[8084]
        return ocl.Vivos(gateway=bool(c.gateway) or self.gw.vivo, cli=cli, hijos=hijos,
                         modelo_proceso=c.llama_openclaw() is not None, modelo_salud=ll.salud,
                         procesando=ll.procesando, tokens=ll.tokens)

    def _construir(self, ahora: datetime, vivos: ocl.Vivos, feed: list[dict]) -> dict:
        agentes: list[dict] = []
        constructores = [
            ("openclaw-asistente", lambda: self._ag_openclaw("main", ahora, vivos), ("log",)),
            ("openclaw-autonomo", lambda: self._ag_openclaw("autonomo", ahora, vivos), ("log",)),
            ("openclaw-gateway", lambda: self._ag_gateway(ahora), ("gateway",)),
            ("modelo-openclaw", lambda: self._ag_modelo(ahora, vivos), ("llama8084",)),
            ("vigilante", lambda: self._ag_vigilante(ahora), ("vigilante",)),
            ("panel", lambda: self._ag_panel(), ()),
            ("comfyui", lambda: self._ag_comfy(), ("comfy",)),
            ("rutina-pr3cise", lambda: self._ag_rutina(ahora), ("rutina",)),
            ("llm-8082", lambda: self._ag_llm(8082), ("llamas",)),
            ("llm-8080", lambda: self._ag_llm(8080), ("llamas",)),
            ("bots-chat", lambda: self._ag_bots(), ()),
            ("claude", lambda: self._ag_claude(), ()),
            ("journi-imagenes", lambda: self._ag_journi(), ()),
            ("bot-trading", lambda: self._ag_trading(), ("trading",)),
        ]
        c = self.clasif
        for id_, pids in (("estudio-zimage", c.estudio), ("panel-workflows", c.panel_wf),
                          ("generador-local", c.generador)):
            if pids:  # solo mientras están abiertas
                constructores.append((id_, (lambda id_=id_: self._ag_herramienta(id_)), ()))
        for ex in self.extras:
            constructores.append((ex.id, (lambda ex=ex: self._ag_extra(ex)), ()))
        for id_, fn, fuentes in constructores:
            try:
                a = fn()
            except Exception:  # noqa: BLE001 - un agente roto no tumba la instantánea
                self.errores.setdefault(f"agente:{id_}", "construir")
                self._log_error(f"agente:{id_}", True)
                a = self._base(id_, "?", "otro", False, "error", "Sin datos (error interno)", "descanso")
            if "procesos" in self.errores or any(f in self.errores for f in fuentes):
                a["estado"], a["actividad"] = "error", "Sin datos (error al leer)"
            agentes.append(self._normalizar(a, ahora))
        if self._snapshot is not None:  # sin transiciones en la primera vuelta
            feed = feed + self._transiciones(agentes, ahora)
        self.previos = {a["id"]: a for a in agentes}
        for ev in feed:
            if isinstance(ev, dict) and ev.get("t") and ev.get("texto"):
                self.eventos.append(ev)
        eventos = sorted(self.eventos, key=lambda e: e["t"])[-MAX_EVENTOS:]
        return {"hora": saneo.iso(ahora), "gpu": self.gpu, "agentes": agentes, "eventos": eventos}

    @staticmethod
    def _base(id_: str, nombre: str, tipo: str, presente: bool, estado: str, actividad: str, estacion: str,
              progreso: float | None = None, detalles: dict | None = None, desde: datetime | None = None,
              extra: dict | None = None) -> dict:
        return {"id": id_, "nombre": nombre, "tipo": tipo, "presente": presente, "estado": estado,
                "actividad": actividad, "estacion": estacion, "progreso": progreso, "_desde": desde,
                "detalles": detalles or {}, "_extra": extra}

    def _normalizar(self, a: dict, ahora: datetime) -> dict:
        estado = a["estado"] if a.get("estado") in ESTADOS else "error"
        estacion = a["estacion"] if a.get("estacion") in ESTACIONES else "descanso"
        prog = a.get("progreso")
        if isinstance(prog, bool) or not isinstance(prog, (int, float)) or prog != prog:
            prog = None
        else:
            prog = round(min(1.0, max(0.0, float(prog))), 2)
        clave = (estado, estacion)
        previo = self.desde.get(a["id"])
        if previo is None or previo[0] != clave:
            sugerido = a.get("_desde")
            desde = sugerido if isinstance(sugerido, datetime) and sugerido <= ahora else ahora
            self.desde[a["id"]] = (clave, desde)
        else:
            desde = previo[1]
        res = {
            "id": a["id"],
            "nombre": saneo.limpiar(a.get("nombre"), 30) or a["id"],
            "tipo": a["tipo"] if a.get("tipo") in TIPOS else "otro",
            "presente": bool(a.get("presente")),
            "estado": estado,
            "actividad": saneo.limpiar(a.get("actividad"), saneo.MAX_ACTIVIDAD),
            "estacion": estacion,
            "progreso": prog,
            "desde": saneo.iso(desde),
            "detalles": saneo.detalles(a.get("detalles") or {}),
        }
        res.update(_extra_seguro(a.get("_extra")))  # campos opcionales (ComfyUI, vídeo)
        return res

    # ---------------------------------------------------------------- agentes
    def _ag_openclaw(self, ag: str, ahora: datetime, vivos: ocl.Vivos) -> dict:
        id_, nombre = ocl.AGENTES_OC[ag]
        f = self.maquina.fase(ag, ahora, vivos)
        extra = None
        v = self._info_video(vivos.hijos.get(ag)) if f["estado"] == "trabajando" else None
        if v is not None:  # crear_video / generar_imagen: título, marca y fase del job
            actividad, progreso, det, video = v
            f = dict(f, actividad=actividad, progreso=progreso if progreso is not None else f["progreso"],
                     detalles={**f["detalles"], **det})
            extra = {"video": video}
        return self._base(id_, nombre, "openclaw", vivos.gateway or ag in vivos.cli, f["estado"], f["actividad"],
                          f["estacion"], f["progreso"], f["detalles"], f["desde"], extra)

    def _ag_gateway(self, ahora: datetime) -> dict:
        c, gw, m = self.clasif, self.gw, self.maquina
        presente = bool(c.gateway) or gw.vivo
        det = {"puerto": 18789}
        if c.gateway:
            det["PID"] = c.gateway[0]
        if gw.version:
            det["versión"] = gw.version
        if gw.uptime_s is not None:
            det["en marcha"] = saneo.duracion(gw.uptime_s)
        det["chat web"] = "abierto" if m.webchats else "cerrado"
        tarea = self.tareas.get("gateway") or {}
        if tarea.get("estado") in ESTADOS_TAREA:
            det["tarea programada"] = ESTADOS_TAREA[tarea["estado"]]
        if not presente:
            return self._base("openclaw-gateway", "Gateway", "gateway", False, "apagado", "Apagado", "mando",
                              detalles=det)
        if gw.vivo and gw.listo:
            activos = [a for a, st in m.estados.items() if st.activa]
            if activos:
                texto = "Coordinando a " + " y ".join(ocl.AGENTES_OC[a][1] for a in activos)
                return self._base("openclaw-gateway", "Gateway", "gateway", True, "trabajando", texto, "mando",
                                  detalles=det)
            return self._base("openclaw-gateway", "Gateway", "gateway", True, "esperando", "Listo, esperando encargos",
                              "mando", detalles=det)
        if gw.estado == "draining":
            return self._base("openclaw-gateway", "Gateway", "gateway", True, "cargando", "Apagándose…", "mando",
                              detalles=det)
        desde = m.gw_arranque if m.gw_arranque and m.gw_listo is None else None
        texto = "Arrancando…" + (f" ({saneo.duracion((ahora - desde).total_seconds())})" if desde else "")
        return self._base("openclaw-gateway", "Gateway", "gateway", True, "cargando", texto, "mando", detalles=det,
                          desde=desde)

    def _ag_modelo(self, ahora: datetime, vivos: ocl.Vivos) -> dict:
        ll = self.clasif.llama_openclaw()
        e = self.llamas[8084]
        m = self.maquina
        det: dict = {"puerto": 8084, "alias": "qwen3.5-9b"}
        if ll:
            det["PID"] = ll.pid
        if m.mod_listos:
            det["carga típica"] = saneo.duracion(statistics.median(m.mod_listos) / 1000)
        base = ("modelo-openclaw", "Modelo de OpenClaw", "modelo")
        if m.modelo_cargando(ahora, vivos) and (ll is not None or m.mod_estado == "cargando"):
            return self._base(*base, True, "cargando", "Cargando el modelo en la GPU…", "cerebro",
                              m.progreso_carga(ahora), det, m.mod_t if m.mod_estado == "cargando" else None)
        if ll is None:
            return self._base(*base, False, "apagado", "Apagado · se enciende a demanda", "cerebro", detalles=det)
        if e.procesando:
            texto = "Generando texto" + (f" ({e.tokens} tokens)" if e.tokens else "")
            return self._base(*base, True, "trabajando", texto, "cerebro", detalles=det)
        return self._base(*base, True, "esperando", "Listo, esperando peticiones", "cerebro", detalles=det)

    def _ag_llm(self, puerto: int) -> dict:
        ll = self.clasif.llama_puerto(puerto)
        e = self.llamas[puerto]
        if puerto == 8080:
            base = ("llm-8080", "IA local (8080)", "modelo")
        else:
            base = ("llm-8082", "Modelo Pr3cise (8082)", "modelo")
        det: dict = {"puerto": puerto}
        if self._trading_usa(puerto):
            det["usado por"] = "bot de trading (compartido)"
        elif puerto == 8082:
            det["usado por"] = "rutina de Pr3cise"
        elif ll is not None and ll.de_bots:
            det["usado por"] = "bots de chat"
        elif self.clasif.puente:
            det["usado por"] = "chat IA local"
        if ll is None:
            return self._base(*base, False, "apagado", "Apagado", "cerebro", detalles=det)
        det["PID"] = ll.pid
        if puerto == 8082 and not self.clasif.rutina:
            det["aviso"] = "la rutina ya no corre y sigue encendido"
        if e.salud != "listo":
            return self._base(*base, True, "cargando", "Cargando el modelo…", "cerebro", detalles=det)
        if e.procesando:
            texto = "Generando texto" + (f" ({e.tokens} tokens)" if e.tokens else "")
            return self._base(*base, True, "trabajando", texto, "cerebro", detalles=det)
        return self._base(*base, True, "esperando", "Listo, esperando peticiones", "cerebro", detalles=det)

    def _ag_comfy(self) -> dict:
        c, pids = self.comfy, self.clasif.comfy
        det: dict = {"puerto": 8188}
        if pids:
            det["PID"] = pids[0]
        extra: dict = {}
        u = self.ultima
        if u:
            extra["ultima_imagen"] = {"id": u["id"], "hora": u["hora"], "pedido_por": u.get("pedido_por")}
            if isinstance(u.get("hora"), datetime):
                det["última imagen"] = saneo.hora(u["hora"])
        presente = bool(pids) or c.activo
        base = ("comfyui", "ComfyUI", "comfyui")
        if not presente:
            return self._base(*base, False, "apagado", "Apagado", "pintura", detalles=det, extra=extra)
        if not c.escucha:
            return self._base(*base, True, "cargando", "Arrancando ComfyUI…", "pintura", detalles=det, extra=extra)
        total = c.en_curso + c.pendientes
        det["en cola"] = total
        extra["en_cola"] = total
        if c.en_curso > 0:
            pedido = self.pedido_actual()
            if pedido:
                det["pedido por"] = pedido
                extra["pedido_por"] = pedido
            if c.prompt:
                extra["prompt"] = c.prompt
                texto = _con_cita("Pintando: ", c.prompt, f" · {total} en cola" if total > 1 else "")
            else:
                texto = f"Generando imagen ({total} en cola)"
            return self._base(*base, True, "trabajando", texto, "pintura", detalles=det, extra=extra)
        if total > 0:
            return self._base(*base, True, "trabajando", f"Imágenes en cola: {total}", "pintura", detalles=det,
                              extra=extra)
        if c.error:
            return self._base(*base, True, "error", "No responde bien", "pintura", detalles=det, extra=extra)
        return self._base(*base, True, "esperando", "Esperando encargos", "pintura", detalles=det, extra=extra)

    def _proxima_rutina(self) -> datetime | None:
        fechas = []
        for clave in ("diaria", "tarde"):
            p = (self.tareas.get(clave) or {}).get("proxima")
            if isinstance(p, str):
                try:
                    fechas.append(datetime.fromisoformat(p).astimezone())
                except ValueError:
                    pass
        return min(fechas) if fechas else None

    def _ag_rutina(self, ahora: datetime) -> dict:
        pids = self.clasif.rutina
        r = self.rutina or {}
        ult = r.get("ultima") if isinstance(r.get("ultima"), dict) else None
        det: dict = {}
        prox = self._proxima_rutina()
        if prox:
            det["próxima"] = saneo.fecha_corta(prox, ahora)
        if ult and ult.get("inicio"):
            det["última"] = f"{str(ult['inicio'])[:5]} · {ult.get('resultado') or '?'}"
        base = ("rutina-pr3cise", "Rutina Pr3cise", "rutina")
        if not pids:
            texto = f"Durmiendo · próxima {saneo.fecha_corta(prox, ahora)}" if prox else "Durmiendo"
            return self._base(*base, False, "dormido", texto, "descanso", detalles=det)
        det["PID"] = pids[0]
        en_curso = bool(ult and ult.get("resultado") == "sin_terminar" and r.get("log") == ahora.date().isoformat())
        desde = None
        if en_curso and ult.get("inicio"):
            try:
                h = datetime.strptime(ult["inicio"], "%H:%M:%S").time()
                desde = datetime.combine(ahora.date(), h).astimezone()
                det["en marcha"] = saneo.duracion((ahora - desde).total_seconds())
            except ValueError:
                pass
        etapa = ult.get("ultima_etapa") if en_curso else None
        if etapa and etapa in NOMBRES_ETAPA:
            lista = list(pr3cise.ETAPAS) if (pr3cise and ult.get("tipo") == "completa") else list(ETAPAS_TARDE)
            progreso = round((lista.index(etapa) + 0.5) / len(lista), 2) if etapa in lista else None
            det["tipo"] = ult.get("tipo")
            return self._base(*base, True, "trabajando", f"Etapa: {NOMBRES_ETAPA[etapa]}", "captacion", progreso,
                              det, desde)
        texto = "Rutina en marcha" if etapa else "Arrancando la rutina…"
        return self._base(*base, True, "trabajando", texto, "captacion", detalles=det, desde=desde)

    def _ag_bots(self) -> dict:
        pids = self.clasif.bots
        base = ("bots-chat", "Bots de chat", "bots")
        if not pids:
            return self._base(*base, False, "apagado", "Apagado", "bots")
        det: dict = {"PID": pids[0]}
        ll = self.clasif.llama_puerto(8080)
        e = self.llamas[8080]
        if ll is not None and ll.de_bots:
            det["modelo"] = "IA local 8080"
            if e.procesando:
                return self._base(*base, True, "trabajando", "Escribiendo con la IA local", "bots", detalles=det)
            if e.salud != "listo":
                return self._base(*base, True, "cargando", "Cargando su modelo…", "bots", detalles=det)
        return self._base(*base, True, "esperando", "Atendiendo el chat de bots", "bots", detalles=det)

    def _ag_vigilante(self, ahora: datetime) -> dict:
        v = self.vig or {}
        pids = self.clasif.vigilante
        base = ("vigilante", "Vigilante", "vigilante")
        det: dict = {}
        if pids:
            det["PID"] = pids[0]
        if v.get("pausado"):
            det["pausado"] = True
        ultima = v.get("ultima_tarea") if isinstance(v.get("ultima_tarea"), dict) else {}
        ultima_id = saneo.ident(ultima.get("id"), R_ID)
        if ultima_id:
            resultado = saneo.ident(ultima.get("resultado"), re.compile(r"[a-z_]{1,30}"), 30) or "?"
            det["última tarea"] = f"{ultima_id} · {resultado}"
        prox_id = saneo.ident(v.get("proxima_id"), R_ID)
        prox_cuando = v.get("proxima_cuando") if isinstance(v.get("proxima_cuando"), datetime) else None
        if prox_id or prox_cuando:
            det["próxima"] = " ".join(x for x in (prox_id, saneo.fecha_corta(prox_cuando, ahora) if prox_cuando
                                                 else None) if x)
        presente = bool(pids) or v.get("vivo") is True
        if not presente:
            texto = "Apagado" if v.get("existe") else "Apagado (no instalado)"
            return self._base(*base, False, "apagado", texto, "puerta", detalles=det)
        estado_v = v.get("estado")
        if estado_v not in ESTADOS_VIGILANTE and estado_v not in ("detenido", "desconocido"):
            estado_v = "desconocido"
        det["estado"] = estado_v
        tarea = saneo.ident(v.get("tarea_actual"), R_ID)
        if tarea:
            det["tarea"] = tarea
            return self._base(*base, True, "trabajando", f"Vigilando la tarea {tarea}", "puerta", detalles=det)
        if v.get("pausado"):
            return self._base(*base, True, "dormido", "En pausa", "puerta", detalles=det)
        if estado_v == "detenido":  # hay proceso pero no hay latido reciente
            estado, texto = ("error", "No da señales de vida") if v.get("existe") and v.get("latido") \
                else ("cargando", "Arrancando…")
            return self._base(*base, True, estado, texto, "puerta", detalles=det)
        estado, texto = ESTADOS_VIGILANTE.get(estado_v, ("esperando", "Vigilando"))
        return self._base(*base, True, estado, texto, "puerta", detalles=det)

    def _ag_panel(self) -> dict:
        pids = self.clasif.panel
        base = ("panel", "Panel de revisión", "panel")
        imagenes = self.clasif.panel_imagen
        if imagenes:  # «Imagen directa»: el panel lanzó generar_imagen (no es cosa de un agente)
            h = imagenes[0]
            det = {"puerto": 8195, "PID imagen": h.pid}
            if pids:
                det["PID"] = pids[0]
            v = self._info_video(h)
            extra = None
            texto = "Imagen directa: generando"
            if v is not None:
                _, _, det_v, video = v
                det.update(det_v)
                extra = {"video": video}
                if video.get("prompt"):
                    texto = _con_cita("Imagen directa: ", video["prompt"], "")
            return self._base(*base, True, "trabajando", texto, "pintura", detalles=det, extra=extra)
        if not pids:
            return self._base(*base, False, "apagado", "Apagado", "puerta", detalles={"puerto": 8195})
        return self._base(*base, True, "esperando", "Abierto en 127.0.0.1:8195", "puerta",
                          detalles={"puerto": 8195, "PID": pids[0]})

    def _pintando_para(self, quien: str) -> str | None:
        """Extracto del prompt si ComfyUI está pintando AHORA algo pedido por `quien` ("" si no se sabe)."""
        if self.pedido_actual() != quien:
            return None
        return self.comfy.prompt or ""

    def _ag_journi(self) -> dict:
        c = self.clasif
        pids = c.journi + c.journi_puntual
        base = ("journi-imagenes", "Journi · imágenes", "otro")
        det: dict = {"qué hace": "ilustra el guide de Journi y lo sube"}
        if not pids:
            return self._base(*base, False, "apagado", "Apagado", "descanso", detalles=det)
        det["PID"] = pids[0]
        try:
            if self.f is not None and procesos.PUERTO_JOURNI in self.f.puertos_pid():
                det["puente"] = f"127.0.0.1:{procesos.PUERTO_JOURNI}"
        except Exception:  # noqa: BLE001
            pass
        prompt = self._pintando_para(ci.JOURNI)
        if prompt is not None:
            texto = _con_cita("Ilustrando: ", prompt, "") if prompt else "Ilustrando el guide con ComfyUI"
            return self._base(*base, True, "trabajando", texto, "pintura", detalles=det,
                              extra={"prompt": prompt} if prompt else None)
        if c.journi_puntual:
            return self._base(*base, True, "trabajando", "Ilustrando artículos del guide", "pintura", detalles=det)
        return self._base(*base, True, "esperando", "Esperando: repasa el guide cada 30 min", "descanso",
                          detalles=det)

    def _ag_herramienta(self, id_: str) -> dict:
        """Estudio Z-Image, Panel de workflows y el generador local: solo mientras están abiertos."""
        c = self.clasif
        nombre, pids, quien, puerto = {
            "estudio-zimage": ("Estudio Z-Image", c.estudio, ci.ESTUDIO, procesos.PUERTO_ESTUDIO),
            "panel-workflows": ("Panel de workflows", c.panel_wf, ci.PANEL_WF, procesos.PUERTO_PANEL_WF),
            "generador-local": ("Generador local", c.generador, ci.GENERADOR, None),
        }[id_]
        det: dict = {"PID": pids[0]} if pids else {}
        if puerto:
            det["puerto"] = puerto
        prompt = self._pintando_para(quien)
        if prompt is not None:
            texto = _con_cita("Pintando: ", prompt, "") if prompt else "Pintando con ComfyUI"
            return self._base(id_, nombre, "otro", True, "trabajando", texto, "pintura", detalles=det,
                              extra={"prompt": prompt} if prompt else None)
        if puerto is None:
            return self._base(id_, nombre, "otro", True, "trabajando", "Generando una imagen", "pintura", detalles=det)
        return self._base(id_, nombre, "otro", True, "esperando", f"Abierto en 127.0.0.1:{puerto}", "descanso",
                          detalles=det)

    def _ag_claude(self) -> dict:
        n, app, k = len(self.clasif.claude_code), bool(self.clasif.claude_app), self.claude_activas
        det = {"sesiones": n, "trabajando": k, "app": "abierta" if app else "cerrada"}
        base = ("claude", "Claude", "claude")
        if n == 0 and not app:
            return self._base(*base, False, "apagado", "Cerrado", "claude", detalles=det)
        if n == 0:
            return self._base(*base, True, "esperando", "App abierta, sin sesiones de código", "claude", detalles=det)
        if k > 0:
            texto = "Trabajando en una sesión" if n == 1 else f"Trabajando en {k} de {n} sesiones"
            return self._base(*base, True, "trabajando", texto, "claude", detalles=det)
        texto = "Una sesión abierta, esperando" if n == 1 else f"{n} sesiones abiertas, esperando"
        return self._base(*base, True, "esperando", texto, "claude", detalles=det)

    def _ia_trading(self) -> tuple[str | None, int | None]:
        """IA local que usaría el bot de trading: su servidor propio o, si no hay, el primero de los
        compartibles que esté encendido (el bot sigue el mismo orden)."""
        c = self.clasif
        for l in c.llamas:
            if l.de_trading or (not l.openclaw and l.puerto == PUERTO_IA_TRADING):
                return "propia", l.puerto or PUERTO_IA_TRADING
        for p in PUERTOS_IA_COMPARTIDA:
            if (c.llama_openclaw() if p == 8084 else c.llama_puerto(p)) is not None:
                return "compartida", p
        return None, None

    def _trading_clasifica(self) -> bool:
        """¿Está clasificando? Subió su contador hace poco, o tiene cola y el servidor compartido que usaría
        está generando (salvo el 8082 con la rutina de Pr3cise en marcha: entonces es de la rutina)."""
        t = self.trading
        if t.ultima_ia is not None and time.monotonic() - t.ultima_ia < TRADING_RECIENTE_S:
            return True
        modo, puerto = self._ia_trading()
        if not t.cola_ia or modo != "compartida" or (puerto == 8082 and self.clasif.rutina):
            return False
        e = self.llamas.get(puerto)
        return bool(e and e.procesando)

    def _trading_usa(self, puerto: int) -> bool:
        """¿El bot de trading está usando ahora el llama-server de ese puerto?"""
        if not (self.clasif.trading and self.trading.vivo and self._trading_clasifica()):
            return False
        return self._ia_trading() == ("compartida", puerto)

    def _ag_trading(self) -> dict:
        base = ("bot-trading", "Bot de trading", "otro")
        pids = self.clasif.trading
        det: dict = {"web": URL_TRADING.removeprefix("http://")}
        if not pids:
            self._trading_visto = None
            return self._base(*base, False, "apagado", "Apagado", "trading", detalles=det)
        det["PID"] = pids[0]
        ahora = time.monotonic()
        if self._trading_visto is None or self._trading_visto[0] != pids[0]:
            self._trading_visto = (pids[0], ahora)
        t = self.trading
        if not t.vivo:
            if ahora - self._trading_visto[1] < TRADING_ARRANQUE_S:
                return self._base(*base, True, "cargando", "Arrancando fuentes y web…", "trading", detalles=det)
            return self._base(*base, True, "error", "No responde en " + det["web"], "trading", detalles=det)
        modo, puerto = self._ia_trading()
        if t.feeds is not None:
            det["feeds"] = f"{_miles(t.feeds - (t.feeds_fallan or 0))} ok · {_miles(t.feeds_fallan or 0)} fallan"
        if t.directas:
            det["fuentes directas"] = f"{t.directas_ok}/{t.directas} responden"
        det["noticias última hora"] = t.noticias_h
        det["relevantes última hora"] = t.relevantes_h
        det["IA local"] = f"{modo} ({puerto})" if modo else "ninguna encendida"
        det["en cola de la IA"] = t.cola_ia
        det["clasificadas por la IA"] = t.hechas_ia
        if t.mercado_ok is False:
            det["mercado"] = "con errores"
        det["fase"] = t.fase
        if self._trading_clasifica():
            texto = "Clasificando noticias con la IA" + (f" ({puerto})" if puerto else "")
            if t.cola_ia:
                texto += f" · {_miles(t.cola_ia)} en cola"
            return self._base(*base, True, "trabajando", texto, "trading", detalles=det)
        if t.cola_ia:
            espera = "esperando a la IA local" if modo else "sin IA local libre"
            return self._base(*base, True, "esperando", f"{_miles(t.cola_ia)} noticias {espera}", "trading",
                              detalles=det)
        texto = f"Vigilando {_miles(t.feeds)} fuentes" if t.feeds else "Vigilando el mercado"
        if t.noticias_h is not None:
            texto += f" · {_miles(t.noticias_h)} noticias/h"
        return self._base(*base, True, "esperando", texto, "trading", detalles=det)

    def _ag_extra(self, ex: Extra) -> dict:
        pids = self.clasif.extras.get(ex.id, [])
        if not pids:
            return self._base(ex.id, ex.nombre, "otro", False, "apagado", "Apagado", ex.estacion)
        texto = "En marcha" + (f" ({len(pids)} procesos)" if len(pids) > 1 else "")
        return self._base(ex.id, ex.nombre, "otro", True, "trabajando", texto, ex.estacion, detalles={"PID": pids[0]})

    # ---------------------------------------------------------------- feed por transiciones
    def _transiciones(self, agentes: list[dict], ahora: datetime) -> list[dict]:
        feed: list[dict] = []

        def ev(id_: str, texto: str, nivel: str = "info") -> None:
            feed.append({"t": saneo.iso(ahora), "agente": id_, "texto": saneo.limpiar(texto, saneo.MAX_EVENTO),
                         "nivel": nivel})
        actuales = {a["id"] for a in agentes}
        for id_, p in self.previos.items():
            if id_ in IDS_DINAMICOS and id_ not in actuales:
                ev(id_, f"Se cierra {p['nombre']}")
        for a in agentes:
            p = self.previos.get(a["id"])
            if p is None:
                if a["id"] in IDS_DINAMICOS:
                    ev(a["id"], f"Se abre {a['nombre']}")
                continue
            id_, nombre = a["id"], a["nombre"]
            if a["estado"] == "error" and p["estado"] != "error" and a["actividad"].startswith("Sin datos"):
                ev(id_, f"{nombre}: no se puede leer su estado", "aviso")
                continue
            if id_ in ("openclaw-asistente", "openclaw-autonomo", "modelo-openclaw"):
                continue  # los cuenta el log de OpenClaw
            if id_ == "claude":
                n0, n1 = p["detalles"].get("sesiones", 0), a["detalles"].get("sesiones", 0)
                if isinstance(n0, int) and isinstance(n1, int) and n1 != n0:
                    ev(id_, "Se abre una sesión de Claude" if n1 > n0 else "Se cierra una sesión de Claude")
                continue
            if a["presente"] != p["presente"]:
                if id_ == "openclaw-gateway" and a["presente"]:
                    continue  # «Arrancando el gateway» ya sale del log
                if id_ == "rutina-pr3cise":
                    ev(id_, "Empieza la rutina de Pr3cise" if a["presente"] else "Termina la rutina de Pr3cise",
                       "info" if a["presente"] else "ok")
                else:
                    ev(id_, f"{nombre} se enciende" if a["presente"] else f"{nombre} se apaga",
                       "info" if a["presente"] else ("aviso" if id_ == "openclaw-gateway" else "info"))
                continue
            if id_ == "comfyui":
                pass  # «empieza/terminó una imagen» los genera la lectura de la cola y del historial
            elif id_ == "rutina-pr3cise":
                if a["actividad"] != p["actividad"] and a["actividad"].startswith("Etapa: "):
                    ev(id_, f"Rutina Pr3cise · {a['actividad'][7:]}")
            elif id_ == "vigilante":
                t0, t1 = p["detalles"].get("tarea"), a["detalles"].get("tarea")
                if t1 and t1 != t0:
                    ev(id_, f"El vigilante lanza la tarea {t1}")
                elif t0 and not t1:
                    ev(id_, f"Termina la tarea {t0}", "ok")
                elif a["estado"] != p["estado"] and a["estado"] == "error":
                    ev(id_, f"Vigilante: {a['actividad']}", "error")
        return feed
