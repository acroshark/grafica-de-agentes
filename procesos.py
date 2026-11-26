"""Firmas de procesos: qué agente o servicio es cada proceso (a partir de su línea de comandos).

Función pura: clasificar(procesos) recibe una lista de objetos con pid, ppid, nombre y linea
(como sistema.Proceso) y devuelve una Clasificacion. De las líneas de comandos solo se
guardan grupos que capturan regex estrictas (nombre de script, agente, puerto...): nunca
argumentos libres (un CLI manual de OpenClaw puede llevar el prompt en --message).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

MAX_LINEA = 8000

EXES = frozenset({"python.exe", "pythonw.exe", "node.exe", "llama-server.exe", "claude.exe"})
EXES_PYTHON = frozenset({"python.exe", "pythonw.exe", "py.exe", "pyw.exe"})

RE_GATEWAY = re.compile(r'openclaw[\\/](?:dist[\\/]index\.js|openclaw\.mjs)"?\s+gateway(?:\s|$)', re.I)
RE_GATEWAY_HIJO = re.compile(r"--task-supervisor-child=\d+", re.I)
RE_CLI = re.compile(r'openclaw[\\/](?:openclaw\.mjs|dist[\\/]index\.js)"?\s+agent\b.*?--agent[\s=]"?([a-z0-9_-]{1,40})', re.I)
RE_CLI_SESION = re.compile(r'--session-key[\s=]"?([A-Za-z0-9:._-]{1,120})')
RE_FABRICA = re.compile(r'[\\/]OpenClaw[\\/]fabrica[\\/](crear_video|generar_imagen|leer_web|estado|captacion)\.py"?\s+'
                        r'.*?--ws[\s=](asistente|autonomo)\b', re.I)
RE_ACCION = re.compile(r"--accion[\s=](estado|diagnostico|oportunidades)\b")
RE_VIGILANTE = re.compile(r'[\\/]fabrica[\\/]vigilante\.py"?(?:\s|$)', re.I)
RE_PANEL = re.compile(r'[\\/]fabrica[\\/]panel\.py"?(?:\s|$)', re.I)
RE_COMFY = re.compile(r'python_embeded[\\/]python\.exe"?.*[\s"\\/]main\.py', re.I)
RE_WORKER = re.compile(r'(?:^|[\s"\\/])worker\.js(?=["\s]|$)', re.I)
RE_PUENTE = re.compile(r'(?:^|[\s"\\/])puente\.py(?=["\s]|$)', re.I)
RE_RUTINA = re.compile(r'(?:^|[\s"\\/])rutina_diaria\.py(?=["\s]|$)', re.I)
RE_PUERTO = re.compile(r'--port[\s=]"?(\d{2,5})')
RE_ALIAS_OPENCLAW = re.compile(r'(?:^|\s)--alias(?:\s+|=)"?qwen3\.5-9b"?(?=\s|$)', re.I)
RE_CLAUDE_CODE = re.compile(r"[\\/]claude-code[\\/][\d.]+[\\/]claude\.exe", re.I)
RE_CLAUDE_APP = re.compile(r'[\\/]WindowsApps[\\/]Claude_[^\\/]+[\\/]app[\\/]Claude\.exe"?\s*$', re.I)
RE_JOB = re.compile(r'--job[\s=]"?([a-z0-9][a-z0-9-]{0,39})(?=["\s]|$)')
# Herramientas de imágenes que usan ComfyUI (solo se guarda QUÉ herramienta es, nunca sus argumentos:
# el generador local lleva el prompt en la línea de comandos).
RE_JOURNI_RUTA = re.compile(r'Journi\.to[\\/]scripts[\\/]guide-imagenes[\\/]([A-Za-z0-9_-]{1,60})\.py"?(?:\s|$)',
                            re.I)
RE_JOURNI_NOMBRE = re.compile(r'(?:^|[\s"\\/])(sincronizar_imagenes|ilustrar_articulos)\.py(?=["\s]|$)', re.I)
RE_ESTUDIO = re.compile(r'herramientas[\\/]web[\\/]servidor\.py"?(?:\s|$)', re.I)
RE_PANEL_WF = re.compile(r'panel-workflows[\\/]servidor\.py"?(?:\s|$)', re.I)
RE_SERVIDOR_REL = re.compile(r'(?:^|[\s"])servidor\.py"?(?:\s|$)', re.I)   # «python servidor.py» (web.bat)
RE_GENERADOR = re.compile(r'(?:generador-local[\\/]|(?:^|[\s"]))generar_imagen\.py"?(?:\s|$)', re.I)
# Bot de trading fundamental: «python -X utf8 -m bot». «-m bot» es genérico, así que el grupo solo cuenta si
# alguno lleva la ruta de su venv (BotFundamental-runtime) o escucha en su puerto web (8765).
RE_TRADING = re.compile(r'(?:^|\s)-m\s+bot(?=\s|$)', re.I)
RE_TRADING_RUTA = re.compile(r'BotFundamental-runtime[\\/]', re.I)
RE_ALIAS_TRADING = re.compile(r'(?:^|\s)--alias(?:\s+|=)"?qwen-trading"?(?=\s|$)', re.I)
PUERTO_ESTUDIO, PUERTO_PANEL_WF, PUERTO_JOURNI, PUERTO_TRADING = 8191, 8190, 8189, 8765
PREFIJO_JOB_PANEL = "panel-img-"   # generar_imagen lanzado por la «Imagen directa» del panel

# Clave de sesión que pone el vigilante: auto-<id de tarea>-AAAAmmdd-HHMM
RE_CLAVE_VIGILANTE = re.compile(r"^auto-([a-z0-9][a-z0-9-]{0,39})-\d{8}-\d{4}$")

WS_A_AGENTE = {"asistente": "main", "autonomo": "autonomo"}


@dataclass
class Cli:
    pid: int
    agente: str               # id de agente de OpenClaw (main, autonomo...)
    tarea: str | None         # id de tarea del vigilante si la clave es auto-<id>-...


@dataclass
class Hijo:
    pid: int
    agente: str               # main | autonomo
    script: str               # crear_video | generar_imagen | leer_web | estado | captacion
    accion: str | None        # solo captacion: estado | diagnostico | oportunidades
    job: str | None = None    # --job <id> (regex estricta)
    ws: str | None = None     # asistente | autonomo


@dataclass
class Llama:
    pid: int
    puerto: int | None
    openclaw: bool
    de_bots: bool             # su padre es el worker.js de los bots
    de_trading: bool = False  # el servidor propio del bot de trading (alias qwen-trading)


@dataclass
class Clasificacion:
    gateway: list[int] = field(default_factory=list)      # 1 PID lógico (el hijo que sirve, si lo hay)
    cli: list[Cli] = field(default_factory=list)
    hijos: list[Hijo] = field(default_factory=list)
    llamas: list[Llama] = field(default_factory=list)
    bots: list[int] = field(default_factory=list)
    puente: list[int] = field(default_factory=list)
    comfy: list[int] = field(default_factory=list)
    rutina: list[int] = field(default_factory=list)
    vigilante: list[int] = field(default_factory=list)
    panel: list[int] = field(default_factory=list)
    claude_code: list[int] = field(default_factory=list)
    claude_app: list[int] = field(default_factory=list)
    extras: dict[str, list[int]] = field(default_factory=dict)
    panel_imagen: list[Hijo] = field(default_factory=list)   # generar_imagen con job panel-img-…
    journi: list[int] = field(default_factory=list)          # demonio sincronizar_imagenes.py
    journi_puntual: list[int] = field(default_factory=list)  # otros scripts de guide-imagenes
    estudio: list[int] = field(default_factory=list)         # Estudio Z-Image (herramientas\web)
    panel_wf: list[int] = field(default_factory=list)        # Panel de workflows
    generador: list[int] = field(default_factory=list)       # CLI generador-local\generar_imagen.py
    trading: list[int] = field(default_factory=list)         # bot de trading fundamental (-m bot)

    def llama_puerto(self, puerto: int) -> Llama | None:
        for l in self.llamas:
            if not l.openclaw and l.puerto == puerto:
                return l
        return None

    def llama_openclaw(self) -> Llama | None:
        for l in self.llamas:
            if l.openclaw:
                return l
        return None


def _raices(procs: list, pids: set[int]) -> list[int]:
    """PIDs de `procs` cuyo padre NO está también en la lista (el lanzador del venv crea
    2 procesos: venv\\python.exe → C:\\Python311\\python.exe con la misma línea)."""
    return sorted(p.pid for p in procs if p.ppid not in pids)


def clasificar(procesos: Iterable, extras: list | None = None, puertos: dict | None = None) -> Clasificacion:
    """extras: lista de objetos con .id, .exe (minúsculas) y .regex (compilada).
    puertos: {puerto en escucha: PID dueño} (para reconocer «python servidor.py» sin ruta)."""
    c = Clasificacion()
    por_pid = {}
    lineas: dict[int, str] = {}
    for p in procesos:
        por_pid[p.pid] = p
        lineas[p.pid] = (p.linea or "")[:MAX_LINEA]

    grupos: dict[str, list] = {k: [] for k in ("gw", "vig", "panel", "comfy", "rutina", "bots", "puente", "journi",
                                                "journi_puntual", "estudio", "panel_wf", "generador", "trading")}
    servidores_rel: list = []
    hijos_crudos: list = []
    for pid, p in por_pid.items():
        nombre = (p.nombre or "").lower()
        linea = lineas[pid]
        if not linea:
            continue
        if nombre == "node.exe":
            if RE_GATEWAY.search(linea):
                grupos["gw"].append(p)
                continue
            m = RE_CLI.search(linea)
            if m:
                ms = RE_CLI_SESION.search(linea)
                tarea = None
                if ms:
                    mt = RE_CLAVE_VIGILANTE.fullmatch(ms.group(1))
                    tarea = mt.group(1) if mt else None
                c.cli.append(Cli(pid, m.group(1).lower(), tarea))
                continue
            if RE_WORKER.search(linea):
                grupos["bots"].append(p)
        elif nombre in EXES_PYTHON:
            m = RE_FABRICA.search(linea)
            if m:
                ma = RE_ACCION.search(linea) if m.group(1).lower() == "captacion" else None
                mj = RE_JOB.search(linea)
                hijos_crudos.append((p, m.group(1).lower(), m.group(2).lower(), ma.group(1) if ma else None,
                                     mj.group(1) if mj else None))
                continue
            if RE_VIGILANTE.search(linea):
                grupos["vig"].append(p)
            elif RE_PANEL.search(linea):
                grupos["panel"].append(p)
            elif RE_COMFY.search(linea):
                grupos["comfy"].append(p)
            elif RE_RUTINA.search(linea):
                grupos["rutina"].append(p)
            elif RE_PUENTE.search(linea):
                grupos["puente"].append(p)
            elif RE_JOURNI_RUTA.search(linea) or RE_JOURNI_NOMBRE.search(linea):
                mr = RE_JOURNI_RUTA.search(linea) or RE_JOURNI_NOMBRE.search(linea)
                demonio = mr.group(1).lower() == "sincronizar_imagenes"
                grupos["journi" if demonio else "journi_puntual"].append(p)
            elif RE_ESTUDIO.search(linea):
                grupos["estudio"].append(p)
            elif RE_PANEL_WF.search(linea):
                grupos["panel_wf"].append(p)
            elif RE_GENERADOR.search(linea):
                grupos["generador"].append(p)
            elif RE_TRADING.search(linea):
                grupos["trading"].append(p)
            elif RE_SERVIDOR_REL.search(linea):
                servidores_rel.append(p)
        elif nombre == "llama-server.exe":
            openclaw = bool(RE_ALIAS_OPENCLAW.search(linea))
            mp = RE_PUERTO.search(linea)
            puerto = int(mp.group(1)) if mp else None
            if puerto is not None and not 1 <= puerto <= 65535:
                puerto = None
            padre = por_pid.get(p.ppid)
            de_bots = bool(padre is not None and (padre.nombre or "").lower() == "node.exe"
                           and RE_WORKER.search(lineas.get(padre.pid, "")))
            de_trading = bool(RE_ALIAS_TRADING.search(linea))
            c.llamas.append(Llama(pid, 8084 if openclaw and puerto is None else puerto, openclaw, de_bots,
                                  de_trading))
        elif nombre == "claude.exe":
            if RE_CLAUDE_CODE.search(linea):
                c.claude_code.append(pid)
            elif RE_CLAUDE_APP.search(linea):
                c.claude_app.append(pid)

    # Gateway: supervisor + hijo (--task-supervisor-child) cuentan como uno; se muestra el hijo.
    if grupos["gw"]:
        hijos_gw = [p.pid for p in grupos["gw"] if RE_GATEWAY_HIJO.search(lineas[p.pid])]
        c.gateway = [sorted(hijos_gw)[0] if hijos_gw else sorted(p.pid for p in grupos["gw"])[0]]
    # «python servidor.py» sin ruta (web.bat del Estudio): se reconoce por el puerto que escucha él
    # (o su hijo, si lo lanzó un lanzador de Python con la misma línea).
    for puerto, grupo in ((PUERTO_ESTUDIO, "estudio"), (PUERTO_PANEL_WF, "panel_wf")):
        dueno = (puertos or {}).get(puerto)
        if not isinstance(dueno, int):
            continue
        rel = {p.pid for p in servidores_rel}
        padre = por_pid[dueno].ppid if dueno in rel else None
        for p in servidores_rel:
            if p.pid == dueno or p.pid == padre:
                grupos[grupo].append(p)
    # «-m bot» solo es el bot de trading si el grupo lleva la ruta de su venv o es dueño de su puerto web.
    dueno_web = (puertos or {}).get(PUERTO_TRADING)
    if not any(RE_TRADING_RUTA.search(lineas[p.pid]) or p.pid == dueno_web for p in grupos["trading"]):
        grupos["trading"] = []
    for clave, destino in (("vig", "vigilante"), ("panel", "panel"), ("comfy", "comfy"), ("rutina", "rutina"),
                           ("bots", "bots"), ("puente", "puente"), ("journi", "journi"),
                           ("journi_puntual", "journi_puntual"), ("estudio", "estudio"), ("panel_wf", "panel_wf"),
                           ("generador", "generador"), ("trading", "trading")):
        procs = grupos[clave]
        setattr(c, destino, _raices(procs, {p.pid for p in procs}))
    # Hijos de la fábrica: quitar el hijo del lanzador del venv (mismo script y mismo --ws).
    # Los generar_imagen con job panel-img-… los lanza el panel (Imagen directa), no un agente.
    pids_hijos = {p.pid: (s, ws, job) for p, s, ws, _, job in hijos_crudos}
    for p, script, ws, accion, job in hijos_crudos:
        if pids_hijos.get(p.ppid) == (script, ws, job):
            continue
        h = Hijo(p.pid, WS_A_AGENTE[ws], script, accion, job, ws)
        if script == "generar_imagen" and job and job.startswith(PREFIJO_JOB_PANEL):
            c.panel_imagen.append(h)
        else:
            c.hijos.append(h)
    c.hijos.sort(key=lambda h: h.pid)
    c.panel_imagen.sort(key=lambda h: h.pid)
    c.cli.sort(key=lambda x: x.pid)
    c.llamas.sort(key=lambda x: x.pid)

    for ex in extras or []:
        encontrados = []
        for pid, p in por_pid.items():
            if (p.nombre or "").lower() == ex.exe and lineas[pid] and ex.regex.search(lineas[pid]):
                encontrados.append(p)
        if encontrados:
            c.extras[ex.id] = _raices(encontrados, {p.pid for p in encontrados})
    return c
