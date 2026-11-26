# Gráfica de agentes

Panel local que convierte en un videojuego de píxeles el estado de los agentes de IA y las
automatizaciones de un PC con Windows. Cada agente es un personaje de un pequeño cuartel general que
camina hasta la sala de lo que está haciendo: el centro de mando cuando piensa, el estudio de pintura
cuando ComfyUI genera una imagen, la zona de descanso cuando no tiene encargos…

Solo mira: nunca arranca, para ni toca nada.

## Para qué sirve

- Ver de un vistazo qué agentes y servicios están encendidos, qué hacen y desde cuándo, sin abrir
  consolas ni registros.
- Seguir en directo lo que pasa: un registro de eventos («el Asistente recibe un mensaje del chat»,
  «ComfyUI terminó una imagen», «el modelo se apaga por inactividad»…), la memoria de vídeo usada y, en el
  caballete del estudio de pintura, la última imagen terminada por ComfyUI.
- Detectar problemas: un agente bloqueado, un modelo que no arranca o un servicio que no responde se ven
  en rojo.

## Cómo funciona

```
procesos de Windows ─┐
servicios locales ───┼─► colector.py ─► /api/estado (JSON saneado) ─► servidor.py ─► web/juego.js (Canvas)
log de OpenClaw ─────┘
```

1. **Colector** (`colector.py`): hilos en segundo plano que mantienen una instantánea del sistema.
   - Reconoce cada proceso por su línea de órdenes con expresiones regulares estrictas (`procesos.py`).
     De la línea solo se guardan los grupos que capturan (nombre del script, agente, puerto…), nunca
     argumentos libres como un prompt. Los procesos se leen con la API de Windows (`sistema.py`).
   - Pregunta por GET a los servicios locales (gateway de OpenClaw, llama-server, ComfyUI y el bot de
     trading), y solo si hay algo escuchando en su puerto.
   - Lee de forma incremental el registro del gateway de OpenClaw y lo pasa por una máquina de estados
     (`openclaw_log.py`) que sabe si cada agente piensa, usa una herramienta, espera permiso o ha terminado.
   - De ComfyUI saca la cola, un extracto del prompt en curso, quién lo ha pedido y la última imagen
     terminada (`comfy_info.py`); de la fábrica de vídeos, el título y la fase del vídeo en curso
     (`video_info.py`).
   - Cada fuente va aislada: si una falla, solo sus agentes pasan a «error».
2. **Saneado** (`saneo.py`): todo el texto que sale hacia la web se construye con plantillas fijas y se
   limpia (sin caracteres de control ni invisibles, con longitud máxima).
3. **Servidor** (`servidor.py`): un servidor HTTP local endurecido, de solo lectura, en
   `http://127.0.0.1:8300/`.
4. **Web** (`web/`): HTML, CSS y JavaScript sin dependencias. El mapa, los personajes, los bocadillos,
   las barras de progreso y las partículas se dibujan por código en un `<canvas>`; cada estado tiene su
   color (apagado, dormido, esperando, pensando, trabajando, cargando o error).

### Las salas del cuartel

| Sala | Quién va allí |
| --- | --- |
| Centro de mando | el gateway de OpenClaw y los agentes cuando piensan |
| Reactor de GPU | los servidores de modelos locales (llama-server) |
| Estudio de pintura | ComfyUI y las herramientas de imágenes |
| Estudio de vídeo | la fábrica de vídeos |
| Oficina de captación | la rutina programada de captación |
| Biblioteca web | los agentes cuando leen o buscan en la web |
| Taller | los agentes cuando usan otras herramientas |
| Sala de bots | los bots de chat con IA local |
| Mesa de Claude | la app de Claude y las sesiones de Claude Code |
| Sala de trading | el bot de trading |
| Torre del vigilante | el vigilante de tareas y el panel de revisión |
| Zona de descanso | quien no tiene encargo |

### Agentes que reconoce

- **OpenClaw**: el gateway (proceso `openclaw gateway` y sus sondas `/healthz`, `/readyz` y `/startupz`),
  los agentes Asistente y Autónomo (por el registro y los procesos `openclaw agent`) y su modelo local.
- **Modelos locales**: los `llama-server` de los puertos 8084, 8080 y 8082 (`/health` y `/slots`).
- **ComfyUI** en el puerto 8188 (`/queue`, `/history` y `/view`).
- **Claude**: la app de escritorio y las sesiones de Claude Code (si trabajan o esperan, por su uso de CPU).
- **Otros**: el vigilante y el panel de revisión de la fábrica de OpenClaw, la rutina de Pr3cise, los bots
  de chat, las herramientas de imágenes (Journi, Estudio Z-Image, Panel de workflows, generador local) y
  el bot de trading.
- **Los tuyos**: cualquier proceso que describas en `agentes.json` (ver más abajo).

Los que no están instalados en el equipo simplemente aparecen apagados.

## Requisitos

- Windows 10 u 11.
- Python 3.11 o posterior. Solo usa la biblioteca estándar: no hay nada que instalar.
- Opcional: una tarjeta NVIDIA con `nvidia-smi` para ver la memoria de vídeo.

## Arranque

