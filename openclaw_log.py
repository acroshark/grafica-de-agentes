"""Log del gateway de OpenClaw: lectura incremental, parseo estricto y máquina de estados.

Ruta: %TEMP%\\openclaw\\openclaw-AAAA-MM-DD.log (fecha local, JSON por línea, rota a diario).

Reglas de privacidad (el log contiene respuestas del modelo, rutas y parámetros de herramientas):
- Solo se usan las líneas con subsistema ('{"subsystem":...}' en el campo "0") y las líneas
  "[tools] X failed:"; la salida del CLI (respuestas del modelo, tablas...) se descarta entera.
- De cada línea se guardan SOLO los grupos que capturan las regex (UUID, ids, números, enums).
  Campos como lastAssistant=, raw_params=, errorMessage= o rutas nunca salen de aquí.
- Los textos del feed son plantillas fijas con esos identificadores.
"""
from __future__ import annotations

import json
import os
import re
import statistics
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import saneo

# --------------------------------------------------------------------------- regex

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
AG = r"agent:([a-z0-9_-]{1,40}):([A-Za-z0-9:._-]{1,120})"
SID = r"([A-Za-z0-9._:-]{1,120})"

R_UUID = re.compile(UUID)
R_SID = re.compile(SID)
R_TRAZA = re.compile(r"[0-9a-f]{16,64}")
R_CLAVE_AG = re.compile(AG)

R_CHAT_SEND = re.compile(r"^⇄ res ✓ chat\.send \d{1,9}ms runId=(" + UUID + ")")
R_AGENT_OK = re.compile(r"^⇄ res ✓ agent \d{1,9}ms runId=(" + UUID + ")")
R_AGENT_ERR = re.compile(r"^⇄ res ✗ agent errorCode=([A-Z_]{1,40}) ")
R_RUNID = re.compile(r" runId=(" + UUID + ")")
R_WEBCHAT = re.compile(r"^webchat (connected|disconnected) ")
R_CONN = re.compile(r" conn=(" + UUID + ")")
R_PREP = re.compile(r"^\[trace:embedded-run\] prep stages: runId=(" + UUID + r") sessionId=" + SID + r" phase=([\w-]{1,40})")
R_HITO = re.compile(r"^agent turn milestone runId=(" + UUID + r") sessionId=" + SID + r" sessionKey=" + AG +
                    r" milestone=(\w{1,40})")
R_MODELO_OK = re.compile(r"^\[model-fetch\] response provider=([\w.-]{1,40}) api=[\w.-]{1,40} model=([\w.-]{1,60}) "
                         r"status=(\d{3}) elapsedMs=(\d{1,9})")
R_MODELO_ERR = re.compile(r"^\[model-fetch\] error provider=([\w.-]{1,40}) api=[\w.-]{1,40} model=([\w.-]{1,60}) "
                          r"elapsedMs=(\d{1,9})")
R_REINTENTO = re.compile(r"^transient same-model retry (\d{1,3})/(\d{1,3}) for \S{1,120} reason=(\w{1,40})")
R_TOOL = re.compile(r"^\[tools\] ([A-Za-z0-9_.-]{1,40}) failed: ")
R_BLOQUEO = re.compile(r"^(stalled|stuck|long-running) session: sessionId=" + SID + r" sessionKey=" + AG +
                       r" state=(\w{1,40}) age=(\d{1,9})s queueDepth=(\d{1,6}) reason=(\w{1,60})")
R_B_KIND = re.compile(r" activeWorkKind=(\w{1,40})")
R_B_TOOL = re.compile(r" activeTool=([A-Za-z0-9_.-]{1,40}) ")
R_LANE = re.compile(r"^lane task error: lane=(?:session:" + AG + r"|[\w-]{1,60}) durationMs=(\d{1,10})")
R_FIN_CLI = re.compile(r"^\[agent\] run (" + UUID + r") ended with stopReason=(\w{1,40})")
R_RECUP = re.compile(r"^main-session restart recovery terminal: session=" + AG + r" run=(" + UUID + r") status=(\w{1,40})")
R_MOD_ARRANCA = re.compile(r"^starting llama-cpp local service: ")
R_MOD_LISTO = re.compile(r"^llama-cpp local service ready: pid=(\d{1,7}) spawnMs=(\d{1,9}) readyMs=(\d{1,9})")
R_MOD_PARA = re.compile(r"^stopping local model service: reason=([\w-]{1,40})")
R_MOD_SALE = re.compile(r"^llama-cpp local service exited: code=(-?\d{1,10}|null)")
R_GW_ARRANCA = re.compile(r"^starting\.\.\.$")
R_GW_LISTO = re.compile(r"^gateway ready$")
R_ENUM = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,39}")

NIVELES = frozenset({"TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"})
MAX_LINEA = 65_536
MAX_MSG = 8_000

# --------------------------------------------------------------------------- textos fijos

AGENTES_OC = {"main": ("openclaw-asistente", "Asistente"), "autonomo": ("openclaw-autonomo", "Autónomo")}
ID_GATEWAY = "openclaw-gateway"
ID_MODELO = "modelo-openclaw"

HERRAMIENTAS = {
    "exec": "Ejecutando un comando",
    "read": "Leyendo un archivo",
    "write": "Escribiendo un archivo",
    "edit": "Editando un archivo",
    "ls": "Mirando una carpeta",
    "web_fetch": "Leyendo una web",
    "web_search": "Buscando en la web",
    "image": "Mirando una imagen",
}
ESTACION_SCRIPT = {"crear_video": "video", "generar_imagen": "video", "captacion": "captacion",
                   "leer_web": "web", "estado": "mando"}
