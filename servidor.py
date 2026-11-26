"""Gráfica de agentes: servidor local de SOLO LECTURA en http://127.0.0.1:8300/

Uso:
  pythonw -I -B servidor.py            sirve en 127.0.0.1:8300 (una sola instancia)
  pythonw -I -B servidor.py --abrir    si no está en marcha lo arranca oculto y abre el navegador
  pythonw -I -B servidor.py --abrir --demo   igual, pero abre la página en modo demo (?demo=1)

Rutas: GET / (web\\index.html), /juego.js, /estilo.css, /api/salud, /api/estado y
/api/comfyui/ultima (última imagen terminada de ComfyUI: PNG/JPEG/WEBP de hasta 12 MB, desde memoria).
Solo acepta peticiones con Host 127.0.0.1:8300 o localhost:8300 (protege de DNS rebinding), y
/api/* rechaza con 403 las que vienen de otra web (Sec-Fetch-Site cross-site/same-site u Origin ajeno).
Acceso directo sin consola: «Gráfica de agentes.lnk» (pythonw -I -B servidor.py --abrir).
Log: datos\\servidor.log (con rotación).
"""
from __future__ import annotations

import sys

# Nunca escribir __pycache__ (tampoco en fabrica\lib, que es de solo lectura), aunque se lance sin -B.
sys.dont_write_bytecode = True

import argparse  # noqa: E402
import ctypes  # noqa: E402
import ctypes.wintypes as wt  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import logging.handlers  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
import socketserver  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from pathlib import Path  # noqa: E402
from urllib.parse import urlsplit  # noqa: E402

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

HOST = "127.0.0.1"
PUERTO = 8300
WEB = APP / "web"
DATOS = APP / "datos"
MAX_ESTATICO = 5_000_000
MAX_IMAGEN = 12_000_000
TIPOS_IMAGEN = ("image/png", "image/jpeg", "image/webp")
MINUTOS_INACTIVIDAD = 30  # sin nadie mirando /api/estado, el servidor oculto se apaga solo

# Lista blanca estricta de estáticos: ruta pedida → (archivo dentro de web\, tipo MIME)
ESTATICOS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/juego.js": ("juego.js", "text/javascript; charset=utf-8"),
    "/estilo.css": ("estilo.css", "text/css; charset=utf-8"),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "font-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
CABECERAS_COMUNES = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}

log = logging.getLogger("grafica")