```bat
python servidor.py
```

y abre <http://127.0.0.1:8300/> en el navegador.

Sin consola: doble clic en **`Abrir Gráfica de agentes.bat`** (o `pythonw -I -B servidor.py --abrir`).
Si el servidor no está en marcha lo arranca oculto y abre el navegador; si ya lo está, solo abre la página.
El servidor admite una sola instancia y se apaga solo tras 30 minutos sin nadie mirando
(`--inactividad 0` para que no se apague nunca). Su registro queda en `datos\servidor.log`.

### Modo demo

Para verlo sin agentes reales: `python servidor.py --abrir --demo`, o añade `?demo=1` a la dirección, o
pulsa la tecla **D**. Los datos son inventados y una franja lo avisa; la página nunca entra sola en la
demo por no poder hablar con el servidor.

### Controles

Clic en un personaje para ver sus detalles · teclas 1-9 para elegir · D para la demo · Esc para cerrar.

## Configuración

### Agentes extra

Copia `agentes.ejemplo.json` como `agentes.json` (junto a `servidor.py`) y describe en él tus procesos:
el ejecutable (`exe`), una expresión regular que se busca en su línea de órdenes (`regex`), un nombre y
la sala (`estacion`). Los cambios se aplican solos en unos segundos y las entradas mal escritas se ignoran
y se anotan en el registro. `agentes.json` no se sube al repositorio.

### Variables de entorno (todas opcionales)

| Variable | Para qué |
| --- | --- |
| `GRAFICA_PYTHONW` | Ruta de `pythonw.exe` con la que arrancar el servidor oculto. Por defecto, el del PATH (en el lanzador) o el que acompaña al Python en uso. |
| `GRAFICA_OPENCLAW` | Carpeta de OpenClaw con sus espacios de trabajo (`workspace` y `workspace-autonomo`). Por defecto, `%USERPROFILE%\.openclaw`. |
| `GRAFICA_TRABAJO` | Carpeta de trabajo de la fábrica de vídeos, de la que solo se leen los nombres de archivo. Por defecto, `<GRAFICA_OPENCLAW>\trabajo`. |
| `GRAFICA_FABRICA` | Carpeta de la biblioteca de la fábrica de OpenClaw del autor (privada, no incluida). Sin ella, el vigilante sale como no instalado y la rutina, dormida. |

## Seguridad y privacidad

- **Solo lectura**: el colector solo lista procesos, hace peticiones GET a `127.0.0.1` y lee archivos.
  Nunca hace POST, nunca arranca ni para nada y solo escribe en su carpeta `datos\`.
- **Solo local**: el servidor escucha en `127.0.0.1:8300`, acepta únicamente las cabeceras `Host`
  `127.0.0.1:8300` y `localhost:8300` (contra el *DNS rebinding*) y rechaza con 403 las peticiones a
  `/api/*` que llegan desde otra web.
- **Lista blanca**: solo sirve `index.html`, `juego.js`, `estilo.css` y su API; con política de contenidos
  (CSP), `X-Frame-Options`, `nosniff` y sin caché para los datos.
- **Nada sensible en pantalla**: de los registros y las líneas de órdenes solo salen identificadores
  validados con expresiones regulares; las respuestas del modelo, los mensajes y los parámetros de las
  herramientas nunca salen del colector. La web pinta el texto en el canvas o con `textContent`, nunca con
  `innerHTML`.
- **Imágenes seguras**: la última imagen de ComfyUI se comprueba (tipo real PNG, JPEG o WEBP, tamaño y
  dimensiones) antes de servirla.

## Pruebas

```bat
python -m unittest discover -s tests
```

Prueban el contrato de `/api/estado`, las firmas de procesos, la lectura del registro de OpenClaw, la
máquina de estados, ComfyUI, el servidor y el saneado, con datos y procesos de mentira (no tocan el
sistema). La prueba de humo de la web necesita Node.js: `node tests\humo_frontend.js`.

## Estructura

```
servidor.py                   servidor HTTP local de solo lectura
colector.py                   instantánea de /api/estado y sus hilos
procesos.py                   firmas de procesos (qué agente es cada uno)
sistema.py                    procesos y líneas de órdenes con la API de Windows
openclaw_log.py               lectura del registro de OpenClaw y máquina de estados
comfy_info.py                 cola, historial e imágenes de ComfyUI
video_info.py                 título y fase de los vídeos de la fábrica
saneo.py                      saneado de textos
web/                          index.html, estilo.css y juego.js (el videojuego)
tests/                        pruebas (unittest) y prueba de humo de la web
agentes.ejemplo.json          plantilla de agentes extra
Abrir Gráfica de agentes.bat  lanzador sin consola
icono.ico                     icono para un acceso directo
```

## Tecnologías

Python (solo biblioteca estándar: `http.server`, `ctypes` con la API de Windows, `threading`),
JavaScript sin dependencias con Canvas 2D, HTML y CSS. Se integra con OpenClaw, llama.cpp
(`llama-server`), ComfyUI y Claude.

## Autor

**Karreflow** · <https://www.karreflow.pro> · <hugo@karreflow.com>

## Licencia

Todos los derechos reservados.