MOTIVOS = {"timeout": "tiempo agotado", "rate_limit": "límite de peticiones", "overloaded": "modelo saturado",
           "network": "fallo de red", "context_overflow": "contexto lleno", "auth": "sin autorización",
           "billing": "sin saldo", "format": "respuesta mal formada", "unknown": "motivo desconocido"}
ORIGENES = {"chat": "chat web", "cli": "línea de comandos", "vigilante": "vigilante", "desconocido": "desconocido"}


def nombre_herramienta(tool: str | None) -> str | None:
    """Solo nombres conocidos; cualquier otro se muestra como «una herramienta»."""
    if tool is None:
        return None
    return tool if tool in HERRAMIENTAS else "una herramienta"


# --------------------------------------------------------------------------- parseo

@dataclass
class Evento:
    t: datetime
    tipo: str
    traza: str | None = None
    nivel: str | None = None
    d: dict = field(default_factory=dict)


def _tiempo(valor: object) -> datetime | None:
    if not isinstance(valor, str) or len(valor) > 40:
        return None
    try:
        dt = datetime.fromisoformat(valor)
    except ValueError:
        return None
    try:
        return dt.astimezone()  # a hora local (si viniera sin zona, se toma como local)
    except (OverflowError, OSError, ValueError):
        return None


def _uuid(valor: object) -> str | None:
    return saneo.ident(valor, R_UUID, 36)


def _enum(valor: object) -> str | None:
    return saneo.ident(valor, R_ENUM, 40)


def parsear_linea(linea: bytes | str) -> Evento | None:
    """Una línea del log → Evento (solo con grupos capturados por regex) o None."""
    try:
        if isinstance(linea, bytes):
            if len(linea) > MAX_LINEA:
                return None
            linea = linea.decode("utf-8", "replace")
        elif not isinstance(linea, str) or len(linea) > MAX_LINEA:
            return None
        linea = linea.strip()
        if not linea.startswith("{"):
            return None
        o = json.loads(linea)
    except (ValueError, RecursionError, UnicodeError):
        return None
    if not isinstance(o, dict):
        return None
    t = _tiempo(o.get("time"))
    if t is None:
        return None
    meta = o.get("_meta")
    nivel = meta.get("logLevelName") if isinstance(meta, dict) else None
    nivel = nivel if nivel in NIVELES else None
    traza = o.get("traceId")
    traza = traza if isinstance(traza, str) and R_TRAZA.fullmatch(traza) else None
    h0 = o.get("0")
    if isinstance(h0, str) and h0.startswith('{"subsystem"') and len(h0) < 400:
        try:
            cab = json.loads(h0)
        except (ValueError, RecursionError):
            return None
        sub = cab.get("subsystem") if isinstance(cab, dict) else None
        if not isinstance(sub, str):
            return None
        a1, a2 = o.get("1"), o.get("2")
        msg = a1 if isinstance(a1, str) else a2 if isinstance(a2, str) else ""
        obj = a1 if isinstance(a1, dict) else None
    elif isinstance(h0, str) and h0.startswith("[tools] "):
        if nivel not in ("WARN", "ERROR"):
            return None
        sub, msg, obj = None, h0, None
    else:
        return None  # salida del CLI (respuestas del modelo), tablas, cron {module:...}
    try:
        return _clasificar(t, traza, nivel, sub, msg[:MAX_MSG], obj)
    except (TypeError, ValueError, AttributeError):
        return None


def _ev(t, tipo, traza, nivel, **d) -> Evento:
    return Evento(t, tipo, traza, nivel, {k: v for k, v in d.items() if v is not None})


