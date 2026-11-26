"""Saneado de textos para la Gráfica de agentes.

Todo lo que acaba en /api/estado pasa por aquí. Los textos que se muestran se construyen con
plantillas fijas y con identificadores que ya han pasado por una regex estricta; limpiar() es
una segunda capa: NFC, sin caracteres de control ni invisibles (ni surrogates sueltos), espacios
colapsados y longitud máxima.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime

# Invisibles y marcas de dirección que se usan para esconder texto (misma lista que fabrica\lib\comun).
_INVISIBLES = re.compile(
    "[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f"
    "­͏؜ᅟᅠ឴឵᠋-᠏"
    "​-‏‪-‮⁠-⁯ㅤ︀-️﻿ﾠ"
    "\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)
_ESPACIOS = re.compile(r"[\s\u0085   -     　]+")

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
MAX_ACTIVIDAD = 60
MAX_EVENTO = 80
MAX_CLAVE_DETALLE = 24
MAX_VALOR_DETALLE = 40


def limpiar(s: object, max_len: int = MAX_ACTIVIDAD) -> str:
    """NFC, sin control/invisibles/surrogates, espacios colapsados, recortado con «…»."""
    if not isinstance(s, str):
        return ""
    if len(s) > max_len * 8:  # no normalizar megas de texto para quedarnos con 60 caracteres
        s = s[: max_len * 8]
    s = unicodedata.normalize("NFC", s)
    s = _ESPACIOS.sub(" ", s)
    s = _INVISIBLES.sub("", s)
    # Cualquier otro carácter de categoría C (Cc, Cf, Cs, Co, Cn) fuera.
    s = "".join(c for c in s if not unicodedata.category(c).startswith("C"))
    s = re.sub(r" {2,}", " ", s).strip()
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def ident(valor: object, patron: re.Pattern, max_len: int = 40) -> str | None:
    """El valor si es texto y cumple `patron` entero (fullmatch); si no, None."""
    if isinstance(valor, str) and len(valor) <= max_len and patron.fullmatch(valor):
        return valor
    return None


def hora(dt: datetime | None) -> str:
    return dt.strftime("%H:%M") if dt else "--:--"


def fecha_corta(dt: datetime | None, ahora: datetime | None = None) -> str:
    """«hoy 19:00», «mañana 14:30» o «01/10 14:30»."""
    if dt is None:
        return "sin fecha"
    if ahora is not None:
        dias = (dt.date() - ahora.date()).days
        if dias == 0:
            return f"hoy {dt:%H:%M}"
        if dias == 1:
            return f"mañana {dt:%H:%M}"
        if dias == -1:
            return f"ayer {dt:%H:%M}"
    return f"{dt:%d/%m %H:%M}"


def duracion(segundos: float | int | None) -> str:
    """«45 s», «3 min», «2 h 05 min»."""
    if segundos is None:
        return "?"
    s = max(0, int(segundos))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    h, m = divmod(s // 60, 60)
    return f"{h} h {m:02d} min"


def detalles(d: dict) -> dict:
    """Detalles seguros: claves cortas saneadas; valores int/float (finitos) o texto corto."""
    res: dict = {}
    for k, v in d.items():
        clave = limpiar(k, MAX_CLAVE_DETALLE) if isinstance(k, str) else ""
        if not clave or v is None:
            continue
        if isinstance(v, bool):
            res[clave] = "sí" if v else "no"
        elif isinstance(v, int):
            res[clave] = v
        elif isinstance(v, float):
            if v == v and v not in (float("inf"), float("-inf")):
                res[clave] = round(v, 2)
        else:
            texto = limpiar(v if isinstance(v, str) else str(v), MAX_VALOR_DETALLE)
            if texto:
                res[clave] = texto
        if len(res) >= 12:
            break
    return res


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None
