"""Detalle de lo que hacen crear_video.py y generar_imagen.py de la fábrica (SOLO LECTURA).

- leer_job(dir_jobs, id): el job <workspace>\\jobs\\<id>.json: id con regex estricta (nunca un nombre
  de dispositivo como com1), ruta que no sale de la carpeta, archivo normal ≤ 64 KB (ni enlace ni «solo
  en la nube»: no se sigue ni se descarga nada), UTF-8 y objeto JSON. Se abre compartiendo borrado
  (el panel borra sus jobs al terminar: nunca se le estorba) y se cierra enseguida.
- resumen_job(job, script): título (≤ 60, saneado), marca, nº de escenas e idiomas; o el prompt
  (≤ 90) si es una imagen suelta.
- fase_trabajo(nombres, n_escenas, n_salidas): en qué paso va el vídeo mirando SOLO los nombres de
  archivo de <carpeta de trabajo>\\<ws>-<id>\\ (img_NN.png, voz_*.wav, kb_NN.mp4, video*.mp4,
  _paquete). No se abre ningún archivo de esa carpeta.

Carpetas (variables de entorno opcionales): GRAFICA_OPENCLAW, la de OpenClaw con sus espacios de trabajo
(por defecto ~\\.openclaw), y GRAFICA_TRABAJO, la de trabajo de la fábrica (por defecto
<OpenClaw>\\trabajo). Si no existen, simplemente no se muestra el detalle del vídeo.
"""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

import saneo
from openclaw_log import abrir_compartido

OC = Path(os.environ.get("GRAFICA_OPENCLAW", "").strip() or Path.home() / ".openclaw")
WORKSPACES = {"asistente": OC / "workspace", "autonomo": OC / "workspace-autonomo"}
DIR_TRABAJO = Path(os.environ.get("GRAFICA_TRABAJO", "").strip() or OC / "trabajo")
R_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
R_IDIOMA = re.compile(r"[a-z]{2}")
R_ASPECTO = re.compile(r"\d{1,2}:\d{1,2}")
MAX_JOB = 64_000
MAX_ENTRADAS = 400
MAX_TITULO = 60
MAX_PROMPT = 90

R_IMG = re.compile(r"img_\d{2}\.png")
R_VOZ = re.compile(r"voz_[a-z]{2,8}_\d{2}\.wav")
R_KB = re.compile(r"kb_\d{2}\.mp4")
R_VIDEO = re.compile(r"video(?:_[a-z]{2,8})?\.mp4")


# Nombres de dispositivo de Windows: «jobs\com1.json» abre el puerto serie (>1 s colgado en cada lectura).
R_RESERVADO = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])")
# Enlaces/uniones y archivos «solo en la nube» (OneDrive): abrirlos seguiría el enlace o bajaría el archivo
# (segundos o minutos colgado). REPARSE_POINT | OFFLINE | RECALL_ON_OPEN | RECALL_ON_DATA_ACCESS.
ATRIBUTOS_EVITAR = 0x400 | 0x1000 | 0x40000 | 0x400000


def _atributos_malos(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & ATRIBUTOS_EVITAR)


def leer_job(dir_jobs: Path, job_id: object) -> dict | None:
    """El job como dict, o None si el id, la ruta, el tamaño o el JSON no son válidos."""
    if saneo.ident(job_id, R_ID) is None or R_RESERVADO.fullmatch(job_id):
        return None
    try:
        base = Path(dir_jobs).resolve()
        ruta = base / f"{job_id}.json"
        if ruta.parent != base:
            return None
        st = os.lstat(ruta)  # sin seguir enlaces: el propio archivo
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_JOB or _atributos_malos(st):
            return None
        with abrir_compartido(ruta) as f:
            crudo = f.read(MAX_JOB + 1)
    except (OSError, ValueError, RuntimeError):
        return None
    if len(crudo) > MAX_JOB:
        return None
    try:
        datos = json.loads(crudo.decode("utf-8-sig"))
    except (ValueError, RecursionError, UnicodeDecodeError):
        return None
    return datos if isinstance(datos, dict) else None