def _clasificar(t: datetime, traza, nivel, sub: str | None, msg: str, obj: dict | None) -> Evento | None:
    if sub is None:
        m = R_TOOL.match(msg)
        if not m:
            return None
        resto = msg[m.end():].split(" raw_params=", 1)[0][:300]
        if resto.startswith("exec denied") or "allowlist miss" in resto:
            cat = "denegada"
        elif resto.startswith("Path escapes sandbox root"):
            cat = "fuera_de_zona"
        else:
            cat = "error"
        return _ev(t, "tool_fallo", traza, nivel, tool=m.group(1), categoria=cat)

    if sub == "gateway/ws":
        m = R_CHAT_SEND.match(msg)
        if m:
            return _ev(t, "chat_send", traza, nivel, run=m.group(1))
        m = R_AGENT_OK.match(msg)
        if m:
            return _ev(t, "agent_ok", traza, nivel, run=m.group(1))
        m = R_AGENT_ERR.match(msg)
        if m:
            runs = R_RUNID.findall(msg)
            return _ev(t, "agent_err", traza, nivel, codigo=m.group(1), run=runs[-1] if runs else None)
        m = R_WEBCHAT.match(msg)
        if m:
            mc = R_CONN.search(msg[:400])
            return _ev(t, "webchat", traza, nivel, abierto=m.group(1) == "connected", conn=mc.group(1) if mc else None)
        return None

    if sub == "agent/embedded":
        if obj is not None:
            evento = obj.get("event")
            if evento == "embedded_run_agent_end":
                return _ev(t, "fin_intento", traza, nivel, run=_uuid(obj.get("runId")),
                           error=obj.get("isError") is True, motivo=_enum(obj.get("failoverReason")))
            if evento == "embedded_run_failover_decision" and obj.get("decision") == "surface_error":
                return _ev(t, "fallo_final", traza, nivel, run=_uuid(obj.get("runId")),
                           motivo=_enum(obj.get("failoverReason")))
            return None
        m = R_PREP.match(msg)
        if m:
            return _ev(t, "prep", traza, nivel, run=m.group(1), sesion=m.group(2))
        m = R_REINTENTO.match(msg)
        if m:
            return _ev(t, "reintento", traza, nivel, n=int(m.group(1)), total=int(m.group(2)), motivo=m.group(3))
        return None

    if sub == "auto-reply/agent-turn-timing":
        if obj is not None:
            run, ses, hito = _uuid(obj.get("runId")), saneo.ident(obj.get("sessionId"), R_SID, 120), \
                _enum(obj.get("milestone"))
            mk = R_CLAVE_AG.fullmatch(obj["sessionKey"]) if isinstance(obj.get("sessionKey"), str) \
                and len(obj["sessionKey"]) <= 170 else None
            if run and hito and mk:
                return _ev(t, "hito", traza, nivel, run=run, sesion=ses, agente=mk.group(1), clave=mk.group(2), hito=hito)
        m = R_HITO.match(msg)
        if m:
            return _ev(t, "hito", traza, nivel, run=m.group(1), sesion=m.group(2), agente=m.group(3),
                       clave=m.group(4), hito=m.group(5))
        return None

    if sub == "provider-transport-fetch":
        m = R_MODELO_OK.match(msg)
        if m:
            return _ev(t, "modelo_ok", traza, nivel, modelo=m.group(2), status=int(m.group(3)), ms=int(m.group(4)))
        m = R_MODELO_ERR.match(msg)
        if m:
            return _ev(t, "modelo_err", traza, nivel, modelo=m.group(2), ms=int(m.group(3)))
        return None

    if sub == "diagnostic":
        m = R_BLOQUEO.match(msg)
        if m:
            # Los campos estructurados van ANTES de lastAssistant= (texto del modelo): se corta ahí.
            estructurado = msg.split(" lastAssistant=", 1)[0][:2000]
            mk = R_B_KIND.search(estructurado)
            mt = R_B_TOOL.search(estructurado)
            return _ev(t, "bloqueo", traza, nivel, tipo_b=m.group(1), sesion=m.group(2), agente=m.group(3),
                       clave=m.group(4), estado=m.group(5), edad=int(m.group(6)), razon=m.group(8),
                       trabajo=mk.group(1) if mk else None, tool=mt.group(1) if mt else None)
        m = R_LANE.match(msg)
        if m:
            return _ev(t, "lane_error", traza, nivel, agente=m.group(1), clave=m.group(2))
        return None

    if sub == "agents/agent-command":
        m = R_FIN_CLI.match(msg)
        if m:
            return _ev(t, "fin_cli", traza, nivel, run=m.group(1), razon=m.group(2))
        return None

    if sub == "main-session-restart-recovery":
        m = R_RECUP.match(msg)
        if m:
            return _ev(t, "recuperacion", traza, nivel, agente=m.group(1), clave=m.group(2), run=m.group(3),
                       estado=m.group(4))
        return None

    if sub == "provider-local-service":
        if R_MOD_ARRANCA.match(msg):
            return _ev(t, "mod_arranca", traza, nivel)
        m = R_MOD_LISTO.match(msg)
        if m:
            return _ev(t, "mod_listo", traza, nivel, pid=int(m.group(1)), listo_ms=int(m.group(3)))
        m = R_MOD_PARA.match(msg)
        if m:
            return _ev(t, "mod_para", traza, nivel, razon=m.group(1))
        m = R_MOD_SALE.match(msg)
        if m:
            return _ev(t, "mod_sale", traza, nivel)
        return None

    if sub == "gateway":
        if R_GW_ARRANCA.match(msg):
            return _ev(t, "gw_arranca", traza, nivel)
        if R_GW_LISTO.match(msg):
            return _ev(t, "gw_listo", traza, nivel)
        return None
    return None


# --------------------------------------------------------------------------- lectura incremental

if os.name == "nt":
    import ctypes
    import ctypes.wintypes as _wt
    import msvcrt

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CreateFileW = _k32.CreateFileW
    _CreateFileW.argtypes = [_wt.LPCWSTR, _wt.DWORD, _wt.DWORD, ctypes.c_void_p, _wt.DWORD, _wt.DWORD, _wt.HANDLE]
    _CreateFileW.restype = _wt.HANDLE
    _CloseHandle = _k32.CloseHandle
    _CloseHandle.argtypes = [_wt.HANDLE]
    _INVALIDO = ctypes.c_void_p(-1).value


