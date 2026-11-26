"""ComfyUI: qué está pintando, quién lo ha pedido y cuál es la última imagen terminada.

Funciones PURAS (sin red ni disco) para que los tests las prueben con JSON de mentira:
- analizar_cola(j): GET /queue → en curso, pendientes y, del trabajo EN CURSO, un extracto del
  prompt positivo (≤ 90 caracteres, saneado) y el prefijo de salida (para saber quién lo pidió).
- analizar_historial(j): GET /history?max_items=1 → la última imagen de SALIDA (nombre, subcarpeta
  y tipo validados con regex estrictas), si acabó bien y la hora.
- quien_pide(prefijo, candidatos): herramienta que ha encargado la imagen (mejor esfuerzo).
- tipo_imagen(bytes, content_type): comprueba que unos bytes son de verdad PNG/JPEG/WEBP y que su
  tamaño en píxeles (leído de la cabecera, sin decodificar) es razonable: nada de «bombas».

Del grafo solo se lee: el texto de los nodos de tipo «TextEncode» (el prompt, que el dueño ve en su
propia pantalla) y el filename_prefix de los SaveImage (solo para clasificar; nunca se muestra).
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime

import saneo

MAX_PROMPT = 90
MAX_NODOS = 400
MAX_TEXTO = 4000            # del texto de un nodo solo se miran los primeros caracteres

R_PROMPT_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{0,79}")
# Nombre de archivo de ComfyUI: «prefijo_00001_.png». Sin rutas, sin «..», extensión de imagen.
R_ARCHIVO = re.compile(r"[A-Za-z0-9_][A-Za-z0-9 _.()\[\]-]{0,150}\.(?:png|jpg|jpeg|webp)", re.IGNORECASE)
# Subcarpeta dentro de output (p. ej. «web» o «a\b»): tramos simples, hasta 4 niveles.
R_SUBCARPETA = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9 _.-]{0,60}(?:[\\/][A-Za-z0-9_][A-Za-z0-9 _.-]{0,60}){0,3})?")
# Nombres de dispositivo de Windows (CON, NUL, COM1...): abrir «output\com1.png» sondea el puerto serie
# (más de 1 s colgado); nunca se piden ni como archivo ni como tramo de la subcarpeta.
R_RESERVADO = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9]|conin\$|conout\$)", re.IGNORECASE)
R_CLASE_TEXTO = re.compile(r"TextEncode|CLIPText|PromptEncode", re.IGNORECASE)
R_CLASE_SAMPLER = re.compile(r"Sampler|Guider", re.IGNORECASE)
CLAVES_TEXTO = ("text", "text_g", "prompt", "positive_prompt", "text_l")
CLAVES_VALOR = ("value", "text", "string", "prompt")

# --------------------------------------------------------------------------- quién lo pide

FABRICA_VIDEO = "Fábrica OpenClaw (vídeo)"
FABRICA_IMAGEN = "Fábrica OpenClaw (imagen)"
PANEL_IMAGEN = "Panel · imagen directa"
ESTUDIO = "Estudio Z-Image"
PANEL_WF = "Panel de workflows"
GENERADOR = "Generador local"
JOURNI = "Journi · imágenes de guías"
DESCONOCIDO = "Desconocido (ComfyUI directo)"
FABRICA = "Fábrica OpenClaw"


def quien_pide(prefijo: str | None, c: dict) -> str:
    """Herramienta que ha encargado la imagen en curso (mejor esfuerzo).

    prefijo: filename_prefix del SaveImage del grafo (o None).
    c: procesos vivos AHORA: fabrica_video, fabrica_imagen, panel_imagen (generar_imagen lanzado
    por el panel, job panel-img-…), estudio, panel_wf, generador (CLI del generador local),
    journi (demonio de Journi) y journi_puntual (otro script de guide-imagenes).

    Los servidores que están siempre abiertos (Estudio, Panel de workflows, Journi) solo se
    eligen si el prefijo de salida es el suyo; los procesos que solo viven mientras generan
    (hijos de la fábrica, CLI del generador, ilustrar_articulos) cuentan aunque no haya prefijo.
    """
    p = (prefijo or "").strip().lower().replace("\\", "/")
    if p.startswith("openclaw"):
        if c.get("fabrica_video"):
            return FABRICA_VIDEO
        if c.get("panel_imagen"):
            return PANEL_IMAGEN
        if c.get("fabrica_imagen"):
            return FABRICA_IMAGEN
        return FABRICA
    if p.startswith("web/"):
        return ESTUDIO
    if p == "generador" or p.startswith("generador/") or p.startswith("generador_"):
        if c.get("generador"):
            return GENERADOR
        if c.get("journi_puntual"):
            return JOURNI
        if c.get("panel_wf"):
            return PANEL_WF
        if c.get("journi"):
            return JOURNI
        return GENERADOR
    if p:
        return DESCONOCIDO  # otro prefijo: un workflow cargado a mano en ComfyUI
    # Sin prefijo reconocible: solo los procesos que viven mientras generan.
    for clave, nombre in (("fabrica_video", FABRICA_VIDEO), ("panel_imagen", PANEL_IMAGEN),
                          ("fabrica_imagen", FABRICA_IMAGEN), ("generador", GENERADOR),
                          ("journi_puntual", JOURNI)):
        if c.get(clave):
            return nombre
    return DESCONOCIDO


def pedido_por_prefijo(prefijo: str | None) -> str | None:
    """Solo con el prefijo (para imágenes ya terminadas, cuando el proceso ya no existe)."""
    p = (prefijo or "").strip().lower().replace("\\", "/")
    if p.startswith("openclaw"):
        return FABRICA
    if p.startswith("web/"):
        return ESTUDIO
    if p == "generador" or p.startswith("generador/") or p.startswith("generador_"):
        return "generador local"
    return None


# --------------------------------------------------------------------------- grafo

def _nodos(grafo: object) -> dict:
    if not isinstance(grafo, dict):
        return {}
    res = {}
    for i, (k, v) in enumerate(grafo.items()):
        if i >= MAX_NODOS:
            break
        if isinstance(k, str) and len(k) <= 40 and isinstance(v, dict):
            res[k] = v
    return res


def _enlace(v: object) -> str | None:
    """[id_nodo, índice] → id_nodo."""
    if isinstance(v, list) and len(v) == 2 and isinstance(v[0], (str, int)) and not isinstance(v[0], bool):
        return str(v[0])[:40]
    return None


def _texto_de(nodos: dict, nid: str, prof: int = 0) -> str | None:
    """Texto de un nodo de prompt; si su entrada de texto es un enlace (nodo «String»), lo sigue."""
    n = nodos.get(nid)
    if n is None or prof > 4:
        return None
    inp = n.get("inputs")
    if not isinstance(inp, dict):
        return None
    claves = CLAVES_TEXTO if prof == 0 else CLAVES_VALOR
    for k in claves:
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return v[:MAX_TEXTO]
        destino = _enlace(v)
        if destino is not None:
            t = _texto_de(nodos, destino, prof + 1)
            if t:
                return t
    return None


def _es_nodo_texto(n: dict) -> bool:
    ct = n.get("class_type")
    return isinstance(ct, str) and len(ct) <= 120 and bool(R_CLASE_TEXTO.search(ct))


def _origen_texto(nodos: dict, nid: str | None, prof: int = 0) -> str | None:
    """Sigue una entrada de conditioning hacia atrás hasta un nodo de texto (≤ 6 saltos)."""
    if nid is None or prof > 6:
        return None
    n = nodos.get(nid)
    if n is None:
        return None
    if _es_nodo_texto(n):
        return nid
    inp = n.get("inputs")
    if not isinstance(inp, dict):
        return None
    for k in ("conditioning", "conditioning_1", "conditioning_to", "positive", "cond", "conditioning_from"):
        r = _origen_texto(nodos, _enlace(inp.get(k)), prof + 1)
        if r:
            return r
    return None


def extraer_prompt(grafo: object) -> str | None:
    """Extracto (≤ 90, saneado) del prompt POSITIVO del grafo. Heurística:
    1) nodos de texto enlazados a la entrada «positive» de un sampler/guider;
    2) si no hay sampler reconocible: los nodos de texto que NO van a «negative»;
    de los candidatos, el texto más largo."""
    nodos = _nodos(grafo)
    textos: dict[str, str] = {}
    for nid, n in nodos.items():
        if _es_nodo_texto(n):
            t = _texto_de(nodos, nid)
            if t:
                textos[nid] = t
    if not textos:
        return None
    positivos, negativos = set(), set()
    for n in nodos.values():
        inp = n.get("inputs")
        ct = n.get("class_type")
        if not isinstance(inp, dict) or not (isinstance(ct, str) and R_CLASE_SAMPLER.search(ct[:120])):
            continue
        p = _origen_texto(nodos, _enlace(inp.get("positive")))
        if p in textos:
            positivos.add(p)
        q = _origen_texto(nodos, _enlace(inp.get("negative")))
        if q in textos:
            negativos.add(q)
    candidatos = positivos or (set(textos) - negativos) or set(textos)
    mejor = max(candidatos, key=lambda k: (len(textos[k].strip()), k))
    return saneo.limpiar(textos[mejor], MAX_PROMPT) or None


def prefijo_salida(grafo: object) -> str | None:
    """filename_prefix del primer nodo SaveImage (solo para clasificar; nunca se muestra)."""
    for n in _nodos(grafo).values():
        ct = n.get("class_type")
        inp = n.get("inputs")
        if isinstance(ct, str) and "save" in ct.lower() and isinstance(inp, dict):
            v = inp.get("filename_prefix")
            if isinstance(v, str) and 0 < len(v) <= 200:
                return v
    return None


# --------------------------------------------------------------------------- /queue

def _item(it: object) -> tuple[str | None, object, object] | None:
    """[número, prompt_id, grafo, extra, salidas] → (prompt_id, grafo, extra)."""
    if not isinstance(it, list) or len(it) < 3:
        return None
    pid = it[1] if isinstance(it[1], str) and R_PROMPT_ID.fullmatch(it[1]) else None
    return pid, it[2], it[3] if len(it) > 3 else None


def analizar_cola(j: object) -> dict | None:
    """{"en_curso", "pendientes", "prompt_id", "prompt", "prefijo"} o None si la forma es rara."""
    if not isinstance(j, dict):
        return None
    run, pend = j.get("queue_running"), j.get("queue_pending")
    if not isinstance(run, list) or not isinstance(pend, list):
        return None
    res = {"en_curso": min(len(run), 10_000), "pendientes": min(len(pend), 10_000), "prompt_id": None,
           "prompt": None, "prefijo": None}
    for it in run[:4]:
        x = _item(it)
        if x is None:
            continue
        res["prompt_id"], grafo, _ = x
        try:
            res["prompt"] = extraer_prompt(grafo)
            res["prefijo"] = prefijo_salida(grafo)
        except (RecursionError, TypeError, ValueError, AttributeError):
            res["prompt"] = res["prefijo"] = None
        break
    return res


# --------------------------------------------------------------------------- /history

def imagen_valida(img: object) -> dict | None:
    """{"filename", "subfolder", "type"} de una salida de ComfyUI, validado; None si no."""
    if not isinstance(img, dict):
        return None
    nombre, sub, tipo = img.get("filename"), img.get("subfolder", ""), img.get("type")
    if tipo != "output":
        return None  # temp (vistas previas) e input nunca
    if not isinstance(nombre, str) or not R_ARCHIVO.fullmatch(nombre) or ".." in nombre:
        return None
    if sub is None:
        sub = ""
    if not isinstance(sub, str) or not R_SUBCARPETA.fullmatch(sub) or ".." in sub:
        return None
    if any(t.strip() != t or t.endswith(".") for t in re.split(r"[\\/]", sub) if t):
        return None  # tramos con espacios o puntos al final (Windows los ignora: rutas ambiguas)
    if any(es_reservado(t) for t in [nombre] + re.split(r"[\\/]", sub) if t):
        return None
    return {"filename": nombre, "subfolder": sub, "type": "output"}


def es_reservado(nombre: str) -> bool:
    """¿Nombre de dispositivo de Windows? («con», «NUL.png», «com1.tar.png», «aux .png»...)."""
    return bool(R_RESERVADO.fullmatch(nombre.split(".", 1)[0].rstrip(" ")))


def _hora_ms(ms: object) -> datetime | None:
    if isinstance(ms, (int, float)) and not isinstance(ms, bool) and 1e12 <= ms < 1e13:
        try:
            return datetime.fromtimestamp(ms / 1000).astimezone()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def analizar_historial(j: object) -> dict | None:
    """Última entrada del historial → {"prompt_id", "ok", "imagen", "hora", "prefijo", "id"} o None."""
    if not isinstance(j, dict) or not j:
        return None
    ultima = None
    for i, (k, v) in enumerate(j.items()):
        if i > 50:
            break
        ultima = (k, v)
    pid, entrada = ultima
    if not isinstance(pid, str) or not R_PROMPT_ID.fullmatch(pid) or not isinstance(entrada, dict):
        return None
    estado = entrada.get("status") if isinstance(entrada.get("status"), dict) else {}
    ok = estado.get("status_str") != "error"
    hora = None
    msgs = estado.get("messages")
    if isinstance(msgs, list):
        for m in msgs[-20:]:
            if isinstance(m, list) and len(m) == 2 and m[0] in ("execution_success", "execution_error",
                                                                  "execution_interrupted") and isinstance(m[1], dict):
                hora = _hora_ms(m[1].get("timestamp")) or hora
                if m[0] != "execution_success":
                    ok = False
    imagen = None
    salidas = entrada.get("outputs")
    if isinstance(salidas, dict):
        for i, sal in enumerate(salidas.values()):
            if i > 50 or imagen:
                break
            imgs = sal.get("images") if isinstance(sal, dict) else None
            if isinstance(imgs, list):
                for img in imgs[:20]:
                    imagen = imagen_valida(img)
                    if imagen:
                        break
    prefijo = None
    prompt = entrada.get("prompt")
    if isinstance(prompt, list) and len(prompt) >= 3:
        try:
            prefijo = prefijo_salida(prompt[2])
        except (RecursionError, TypeError, ValueError, AttributeError):
            prefijo = None
    ident = None
    if imagen:
        clave = f"{pid}|{imagen['subfolder']}|{imagen['filename']}"
        ident = hashlib.sha256(clave.encode("utf-8")).hexdigest()[:12]
    return {"prompt_id": pid, "ok": ok and imagen is not None, "error": not ok, "imagen": imagen, "hora": hora,
            "prefijo": prefijo, "id": ident}


# --------------------------------------------------------------------------- bytes de imagen

TIPOS_PERMITIDOS = ("image/png", "image/jpeg", "image/webp")
# Content-Type que puede dar ComfyUI (mimetypes de Python lee el registro de Windows) → tipo real.
ALIAS_TIPO = {"image/png": "image/png", "image/x-png": "image/png", "image/apng": "image/png",
              "image/jpeg": "image/jpeg", "image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg",
              "image/webp": "image/webp", "image/x-webp": "image/webp"}
# Tope de píxeles: una «bomba» de descompresión (p. ej. 60000×60000 en pocos KB) colgaría el navegador.
MAX_LADO = 16_384
MAX_PIXELES = 70_000_000
_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # marcadores JPEG con el tamaño del cuadro


def dimensiones(datos: bytes) -> tuple[int, int] | None:
    """(ancho, alto) leídos SOLO de la cabecera de un PNG, JPEG o WEBP (sin decodificar); None si no se sabe."""
    if not isinstance(datos, (bytes, bytearray)):
        return None
    n = len(datos)
    if datos[:8] == b"\x89PNG\r\n\x1a\n":
        if n >= 24 and datos[12:16] == b"IHDR":
            return int.from_bytes(datos[16:20], "big"), int.from_bytes(datos[20:24], "big")
        return None
    if datos[:3] == b"\xff\xd8\xff":
        i = 2
        for _ in range(2000):  # segmentos (EXIF, ICC...) hasta el SOF
            if i + 4 > n or datos[i] != 0xFF:
                return None
            marca = datos[i + 1]
            if marca == 0xFF:          # relleno
                i += 1
                continue
            if marca in (0xD8, 0x01) or 0xD0 <= marca <= 0xD7:  # marcadores sin longitud
                i += 2
                continue
            if marca in (0xD9, 0xDA):  # fin o datos antes del SOF
                return None
            largo = int.from_bytes(datos[i + 2:i + 4], "big")
            if largo < 2:
                return None
            if marca in _SOF:
                if largo < 7 or i + 9 > n:
                    return None
                return int.from_bytes(datos[i + 7:i + 9], "big"), int.from_bytes(datos[i + 5:i + 7], "big")
            i += 2 + largo
        return None
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        trozo = datos[12:16]
        if trozo == b"VP8 " and n >= 30 and datos[23:26] == b"\x9d\x01\x2a":
            return int.from_bytes(datos[26:28], "little") & 0x3FFF, int.from_bytes(datos[28:30], "little") & 0x3FFF
        if trozo == b"VP8L" and n >= 25 and datos[20] == 0x2F:
            v = int.from_bytes(datos[21:25], "little")
            return (v & 0x3FFF) + 1, ((v >> 14) & 0x3FFF) + 1
        if trozo == b"VP8X" and n >= 30:
            return int.from_bytes(datos[24:27], "little") + 1, int.from_bytes(datos[27:30], "little") + 1
        return None
    return None


def tipo_imagen(datos: bytes, content_type: str | None) -> str | None:
    """Tipo MIME si `datos` es de verdad PNG/JPEG/WEBP, coincide con el tipo que dijo ComfyUI y su
    tamaño en píxeles (leído de la cabecera) es razonable; None si no."""
    ct = ALIAS_TIPO.get((content_type or "").split(";")[0].strip().lower())
    if ct is None or not isinstance(datos, (bytes, bytearray)) or len(datos) < 16:
        return None
    if datos[:8] == b"\x89PNG\r\n\x1a\n":
        real = "image/png"
    elif datos[:3] == b"\xff\xd8\xff":
        real = "image/jpeg"
    elif datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        real = "image/webp"
    else:
        return None
    if real != ct:
        return None
    d = dimensiones(datos)
    if d is None or not (0 < d[0] <= MAX_LADO and 0 < d[1] <= MAX_LADO and d[0] * d[1] <= MAX_PIXELES):
        return None
    return real