def configurar_log() -> None:
    if log.handlers:
        return
    DATOS.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(DATOS / "servidor.log", maxBytes=300_000, backupCount=2,
                                             encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False
    if sys.stderr is not None and sys.stderr.isatty():
        c = logging.StreamHandler()
        c.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
        log.addHandler(c)


# --------------------------------------------------------------------------- HTTP

class Servidor(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # en Windows SO_REUSEADDR deja que OTRO proceso comparta el puerto
    request_queue_size = 32

    def __init__(self, direccion, manejador, colector, hosts_permitidos: set[str], web: Path = WEB) -> None:
        self.colector = colector
        self.hosts_permitidos = {h.lower() for h in hosts_permitidos}
        self.web = web
        self.ultima_consulta = time.monotonic()
        self._rechazos_log = 0.0
        super().__init__(direccion, manejador)

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer.server_bind llamaría a socket.getfqdn() (DNS inverso): innecesario y a veces lento.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address) -> None:
        """Sin trazas a stderr (con pythonw no existe): el navegador que corta una petición es normal."""
        tipo = sys.exc_info()[0]
        if tipo is not None and issubclass(tipo, (ConnectionError, TimeoutError)):
            return
        ahora = time.monotonic()
        if ahora - self._rechazos_log > 30:
            self._rechazos_log = ahora
            log.warning("error atendiendo una petición (%s)", tipo.__name__ if tipo else "?")


class Manejador(BaseHTTPRequestHandler):
    server_version = "GraficaAgentes/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 15

    # -- respuestas
    def _enviar(self, codigo: int, cuerpo: bytes, tipo: str, extra: dict | None = None) -> None:
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        for k, v in CABECERAS_COMUNES.items():
            self.send_header(k, v)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(cuerpo)

    def _error(self, codigo: int, texto: str) -> None:
        self._enviar(codigo, texto.encode("ascii"), "text/plain; charset=utf-8",
                     {"Cache-Control": "no-store", "Connection": "close"})
        self.close_connection = True

    def _json(self, cuerpo: bytes, codigo: int = 200) -> None:
        self._enviar(codigo, cuerpo, "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    # -- comprobaciones
    def _host_ok(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and hosts[0].strip().lower() in self.server.hosts_permitidos

    def _origen_ok(self) -> bool:
        """Para /api/*: nada de peticiones de OTRA web (aunque el navegador no le deje leer la
        respuesta, ni siquiera llegan al colector). Sin cabeceras (urllib, curl) se acepta."""
        sitio = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sitio and sitio not in ("same-origin", "none"):
            return False
        origen = self.headers.get_all("Origin") or []
        if origen:
            permitidos = {f"http://{h}" for h in self.server.hosts_permitidos}
            return len(origen) == 1 and origen[0].strip().lower() in permitidos
        return True

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Errores del propio http.server (línea de petición rota, URI enorme...): texto plano,
        sin reflejar nada de la petición y con las cabeceras de seguridad de siempre."""
        self.close_connection = True
        try:
            self._enviar(code, f"{int(code)} Error".encode("ascii"), "text/plain; charset=utf-8",
                         {"Cache-Control": "no-store", "Connection": "close"})
        except OSError:
            pass

    def _ruta(self) -> str | None:
        crudo = self.path or ""
        # http.server ya convierte "//x" en "/x"; se mira la línea de petición original.
        palabras = (self.requestline or "").split()
        original = palabras[1] if len(palabras) >= 2 else crudo
        if len(crudo) > 2048 or not crudo.startswith("/") or original.startswith("//"):
            return None
        partes = urlsplit(crudo)
        if partes.scheme or partes.netloc:
            return None
        return partes.path

    def _rechazo(self, codigo: int, motivo: str) -> None:
        ahora = time.monotonic()
        if ahora - self.server._rechazos_log > 30:  # como mucho una línea cada 30 s
            self.server._rechazos_log = ahora
            log.warning("petición rechazada (%s, %s)", codigo, motivo)
        self._error(codigo, {400: "Bad Request", 403: "Forbidden", 404: "Not Found",
                             405: "Method Not Allowed", 421: "Misdirected Request"}.get(codigo, "Error"))

    # -- métodos
    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._rechazo(421, "host")
        ruta = self._ruta()
        if ruta is None:
            return self._rechazo(400, "ruta")
        if ruta.startswith("/api/") and not self._origen_ok():
            return self._rechazo(403, "origen")
        if ruta == "/api/salud":
            return self._json(b'{"ok":true}')
        if ruta == "/api/estado":
            self.server.ultima_consulta = time.monotonic()
            return self._json(self.server.colector.json_bytes())
        if ruta == "/api/comfyui/ultima":
            return self._imagen_comfy()
        if ruta == "/favicon.ico":
            return self._enviar(204, b"", "image/x-icon", {"Cache-Control": "max-age=86400"})
        if ruta in ESTATICOS:
            return self._estatico(*ESTATICOS[ruta])
        return self._rechazo(404, "no_existe")

    do_HEAD = do_GET

    def _imagen_comfy(self) -> None:
        """Última imagen terminada de ComfyUI (el colector la valida: tipo real, tamaño, nombre)."""
        fn = getattr(self.server.colector, "imagen_ultima", None)
        try:
            r = fn() if fn is not None else None
        except Exception:  # noqa: BLE001 - nunca una traza al navegador
            r = None
        if not r:
            return self._error(404, "Not Found")  # normal si aún no hay imagen: sin línea de log
        cuerpo, tipo = r
        if tipo not in TIPOS_IMAGEN or not isinstance(cuerpo, (bytes, bytearray)) or len(cuerpo) > MAX_IMAGEN:
            return self._error(404, "Not Found")  # normal si aún no hay imagen: sin línea de log
        self._enviar(200, bytes(cuerpo), tipo, {"Cache-Control": "no-store",
                                                "Content-Security-Policy": "default-src 'none'; sandbox",
                                                "Content-Disposition": "inline"})

    def _descartar_cuerpo(self) -> None:
        """Lee (y tira) un cuerpo pequeño: cerrar con datos sin leer provoca un RST en Windows."""
        largo = (self.headers.get("Content-Length") or "").strip()
        if largo.isdigit() and 0 < int(largo) <= 65_536:
            try:
                self.rfile.read(int(largo))
            except OSError:
                pass

    def _no_permitido(self) -> None:
        self._descartar_cuerpo()
        if not self._host_ok():
            return self._rechazo(421, "host")
        self._enviar(405, b"Method Not Allowed", "text/plain; charset=utf-8",
                     {"Allow": "GET, HEAD", "Cache-Control": "no-store", "Connection": "close"})
        self.close_connection = True

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _no_permitido

    def _estatico(self, archivo: str, tipo: str) -> None:
        base = self.server.web.resolve()
        ruta = (base / archivo).resolve()
        try:
            if ruta.parent != base or ruta.is_symlink() or not ruta.is_file() or ruta.stat().st_size > MAX_ESTATICO:
                return self._rechazo(404, "estatico")
            cuerpo = ruta.read_bytes()
        except OSError:
            return self._rechazo(404, "estatico")
        extra = {"Cache-Control": "no-cache"}
        if archivo.endswith(".html"):
            extra["Content-Security-Policy"] = CSP
        self._enviar(200, cuerpo, tipo, extra)

    def log_message(self, formato: str, *args) -> None:  # sin log por petición (se sondea cada segundo)
        return

    def log_error(self, formato: str, *args) -> None:
        texto = (formato % args) if args else formato
        if "timed out" in texto:  # conexiones keep-alive ociosas del navegador: no es un error
            return
        log.info("http: %s", texto[:200])


def crear_servidor(colector, puerto: int = PUERTO, host: str = HOST, web: Path = WEB) -> Servidor:
    """Servidor ligado a host:puerto. Con puerto=0 elige uno libre (tests)."""
    srv = Servidor((host, puerto), Manejador, colector, set(), web)
    real = srv.server_address[1]
    srv.hosts_permitidos = {f"127.0.0.1:{real}", f"localhost:{real}"}
    return srv


# --------------------------------------------------------------------------- instancia única / arranque

def escuchando(puerto: int) -> bool | None:
    """¿Hay algo escuchando en 127.0.0.1:puerto? (tabla TCP de Windows; None si no se sabe).
    Conectar a un puerto cerrado de 127.0.0.1 en Windows tarda ~2 s: así --abrir no espera."""
    try:
        iphlp = ctypes.WinDLL("iphlpapi")
        tam = wt.DWORD(0)
        iphlp.GetExtendedTcpTable(None, ctypes.byref(tam), False, 2, 3, 0)  # AF_INET, TCP_TABLE_OWNER_PID_LISTENER
        for _ in range(3):
            buf = ctypes.create_string_buffer(tam.value + 4096)
            tam = wt.DWORD(len(buf))
            ret = iphlp.GetExtendedTcpTable(buf, ctypes.byref(tam), False, 2, 3, 0)
            if ret == 0:
                break
            if ret != 122:  # ERROR_INSUFFICIENT_BUFFER
                return None
        else:
            return None
        n = int.from_bytes(buf.raw[0:4], "little")
        for i in range(n):
            base = 4 + i * 24
            crudo = int.from_bytes(buf.raw[base + 8: base + 12], "little") & 0xFFFF
            if ((crudo & 0xFF) << 8) | (crudo >> 8) == puerto:  # ntohs
                return True
        return False
    except (OSError, AttributeError, ValueError):
        return None


def salud_ok(puerto: int = PUERTO, timeout: float = 1.5) -> bool:
    if escuchando(puerto) is False:
        return False
    req =urllib.request.Request(f"http://127.0.0.1:{puerto}/api/salud", headers={"Host": f"127.0.0.1:{puerto}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status == 200 and json.loads(r.read(1000)).get("ok") is True
    except (urllib.error.URLError, OSError, ValueError, AttributeError):
        return False


def _pythonw() -> str:
    """pythonw.exe para arrancar oculto: el de la variable GRAFICA_PYTHONW, el que acompaña a este
    Python o, si no hay ninguno, este mismo intérprete."""
    propio = os.environ.get("GRAFICA_PYTHONW", "").strip()
    if propio and Path(propio).is_file():
        return propio
    candidato = Path(sys.executable).with_name("pythonw.exe")
    if candidato.is_file():
        return str(candidato)
    return sys.executable


def lanzar_oculto() -> None:
    """Arranca el servidor en segundo plano, sin ventana y desligado de este proceso."""
    cmd = [_pythonw(), "-I", "-B", str(APP / "servidor.py")]
    flags = 0x08000000 | 0x00000008 | 0x00000200  # CREATE_NO_WINDOW | DETACHED_PROCESS | NEW_PROCESS_GROUP
    base = dict(cwd=str(APP), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True)
    try:
        subprocess.Popen(cmd, creationflags=flags | 0x01000000, **base)  # | CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        subprocess.Popen(cmd, creationflags=flags, **base)


def aviso_ventana(texto: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(None, texto, "Gráfica de agentes", 0x30)
    except (OSError, AttributeError):
        pass


def abrir(demo: bool) -> int:
    url = f"http://127.0.0.1:{PUERTO}/" + ("?demo=1" if demo else "")
    if not salud_ok():
        log.info("--abrir: el servidor no está en marcha; lo arranco oculto")
        lanzar_oculto()
        for _ in range(40):
            time.sleep(0.5)
            if salud_ok(timeout=1.0):
                break
        else:
            log.error("--abrir: el servidor no respondió a tiempo")
            aviso_ventana("No se pudo arrancar la Gráfica de agentes.\n"
                          f"Mira el registro en {DATOS / 'servidor.log'}")
            return 1
    abrir_navegador(url)
    return 0


def abrir_navegador(url: str) -> None:
    """Navegador predeterminado vía ShellExecute (os.startfile). No se usa webbrowser: mira la
    variable BROWSER y busca ejecutables también en el directorio actual."""
    try:
        os.startfile(url)  # noqa: S606 - URL fija http://127.0.0.1:8300/
    except OSError as e:
        log.error("--abrir: no se pudo abrir el navegador (%s)", type(e).__name__)
        aviso_ventana(f"Abre en el navegador:\n{url}")


def vigilar_inactividad(srv: Servidor, minutos: int) -> None:
    def bucle() -> None:
        while True:
            time.sleep(30)
            if time.monotonic() - srv.ultima_consulta > minutos * 60:
                log.info("nadie mira la gráfica desde hace %d min: me apago", minutos)
                srv.shutdown()
                return
    threading.Thread(target=bucle, name="inactividad", daemon=True).start()


def servir(minutos_inactividad: int) -> int:
    if salud_ok():
        log.info("ya hay una instancia en marcha en el puerto %d; salgo", PUERTO)
        return 0
    import colector as colector_mod  # tarde: --abrir no necesita cargar la fábrica
    col = colector_mod.Colector(log=logging.getLogger("grafica.colector"))
    try:
        srv = crear_servidor(col)
    except OSError as e:
        if salud_ok():
            log.info("otra instancia ganó la carrera por el puerto; salgo")
            return 0
        log.error("no puedo usar el puerto %d (%s)", PUERTO, type(e).__name__)
        return 1
    col.iniciar()
    log.info("sirviendo en http://127.0.0.1:%d/ (pid %d)", PUERTO, os.getpid())
    if minutos_inactividad > 0:
        vigilar_inactividad(srv, minutos_inactividad)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        col.detener()
        srv.server_close()
        log.info("servidor parado")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Gráfica de agentes (servidor local de solo lectura)", add_help=True)
    p.add_argument("--abrir", action="store_true", help="arranca oculto si hace falta y abre el navegador")
    p.add_argument("--demo", action="store_true", help="con --abrir: abre la página en modo demo (?demo=1)")
    p.add_argument("--inactividad", type=int, default=MINUTOS_INACTIVIDAD,
                   help="minutos sin consultas tras los que se apaga solo (0 = nunca)")
    a = p.parse_args(argv)
    try:
        os.chdir(APP)  # el directorio de trabajo heredado podría ser cualquiera
    except OSError:
        pass
    configurar_log()
    try:
        if a.abrir or a.demo:
            return abrir(a.demo)
        return servir(max(0, a.inactividad))
    except Exception:  # noqa: BLE001
        log.exception("error inesperado")
        return 1


if __name__ == "__main__":
    sys.exit(main())