def resumen_job(job: dict | None, script: str) -> dict:
    """Campos seguros del job para mostrar. Siempre devuelve un dict (vacío si no hay job)."""
    if not isinstance(job, dict):
        return {}
    res: dict = {}
    marca = saneo.ident(job.get("marca"), R_ID)
    if marca:
        res["marca"] = marca
    if script == "crear_video":
        titulo = saneo.limpiar(job.get("titulo"), MAX_TITULO)
        if titulo:
            res["titulo"] = titulo
        esc = job.get("escenas")
        if isinstance(esc, list) and 0 < len(esc) <= 99:
            res["escenas"] = len(esc)
        idi = job.get("idiomas")
        if isinstance(idi, list):
            res["idiomas"] = [i for i in idi[:6] if isinstance(i, str) and R_IDIOMA.fullmatch(i)][:4]
    else:
        prompt = saneo.limpiar(job.get("prompt"), MAX_PROMPT)
        if prompt:
            res["prompt"] = prompt
        asp = job.get("aspecto")
        if isinstance(asp, str) and R_ASPECTO.fullmatch(asp):
            res["aspecto"] = asp
    return res


def listar_trabajo(dir_trabajo: Path, ws: str, job_id: str) -> list[str] | None:
    """Nombres de la carpeta de trabajo de ese job (None si no existe). Solo nombres: no se abre nada."""
    if ws not in WORKSPACES or saneo.ident(job_id, R_ID) is None:
        return None
    ruta = Path(dir_trabajo) / f"{ws}-{job_id}"
    try:
        st = os.lstat(ruta)
        if not stat.S_ISDIR(st.st_mode) or _atributos_malos(st):
            return None
        nombres = []
        with os.scandir(ruta) as it:
            for i, e in enumerate(it):
                if i >= MAX_ENTRADAS:
                    break
                nombres.append(e.name)
        return nombres
    except OSError:
        return None


def fase_trabajo(nombres: list[str] | None, n_escenas: int | None, n_salidas: int | None) -> dict:
    """{"fase", "texto", "hechas", "total", "progreso"} a partir de los nombres de archivo."""
    if nombres is None:
        return {"fase": "preparando", "texto": "preparando", "hechas": None, "total": None, "progreso": 0.02}
    s = set(nombres)
    n_img = sum(1 for x in s if R_IMG.fullmatch(x))
    n_voz = sum(1 for x in s if R_VOZ.fullmatch(x))
    n_kb = sum(1 for x in s if R_KB.fullmatch(x))
    n_vid = sum(1 for x in s if R_VIDEO.fullmatch(x))
    total = n_escenas if isinstance(n_escenas, int) and n_escenas > 0 else None
    salidas = n_salidas if isinstance(n_salidas, int) and n_salidas > 0 else 1
    if "_paquete" in s:
        return {"fase": "empaquetando", "texto": "empaquetando", "hechas": None, "total": None, "progreso": 0.98}
    if n_vid or "portada.jpg" in s:
        salidas = max(salidas, n_vid)
        return {"fase": "montaje", "texto": f"montando {n_vid}/{salidas}", "hechas": n_vid, "total": salidas,
                "progreso": round(0.86 + 0.1 * n_vid / salidas, 2)}
    if n_kb:
        tot = max(total or n_kb, n_kb)
        return {"fase": "clips", "texto": f"clips {n_kb}/{tot}", "hechas": n_kb, "total": tot,
                "progreso": round(0.7 + 0.15 * n_kb / tot, 2)}
    if total is None:  # sin el job no se sabe cuántas faltan
        return {"fase": "imagenes", "texto": f"imágenes {n_img}" if n_img else "imágenes", "hechas": n_img,
                "total": None, "progreso": None}
    if n_img < total:
        return {"fase": "imagenes", "texto": f"imágenes {n_img}/{total}", "hechas": n_img, "total": total,
                "progreso": round(0.05 + 0.6 * n_img / total, 2)}
    return {"fase": "voces", "texto": f"voces {n_voz}" if n_voz else "voces", "hechas": n_voz, "total": None,
            "progreso": 0.67}