def abrir_compartido(ruta: Path):
    """open(ruta, "rb") pero compartiendo lectura, escritura Y BORRADO: mientras lo leemos, el
    gateway puede seguir escribiendo, renombrar (rotación) o borrar su log sin error.
    El open() de Python no comparte FILE_SHARE_DELETE."""
    if os.name != "nt":
        return open(ruta, "rb")
    # GENERIC_READ, FILE_SHARE_READ|WRITE|DELETE, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
    h = _CreateFileW(str(ruta), 0x80000000, 0x7, None, 3, 0x80, None)
    if not h or h == _INVALIDO:
        err = ctypes.get_last_error()
        raise OSError(err, "no se puede abrir el log", str(ruta.name))
    try:
        fd = msvcrt.open_osfhandle(h, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        _CloseHandle(h)
        raise
    return os.fdopen(fd, "rb")


class LectorLog:
    """Lee solo lo nuevo del log de hoy (offset en bytes). Abre (compartiendo borrado), lee
    (≤ max_ciclo) y CIERRA en cada ciclo: nunca estorba la rotación ni el borrado del gateway."""

    def __init__(self, directorio: Path, *, max_ciclo: int = 1_000_000, max_linea: int = MAX_LINEA,
                 bytes_arranque: int = 512 * 1024) -> None:
        self.dir = Path(directorio)
        self.max_ciclo = max_ciclo
        self.max_linea = max_linea
        self.bytes_arranque = bytes_arranque
        self.ruta: Path | None = None
        self.offset = 0
        self.ino: int | None = None
        self.resto = b""
        self.descartando = False
        self.iniciado = False

    def ruta_de(self, d: date) -> Path:
        return self.dir / f"openclaw-{d.isoformat()}.log"

    def leer(self, ahora: datetime) -> list[bytes]:
        """Líneas completas nuevas. La primera llamada lee el final de hoy (y el de ayer antes
        de la 01:00)."""
        if not self.iniciado:
            lineas, ok = self._arranque(ahora)
            # Si el log de hoy existe pero no se pudo leer (bloqueado), se reintenta el arranque en
            # el siguiente ciclo: si no, se leería desde el byte 0 un log que puede ser enorme.
            self.iniciado = ok
            return lineas
        lineas: list[bytes] = []
        hoy = self.ruta_de(ahora.date())
        if self.ruta != hoy and hoy.is_file():
            if self.ruta is not None:
                for _ in range(4):  # terminar el de ayer hasta EOF
                    nuevas = self._leer_nuevo()
                    lineas += nuevas
                    if not nuevas:
                        break
            self._fijar(hoy, 0)
        if self.ruta is None:
            ayer = self.ruta_de(ahora.date() - timedelta(days=1))
            if ayer.is_file():
                self._fijar(ayer, self._tam(ayer))
            return lineas
        lineas += self._leer_nuevo()
        return lineas

    # -- interno
    @staticmethod
    def _tam(ruta: Path) -> int:
        try:
            return os.stat(ruta).st_size
        except OSError:
            return 0

    def _fijar(self, ruta: Path, offset: int) -> None:
        self.ruta = ruta
        self.offset = offset
        self.resto = b""
        self.descartando = False
        try:
            self.ino = os.stat(ruta).st_ino
        except OSError:
            self.ino = None

    def _arranque(self, ahora: datetime) -> tuple[list[bytes], bool]:
        """(líneas, ok). ok=False si el log de hoy existe pero no se pudo leer."""
        lineas: list[bytes] = []
        hoy = self.ruta_de(ahora.date())
        ayer = self.ruta_de(ahora.date() - timedelta(days=1))
        if ahora.hour < 1 and ayer.is_file():
            lineas += self._cola(ayer) or []
        if hoy.is_file():
            cola = self._cola(hoy)
            if cola is None:
                self.ruta = None
                return [], False
            lineas += cola
        elif ayer.is_file() and self.ruta != ayer:
            self._fijar(ayer, self._tam(ayer))
        return lineas, True

    def _cola(self, ruta: Path) -> list[bytes] | None:
        """Últimos bytes_arranque bytes (sin la primera línea, que puede ir a medias). None si falla."""
        try:
            with abrir_compartido(ruta) as f:
                st = os.fstat(f.fileno())
                inicio = max(0, st.st_size - self.bytes_arranque)
                f.seek(inicio)
                datos = f.read(st.st_size - inicio)
        except OSError:
            return None
        self.ruta, self.offset, self.ino = ruta, inicio + len(datos), st.st_ino
        self.resto, self.descartando = b"", inicio > 0
        return self._trocear(datos)

    def _leer_nuevo(self) -> list[bytes]:
        if self.ruta is None:
            return []
        try:
            st = os.stat(self.ruta)
        except OSError:
            return []  # borrado (limpieza de 24 h) o aún no existe
        if (self.ino is not None and st.st_ino != self.ino) or st.st_size < self.offset:
            self.offset, self.resto, self.descartando = 0, b"", False  # rotación o truncado
        self.ino = st.st_ino
        if st.st_size == self.offset:
            return []
        try:
            with abrir_compartido(self.ruta) as f:
                f.seek(self.offset)
                datos = f.read(min(st.st_size - self.offset, self.max_ciclo))
        except OSError:
            return []
        self.offset += len(datos)
        return self._trocear(datos)

    def _trocear(self, datos: bytes) -> list[bytes]:
        partes = (self.resto + datos).split(b"\n")
        self.resto = partes.pop()
        res = []
        for p in partes:
            if self.descartando:  # cola de una línea demasiado larga (o parcial al arrancar)
                self.descartando = False
                continue
            if len(p) > self.max_linea:
                continue
            if p.strip():
                res.append(p)
        if len(self.resto) > self.max_linea:
            self.resto, self.descartando = b"", True
        return res


# --------------------------------------------------------------------------- máquina de estados

@dataclass
class Vivos:
    """Lo que se ve AHORA fuera del log (procesos y sondas HTTP)."""
    gateway: bool = False
    cli: dict = field(default_factory=dict)       # agente → procesos.Cli
    hijos: dict = field(default_factory=dict)     # agente → procesos.Hijo
    modelo_proceso: bool = False
    modelo_salud: str | None = None               # "listo" | "cargando" | None
    procesando: bool = False
    tokens: int | None = None


@dataclass
class EstadoAgente:
    agente: str
    activa: bool = False
    run: str | None = None
    origen: str | None = None
    tarea: str | None = None
    inicio: datetime | None = None
    ultimo: datetime | None = None
    modelo_visto: bool = False
    ult_tipo: str | None = None
    herramienta: str | None = None
    llamadas: int = 0
    bloqueo: dict | None = None
    resultado: str | None = None
    fin: datetime | None = None
    cli_visto: bool = False
    cli_pid: int | None = None
    hijo_visto: tuple | None = None


class _Acotado(OrderedDict):
    def __init__(self, maximo: int = 500) -> None:
        super().__init__()
        self.maximo = maximo

    def poner(self, k, v) -> None:
        if k is None:
            return
        self[k] = v
        self.move_to_end(k)
        while len(self) > self.maximo:
            self.popitem(last=False)


SEG_BLOQUEO = 45
SEG_FIN_TRAS_MODELO = 20
SEG_FIN_SIN_MODELO = 300
SEG_ERROR_VISIBLE = 90


class MaquinaOpenClaw:
    def __init__(self) -> None:
        self.estados = {ag: EstadoAgente(ag) for ag in AGENTES_OC}
        self.por_sesion = _Acotado()
        self.por_traza = _Acotado()
        self.por_run = _Acotado()
        self.terminados = _Acotado()
        # servicio de modelo (según el log)
        self.mod_estado = "apagado"
        self.mod_t: datetime | None = None
        self.mod_pid: int | None = None
        self.mod_listos: deque = deque(maxlen=8)
        self.ultimo_procesando: datetime | None = None
        # gateway (según el log)
        self.gw_arranque: datetime | None = None
        self.gw_listo: datetime | None = None
        self.webchats: set = set()

    # -- utilidades
    @staticmethod
    def id_de(agente: str | None) -> str:
        return AGENTES_OC[agente][0] if agente in AGENTES_OC else ID_GATEWAY

    @staticmethod
    def nombre_de(agente: str | None) -> str:
        return AGENTES_OC[agente][1] if agente in AGENTES_OC else "OpenClaw"

    def _feed(self, t: datetime, agente: str | None, texto: str, nivel: str = "info", id_: str | None = None) -> dict:
        return {"t": saneo.iso(t), "agente": id_ or self.id_de(agente), "texto": saneo.limpiar(texto, saneo.MAX_EVENTO),
                "nivel": nivel}

    def aprender(self, ev: Evento) -> None:
        """Primera pasada del arranque: solo mapas sesión/traza/run → agente (con sessionKey)."""
        ag = ev.d.get("agente")
        if ag in AGENTES_OC:
            self.por_sesion.poner(ev.d.get("sesion"), ag)
            self.por_traza.poner(ev.traza, ag)
            self.por_run.poner(ev.d.get("run"), ag)

    def _atribuir(self, ev: Evento, vivos: Vivos | None) -> str | None:
        d = ev.d
        ag = d.get("agente")
        if ag is not None:
            if ag not in AGENTES_OC:
                return None
            anterior = self.por_run.get(d.get("run"))
            if anterior and anterior != ag:
                self._mover_run(d["run"], anterior, ag)
            self.aprender(ev)
            return ag
        ag = (self.por_sesion.get(d.get("sesion")) or self.por_run.get(d.get("run"))
              or self.por_traza.get(ev.traza))
        if ag is None and vivos is not None:
            candidatos = set(vivos.cli) | set(vivos.hijos)
            candidatos &= set(AGENTES_OC)
            if len(candidatos) == 1:
                ag = next(iter(candidatos))
        if ag is None and ev.tipo == "chat_send":
            ag = "main"
        if ag is not None:
            self.por_traza.poner(ev.traza, ag)
            self.por_run.poner(d.get("run"), ag)
            self.por_sesion.poner(d.get("sesion"), ag)
        return ag

    def _mover_run(self, run: str, de: str, a: str) -> None:
        """Un run atribuido por defecto (chat.send → main) resulta ser de otro agente."""
        origen, destino = self.estados.get(de), self.estados.get(a)
        if origen is None or destino is None or not origen.activa or origen.run != run:
            return
        for campo in ("activa", "run", "origen", "tarea", "inicio", "ultimo", "modelo_visto", "ult_tipo",
                      "herramienta", "llamadas", "bloqueo"):
            setattr(destino, campo, getattr(origen, campo))
        origen.activa, origen.run, origen.bloqueo = False, None, None

    def _iniciar(self, ag: str, run: str | None, t: datetime, origen: str) -> bool:
        """Marca una ejecución activa. True si es una ejecución NUEVA."""
        st = self.estados[ag]
        if run is not None and run in self.terminados:
            return False
        if st.activa and (run is None or st.run is None or st.run == run):
            st.run = st.run or run
            st.ultimo = max(st.ultimo or t, t)
            if st.origen == "desconocido" and origen != "desconocido":
                st.origen = origen
            return False
        st.activa, st.run, st.origen, st.inicio, st.ultimo = True, run, origen, t, t
        st.modelo_visto, st.ult_tipo, st.herramienta, st.llamadas, st.bloqueo = False, None, None, 0, None
        st.tarea = None
        return True

    def _terminar(self, ag: str, t: datetime, resultado: str | None, run: str | None = None) -> bool:
        st = self.estados[ag]
        if run is not None:
            if run in self.terminados:
                return False
            self.terminados.poner(run, True)
            if st.run is not None and st.run != run:
                return False
        if not st.activa:
            return False
        if st.run:
            self.terminados.poner(st.run, True)
        st.activa, st.resultado, st.fin, st.bloqueo = False, resultado, t, None
        return True

    # -- eventos del log
    def procesar(self, ev: Evento, vivos: Vivos | None = None) -> list[dict]:
        feed: list[dict] = []
        tipo, d, t = ev.tipo, ev.d, ev.t
        if tipo in ("mod_arranca", "mod_listo", "mod_para", "mod_sale", "gw_arranca", "gw_listo", "webchat"):
            return self._servicio(ev)
        ag = self._atribuir(ev, vivos)
        st = self.estados.get(ag) if ag else None
        nombre = self.nombre_de(ag)

        if tipo in ("chat_send", "agent_ok", "prep", "hito"):
            if st is None:
                if tipo == "agent_ok":
                    feed.append(self._feed(t, None, "Llega un encargo por la línea de comandos"))
                return feed
            origen = "chat" if tipo == "chat_send" else "cli" if tipo == "agent_ok" else "desconocido"
            nueva = self._iniciar(ag, d.get("run"), t, origen)
            if tipo == "hito" and st.activa and st.run == d.get("run"):
                if d.get("hito") == "tool_execution_started":
                    st.ult_tipo = "herramienta"
                elif d.get("hito") == "model_call_started":
                    st.ult_tipo = "modelo"
            if nueva and tipo == "chat_send":
                feed.append(self._feed(t, ag, f"{nombre} recibe un mensaje del chat"))
            elif nueva and tipo == "agent_ok":
                feed.append(self._feed(t, ag, f"{nombre} recibe un encargo"))
            elif nueva:
                feed.append(self._feed(t, ag, f"{nombre} empieza a trabajar"))
            return feed

        if tipo == "modelo_ok":
            if st is not None:
                self._iniciar(ag, None, t, "desconocido")
                st.llamadas += 1
                st.modelo_visto, st.ult_tipo = True, "modelo"
            return feed

        if tipo == "modelo_err":
            if st is not None and st.activa:
                st.ultimo = max(st.ultimo or t, t)
            texto = f"{nombre}: falló una llamada al modelo" if st else "Falló una llamada al modelo"
            feed.append(self._feed(t, ag, texto, "aviso", None if st else ID_MODELO))
            return feed

        if tipo == "reintento":
            feed.append(self._feed(t, ag, f"Reintento {d['n']}/{d['total']} de la llamada al modelo", "aviso",
                                   None if st else ID_MODELO))
            return feed

        if tipo == "tool_fallo":
            tool = d.get("tool") if d.get("tool") in HERRAMIENTAS else None  # otro nombre: no se muestra
            if st is not None:
                st.herramienta = tool
                if st.activa:
                    st.ultimo = max(st.ultimo or t, t)
            cat = d.get("categoria")
            entre = f" ({tool})" if tool else ""
            if cat == "denegada":
                feed.append(self._feed(t, ag, f"{nombre}: comando denegado{entre}", "aviso"))
            elif cat == "fuera_de_zona":
                feed.append(self._feed(t, ag, f"{nombre}: ruta fuera de su zona{entre}", "aviso"))
            else:
                texto = f"{nombre}: falló la herramienta {tool}" if tool else f"{nombre}: falló una herramienta"
                feed.append(self._feed(t, ag, texto, "error"))
            return feed

        if tipo == "bloqueo":
            if st is None:
                return feed
            if st.fin is not None and not st.activa and (t - st.fin).total_seconds() < 35:
                return feed  # línea de bloqueo rezagada justo tras el final
            self._iniciar(ag, None, t, "desconocido")
            previo = st.bloqueo
            tool = d.get("tool")
            st.bloqueo = {"t": t, "trabajo": d.get("trabajo"), "tool": tool, "razon": d.get("razon"), "edad": d.get("edad")}
            if d.get("trabajo") == "tool_call" and tool:
                st.herramienta = tool if tool in HERRAMIENTAS else None
            nuevo = (previo is None or (t - previo["t"]).total_seconds() > 90 or previo.get("tool") != tool
                     or previo.get("trabajo") != d.get("trabajo"))
            if nuevo:
                if d.get("trabajo") == "tool_call" and tool == "exec" and ag == "main":
                    feed.append(self._feed(t, ag, f"{nombre} espera tu permiso para ejecutar un comando", "aviso"))
                else:
                    feed.append(self._feed(t, ag, f"{nombre} lleva {saneo.duracion(d.get('edad'))} sin avanzar", "aviso"))
            return feed

        if tipo == "fin_intento":
            if d.get("error") and st is not None:
                motivo = MOTIVOS.get(d.get("motivo"), "error")  # solo textos fijos, nunca el valor del log
                feed.append(self._feed(t, ag, f"{nombre}: intento fallido ({motivo})", "aviso"))
            return feed

        if tipo in ("fallo_final", "lane_error", "agent_err"):
            if st is not None and self._terminar(ag, t, "error", d.get("run")):
                feed.append(self._feed(t, ag, f"{nombre} terminó con error", "error"))
            elif st is None and d.get("run"):
                self.terminados.poner(d["run"], True)
            return feed

        if tipo == "fin_cli":
            razon = d.get("razon")
            resultado = "ok" if razon in ("stop", "end_turn", "completed") else \
                "interrumpida" if razon in ("aborted", "abort", "cancelled", "timeout") else "error"
            if st is not None and self._terminar(ag, t, resultado, d.get("run")):
                nivel = "ok" if resultado == "ok" else "aviso"
                feed.append(self._feed(t, ag, f"{nombre} terminó el encargo", nivel))
            elif d.get("run"):
                self.terminados.poner(d["run"], True)
            return feed

        if tipo == "recuperacion":
            resultado = "ok" if d.get("estado") in ("ok", "completed", "done", "succeeded") else "error"
            if st is not None and self._terminar(ag, t, resultado, d.get("run")):
                feed.append(self._feed(t, ag, f"{nombre}: sesión recuperada tras reinicio ({resultado})",
                                       "ok" if resultado == "ok" else "aviso"))
            return feed
        return feed

    def _servicio(self, ev: Evento) -> list[dict]:
        tipo, t, d = ev.tipo, ev.t, ev.d
        feed: list[dict] = []
        ag = self.por_traza.get(ev.traza)
        if ag in self.estados and self.estados[ag].activa:
            self.estados[ag].ultimo = max(self.estados[ag].ultimo or t, t)
        if tipo == "mod_arranca":
            self.mod_estado, self.mod_t, self.mod_pid = "cargando", t, None
            feed.append(self._feed(t, None, "Arrancando el modelo de OpenClaw", "info", ID_MODELO))
        elif tipo == "mod_listo":
            self.mod_estado, self.mod_t, self.mod_pid = "listo", t, d.get("pid")
            if isinstance(d.get("listo_ms"), int):
                self.mod_listos.append(d["listo_ms"])
                feed.append(self._feed(t, None, f"Modelo de OpenClaw listo en {saneo.duracion(d['listo_ms'] / 1000)}",
                                       "ok", ID_MODELO))
        elif tipo == "mod_para":
            self.mod_estado, self.mod_t = "parando", t
            if d.get("razon") == "idle":
                feed.append(self._feed(t, None, "Modelo apagado por inactividad", "info", ID_MODELO))
                for ag2, st in self.estados.items():
                    bloqueada = st.bloqueo is not None and (t - st.bloqueo["t"]).total_seconds() < SEG_BLOQUEO
                    if (st.activa and st.origen not in ("cli", "vigilante") and not st.cli_visto
                            and not st.hijo_visto and not bloqueada):
                        visto = st.modelo_visto
                        if self._terminar(ag2, st.ultimo or t, "ok" if visto else None):
                            texto = "terminó" if visto else "vuelve a descansar"
                            feed.append(self._feed(st.ultimo or t, ag2, f"{self.nombre_de(ag2)} {texto}",
                                                   "ok" if visto else "info"))
            elif d.get("razon") == "startup-failed":
                feed.append(self._feed(t, None, "El modelo de OpenClaw no pudo arrancar", "error", ID_MODELO))
            else:
                feed.append(self._feed(t, None, "Parando el modelo de OpenClaw", "info", ID_MODELO))
        elif tipo == "mod_sale":
            self.mod_estado, self.mod_t, self.mod_pid = "apagado", t, None
        elif tipo == "gw_arranca":
            self.gw_arranque, self.gw_listo = t, None
            self.webchats.clear()
            self.mod_estado = "apagado"
            for ag2 in self.estados:
                if self._terminar(ag2, t, "interrumpida"):
                    feed.append(self._feed(t, ag2, f"{self.nombre_de(ag2)} se detuvo: el gateway se reinicia", "aviso"))
            feed.append(self._feed(t, None, "Arrancando el gateway de OpenClaw", "info", ID_GATEWAY))
        elif tipo == "gw_listo":
            self.gw_listo = t
            feed.append(self._feed(t, None, "Gateway de OpenClaw listo", "ok", ID_GATEWAY))
        elif tipo == "webchat":
            conn = d.get("conn") or "?"
            if d.get("abierto"):
                self.webchats.add(conn)
                feed.append(self._feed(t, None, "Chat web abierto", "info", ID_GATEWAY))
            else:
                self.webchats.discard(conn)
                feed.append(self._feed(t, None, "Chat web cerrado", "info", ID_GATEWAY))
        return feed

    # -- reglas en vivo
    def modelo_cargando(self, ahora: datetime, vivos: Vivos) -> bool:
        if vivos.modelo_salud == "cargando":
            return True
        if vivos.modelo_proceso and vivos.modelo_salud is None:
            return True  # proceso vivo pero aún no escucha en el puerto
        if self.mod_estado == "cargando" and self.mod_t is not None:
            edad = (ahora - self.mod_t).total_seconds()
            return edad < 900 and (vivos.modelo_proceso or edad < 30) and vivos.modelo_salud != "listo"
        return False

    def progreso_carga(self, ahora: datetime) -> float | None:
        if self.mod_t is None or self.mod_estado != "cargando":
            return None
        esperado = statistics.median(self.mod_listos) / 1000 if self.mod_listos else 90.0
        return round(min(0.95, max(0.0, (ahora - self.mod_t).total_seconds() / max(esperado, 5.0))), 2)

    def evaluar(self, ahora: datetime, vivos: Vivos) -> list[dict]:
        feed: list[dict] = []
        if vivos.procesando:
            # Las respuestas rápidas del modelo no dejan línea [model-fetch] en el log: /slots sí lo ve.
            self.ultimo_procesando = ahora
            for st in self.estados.values():
                if st.activa:
                    st.modelo_visto = True
        cargando = self.modelo_cargando(ahora, vivos)
        for ag, st in self.estados.items():
            nombre = self.nombre_de(ag)
            cli = vivos.cli.get(ag)
            hijo = vivos.hijos.get(ag)
            if cli is not None:
                if st.cli_visto and st.cli_pid == cli.pid and not st.activa:
                    pass  # ese CLI ya escribió su línea de fin y está saliendo: no reabrir la ejecución
                else:
                    origen = "vigilante" if cli.tarea else "cli"
                    self._iniciar(ag, None, ahora, origen)
                    if not st.cli_visto or st.cli_pid != cli.pid:
                        extra = f" ({cli.tarea})" if cli.tarea else ""
                        feed.append(self._feed(ahora, ag, f"{nombre} empieza una tarea{extra}"))
                    st.cli_visto, st.cli_pid, st.tarea, st.ultimo, st.origen = True, cli.pid, cli.tarea, ahora, origen
            elif st.cli_visto:
                st.cli_visto, st.cli_pid = False, None
                if st.activa and self._terminar(ag, ahora, "ok"):
                    feed.append(self._feed(ahora, ag, f"{nombre} terminó el encargo", "ok"))
            if hijo is not None:
                clave = (hijo.pid, hijo.script)
                self._iniciar(ag, None, ahora, "desconocido")
                if st.hijo_visto != clave:
                    feed.append(self._feed(ahora, ag, f"{nombre} ejecuta {hijo.script}.py"))
                st.hijo_visto, st.ultimo, st.herramienta = clave, ahora, "exec"
            elif st.hijo_visto:
                feed.append(self._feed(ahora, ag, f"{nombre} acabó con {st.hijo_visto[1]}.py"))
                st.hijo_visto = None
                st.ultimo = ahora
            if not st.activa:
                continue
            if not vivos.gateway and cli is None:
                if self._terminar(ag, ahora, "interrumpida"):
                    feed.append(self._feed(ahora, ag, f"{nombre} se detuvo: el gateway está apagado", "aviso"))
                continue
            if cli is not None or hijo is not None:
                continue
            bloqueo_reciente = st.bloqueo is not None and (ahora - st.bloqueo["t"]).total_seconds() < SEG_BLOQUEO
            if bloqueo_reciente or cargando:
                continue
            ref = st.ultimo or st.inicio or ahora
            if st.modelo_visto and self.ultimo_procesando and self.ultimo_procesando > ref:
                ref = self.ultimo_procesando
            limite = SEG_FIN_TRAS_MODELO if st.modelo_visto else SEG_FIN_SIN_MODELO
            if (ahora - ref).total_seconds() > limite:
                if st.modelo_visto:
                    if self._terminar(ag, ref, "ok"):
                        texto = f"{nombre} terminó de responder" if st.origen == "chat" else f"{nombre} terminó"
                        feed.append(self._feed(ref, ag, texto, "ok"))
                else:  # no se vio trabajar al modelo: no se sabe cómo acabó
                    t_fin = min(ahora, ref + timedelta(seconds=limite))
                    if self._terminar(ag, t_fin, None):
                        feed.append(self._feed(t_fin, ag, f"{nombre} vuelve a descansar"))
        return feed

    def fase(self, ag: str, ahora: datetime, vivos: Vivos) -> dict:
        """estado, actividad, estacion, progreso, desde (sugerido) y detalles de un agente."""
        st = self.estados[ag]
        cli = vivos.cli.get(ag)
        hijo = vivos.hijos.get(ag)
        det: dict = {}
        if st.resultado and st.fin:
            det["último resultado"] = f"{st.resultado} {saneo.hora(st.fin)}"
        if not vivos.gateway and cli is None:
            return {"estado": "apagado", "actividad": "OpenClaw está apagado", "estacion": "descanso",
                    "progreso": None, "desde": None, "detalles": det}
        if not st.activa:
            if st.resultado == "error" and st.fin and (ahora - st.fin).total_seconds() < SEG_ERROR_VISIBLE:
                return {"estado": "error", "actividad": "El último encargo falló", "estacion": "descanso",
                        "progreso": None, "desde": st.fin, "detalles": det}
            actividad = f"Durmiendo · último encargo {saneo.hora(st.fin)}" if st.fin else "Durmiendo"
            return {"estado": "dormido", "actividad": actividad, "estacion": "descanso", "progreso": None,
                    "desde": st.fin, "detalles": det}

        det["encargo"] = ORIGENES.get(st.origen or "desconocido", "desconocido")
        if st.tarea:
            det["tarea"] = st.tarea
        if st.inicio:
            det["en marcha"] = saneo.duracion((ahora - st.inicio).total_seconds())
        if st.llamadas:
            det["llamadas al modelo"] = st.llamadas
        if st.herramienta:
            det["última herramienta"] = nombre_herramienta(st.herramienta)
        if cli is not None:
            det["PID"] = cli.pid
        bloqueo = st.bloqueo if st.bloqueo and (ahora - st.bloqueo["t"]).total_seconds() < SEG_BLOQUEO else None
        progreso = None
        if hijo is not None:
            det["PID herramienta"] = hijo.pid
            actividad = f"Ejecutando {hijo.script}.py" + (f" · {hijo.accion}" if hijo.accion else "")
            estado, estacion = "trabajando", ESTACION_SCRIPT.get(hijo.script, "taller")
        elif bloqueo and bloqueo.get("trabajo") == "tool_call":
            tool = bloqueo.get("tool")
            if tool == "exec" and ag == "main":
                estado, actividad, estacion = "esperando", "Esperando tu permiso para ejecutar", "mando"
            else:
                estado = "trabajando"
                actividad = HERRAMIENTAS.get(tool, "Usando una herramienta")
                estacion = "web" if tool in ("web_fetch", "web_search") else "taller"
        elif self.modelo_cargando(ahora, vivos):
            estado, actividad, estacion = "cargando", "Esperando a que cargue el modelo…", "cerebro"
            progreso = self.progreso_carga(ahora)
        elif vivos.procesando or (bloqueo and bloqueo.get("trabajo") == "model_call"):
            estado, actividad, estacion = "pensando", "Pensando…", "mando"
        elif st.ult_tipo == "herramienta":
            estado, estacion = "trabajando", "taller"
            actividad = HERRAMIENTAS.get(st.herramienta, "Usando una herramienta")
        elif st.ult_tipo == "modelo":
            estado, actividad, estacion = "pensando", "Pensando…", "mando"
        else:
            estado, actividad, estacion = "pensando", "Preparando el encargo…", "mando"
        return {"estado": estado, "actividad": actividad, "estacion": estacion, "progreso": progreso,
                "desde": None, "detalles": det}
