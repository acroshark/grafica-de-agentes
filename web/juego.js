/* =====================================================================
   Gráfica de agentes — el videojuego (frontend)
   Mapa pixel-art de un pequeño cuartel general donde cada agente/automatización
   del PC es un personaje. Solo LECTURA: consulta GET /api/estado cada 1,5 s.
   Todo el texto que viene de datos se pinta en canvas o con textContent.
   Sin recursos externos: todo se dibuja por código.
   ===================================================================== */
(function () {
'use strict';

/* ---------------------------- Configuración ---------------------------- */
const TILE = 16, COLS = 44, FILAS = 26;
const ANCHO = COLS * TILE, ALTO = FILAS * TILE;          // 704 x 416 píxeles lógicos
const INTERVALO_SONDEO = 1500;                             // ms
const INTERVALO_OCULTO = 5000;                             // ms: con la pestaña oculta se consulta menos
const INTERVALO_REINTENTO = 3000;                          // ms: sin conexión, se reintenta cada 3 s
const TIMEOUT_FETCH = 4000;                                // ms
const MAX_PARTICULAS = 220;
const MAX_EVENTOS = 60;
const MAX_BURBUJAS = 12;                                   // bocadillos a la vez (el resto, al pasar el ratón)
const VELOCIDAD = 4.2;                                     // casillas por segundo (los viajes largos aceleran)

const parametros = new URLSearchParams(location.search);
// La DEMO (datos inventados) SOLO se enseña si se pide expresamente: ?demo=1 o la tecla D.
// Nunca se entra en demo por no poder hablar con el servidor.
const DEMO_POR_URL = parametros.get('demo') === '1';

// Decisión pura del modo (se prueba en tests\humo_frontend.js):
//   demoPedida: ?demo=1 o tecla D · resultado: null (aún sin respuesta), 'ok' o 'fallo'.
function decidirModo(demoPedida, resultado) {
  if (demoPedida === true) return 'demo';
  if (resultado === 'ok') return 'vivo';
  if (resultado === 'fallo') return 'sinconexion';
  return 'conectando';
}
// Milisegundos hasta la siguiente consulta según el modo.
function esperaSondeo(modo, oculto) {
  if (modo === 'vivo' || modo === 'demo') return oculto ? INTERVALO_OCULTO : INTERVALO_SONDEO;
  return oculto ? Math.max(INTERVALO_OCULTO, INTERVALO_REINTENTO) : INTERVALO_REINTENTO;
}

// Accesibilidad: con "reducir movimiento" no hay partículas, balanceos ni parpadeos.
const mqReducido = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
let movimientoReducido = !!(mqReducido && mqReducido.matches);
if (mqReducido && mqReducido.addEventListener) mqReducido.addEventListener('change', e => { movimientoReducido = e.matches; });

const ESTADOS = ['apagado', 'dormido', 'esperando', 'pensando', 'trabajando', 'cargando', 'error'];
const TIPOS = ['openclaw', 'gateway', 'modelo', 'comfyui', 'rutina', 'bots', 'vigilante', 'panel', 'claude', 'otro'];
const NIVELES = ['info', 'ok', 'aviso', 'error'];

const NOMBRE_ESTADO = {
  apagado: 'Apagado', dormido: 'Dormido', esperando: 'Esperando', pensando: 'Pensando',
  trabajando: 'Trabajando', cargando: 'Cargando', error: 'Error'
};
const COLOR_ESTADO = {
  apagado: '#4a465e', dormido: '#7d77a3', esperando: '#b9c3ff', pensando: '#ffd84d',
  trabajando: '#5ee08a', cargando: '#6fd3ff', error: '#ff5d6c'
};
const NOMBRE_TIPO = {
  openclaw: 'Agente de OpenClaw', gateway: 'Gateway de OpenClaw', modelo: 'Servidor de modelo (LLM)', comfyui: 'ComfyUI (imágenes)',
  rutina: 'Rutina programada', bots: 'Bots', vigilante: 'Vigilante', panel: 'Panel web', claude: 'Claude', otro: 'Otro'
};
const COLOR_NIVEL = { info: '#8fa0ff', ok: '#5ee08a', aviso: '#ffd84d', error: '#ff5d6c' };
// Herramientas de imágenes (tipo «otro» en el contrato): descripción y figura propias.
const DESCRIPCION_ID = {
  'journi-imagenes': 'Journi · ilustra el guide con ComfyUI', 'estudio-zimage': 'Herramienta de imágenes (web)',
  'panel-workflows': 'Herramienta de imágenes (web)', 'generador-local': 'Herramienta de imágenes (consola)',
  'bot-trading': 'Bot de trading · noticias con IA local'
};
const FIGURA_ID = { 'journi-imagenes': 'viajero', 'estudio-zimage': 'pintor', 'panel-workflows': 'pintor', 'generador-local': 'pintor' };
const FASES_VIDEO = ['preparando', 'imagenes', 'voces', 'clips', 'montaje', 'empaquetando'];
const RE_ID_IMAGEN = /^[0-9a-f]{12}$/;
const RE_IDIOMA = /^[a-z]{2}$/;
// Lienzo del caballete (píxeles lógicos): marco de madera con la última imagen de ComfyUI dentro.
const CABALLETE = { x: 26 * 16 - 2, y: 12 * 16, w: 20, h: 31 };   // retrato 9:16 (bajo el rótulo de la sala)

/* ------------------------------ Utilidades ----------------------------- */
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const lerp = (a, b, t) => a + (b - a) * t;

// Caracteres de control e invisibles (bidi, separadores de línea) que no deben pintarse.
const RE_CONTROL = new RegExp('[' + [[0x00, 0x1f], [0x7f, 0x9f], [0x200b, 0x200f], [0x2028, 0x202e], [0x2066, 0x2069]]
  .map(([a, b]) => String.fromCharCode(a) + '-' + String.fromCharCode(b)).join('') + ']', 'g');
// Convierte cualquier valor en texto corto y limpio (sin caracteres de control).
function textoSeguro(v, max) {
  if (v === null || v === undefined) return '';
  let s = (typeof v === 'number') ? (Number.isFinite(v) ? String(Math.round(v * 100) / 100) : '') : String(v);
  s = s.replace(RE_CONTROL, ' ').replace(/\s+/g, ' ').trim();
  if (s.length > max) s = s.slice(0, Math.max(0, max - 1)).replace(/[\uD800-\uDBFF]$/, '').trimEnd() + '…';   // sin medio emoji
  return s;
}

function dosCifras(n) { return (n < 10 ? '0' : '') + n; }
function horaCorta(d) { return dosCifras(d.getHours()) + ':' + dosCifras(d.getMinutes()) + ':' + dosCifras(d.getSeconds()); }
function isoLocal(d) {
  return d.getFullYear() + '-' + dosCifras(d.getMonth() + 1) + '-' + dosCifras(d.getDate()) +
    'T' + horaCorta(d);
}
function parsearFecha(s) {
  if (typeof s !== 'string' || s.length < 10 || s.length > 40) return null;
  const ms = Date.parse(s);
  return Number.isFinite(ms) ? new Date(ms) : null;
}
function haceCuanto(fecha, ahora) {
  if (!fecha) return '';
  const s = Math.max(0, Math.round((ahora - fecha) / 1000));
  if (s < 5) return 'ahora mismo';
  if (s < 60) return 'hace ' + s + ' s';
  const m = Math.floor(s / 60);
  if (m < 60) return 'hace ' + m + ' min';
  const h = Math.floor(m / 60);
  if (h < 24) return 'hace ' + h + ' h ' + (m % 60) + ' min';
  return 'hace ' + Math.floor(h / 24) + ' d';
}

// Generador pseudoaleatorio con semilla (decoración estable del mapa).
function crearAzar(semilla) {
  let a = semilla >>> 0;
  return function () {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function hashTexto(s) {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}

/* ------------------------------ Estaciones ----------------------------- */
// Rectángulos en casillas (x0,y0,x1,y1 inclusivos) y puntos donde se colocan los personajes.
const ESTACIONES = {
  puerta:    { nombre: 'Torre del vigilante', r: [1, 1, 5, 7],    puntos: [[3, 4], [5, 6], [2, 6], [1, 4], [5, 4]] },
  mando:     { nombre: 'Centro de mando',     r: [7, 1, 16, 7],   puntos: [[9, 4], [12, 4], [10, 6], [14, 5], [8, 6], [13, 6]] },
  video:     { nombre: 'Estudio de vídeo',    r: [18, 1, 24, 7],  puntos: [[21, 4], [23, 5], [19, 5], [22, 6]] },
  captacion: { nombre: 'Oficina de captación', r: [26, 1, 33, 7], puntos: [[28, 4], [31, 4], [29, 6], [32, 6]] },
  web:       { nombre: 'Biblioteca web',      r: [35, 1, 42, 7],  puntos: [[36, 4], [41, 4], [37, 6], [40, 6]] },
  taller:    { nombre: 'Taller',              r: [1, 12, 8, 17],  puntos: [[3, 14], [6, 15], [2, 16], [5, 16]] },
  cerebro:   { nombre: 'Reactor de GPU',      r: [10, 12, 21, 17], puntos: [[12, 14], [19, 14], [12, 16], [19, 16], [14, 17], [17, 17]] },
  pintura:   { nombre: 'Estudio de pintura',  r: [23, 12, 31, 17], puntos: [[27, 14], [24, 15], [29, 15], [26, 16], [30, 17]] },
  bots:      { nombre: 'Sala de bots',        r: [33, 12, 42, 17], puntos: [[35, 13], [40, 13], [36, 16], [40, 16], [34, 15]] },
  claude:    { nombre: 'Mesa de Claude',      r: [1, 19, 10, 24], puntos: [[5, 21], [3, 23], [7, 23], [9, 21]] },
  descanso:  { nombre: 'Zona de descanso',    r: [12, 19, 29, 24], puntos: [[19, 20], [21, 20], [14, 21], [24, 22], [17, 23], [27, 23], [14, 23], [22, 23], [26, 21], [28, 21]] },
  trading:   { nombre: 'Sala de trading',     r: [31, 19, 35, 24], puntos: [[33, 20], [31, 21], [35, 21], [32, 23], [34, 23]] },
  fuera:     { nombre: 'Fuera de servicio',   r: [37, 19, 42, 24], puntos: [[38, 20], [40, 21], [37, 22], [39, 23], [41, 22], [38, 21], [40, 23], [37, 20], [41, 24]] }
};
const ESTACIONES_CONTRATO = ['mando', 'video', 'captacion', 'web', 'taller', 'cerebro', 'pintura', 'bots', 'claude', 'puerta', 'descanso', 'trading'];
const ESTACION_POR_DEFECTO = 'taller';  // estación desconocida → taller (contrato)
const ENTRADA = [0, 9];                 // hueco de la puerta principal (pared izquierda)
const PUESTO_GATEWAY = [16, 2.9];      // el gateway es "el edificio": su rack vive en el centro de mando

/* --------------------------------- Mapa -------------------------------- */
const MURO = 1, MUEBLE = 2;
const mapa = new Uint8Array(COLS * FILAS);
const idx = (x, y) => y * COLS + x;
function muroH(y, x0, x1) { for (let x = x0; x <= x1; x++) mapa[idx(x, y)] = MURO; }
function muroV(x, y0, y1) { for (let y = y0; y <= y1; y++) mapa[idx(x, y)] = MURO; }
function hueco(x, y) { mapa[idx(x, y)] = 0; }
function bloquear(x0, y0, x1, y1) { for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) mapa[idx(x, y)] = MUEBLE; }

muroH(0, 0, COLS - 1); muroH(FILAS - 1, 0, COLS - 1); muroV(0, 0, FILAS - 1); muroV(COLS - 1, 0, FILAS - 1);
muroH(8, 0, COLS - 1); muroH(11, 0, COLS - 1); muroH(18, 0, COLS - 1);
[6, 17, 25, 34].forEach(x => muroV(x, 1, 7));
[9, 22, 32].forEach(x => muroV(x, 12, 17));
muroV(11, 19, 24); muroV(30, 19, 24); muroV(36, 19, 24);
const PUERTAS = [];
function puerta(x, y) { hueco(x, y); PUERTAS.push([x, y]); }
[[3, 4], [11, 12], [21, 22], [29, 30], [38, 39]].forEach(([a, b]) => { puerta(a, 8); puerta(b, 8); });
[[4, 5], [15, 16], [26, 27], [37, 38]].forEach(([a, b]) => { puerta(a, 11); puerta(b, 11); puerta(a, 18); puerta(b, 18); });
puerta(11, 21); puerta(11, 22); puerta(30, 21); puerta(30, 22);
puerta(0, 9); puerta(0, 10);

// Muebles que bloquean el paso (se dibujan en el fondo).
bloquear(2, 1, 4, 2);      // torre del vigilante
bloquear(8, 2, 13, 2);     // consolas de mando
bloquear(15, 1, 16, 2);    // rack del gateway
bloquear(19, 2, 19, 2);    // cámara
bloquear(21, 1, 24, 1);    // croma
bloquear(27, 2, 28, 2); bloquear(31, 2, 32, 2); // escritorios de captación
bloquear(35, 1, 42, 1);    // estanterías
bloquear(38, 4, 39, 4);    // mesa de lectura
bloquear(1, 12, 3, 12);    // banco de trabajo
bloquear(7, 13, 7, 13);    // yunque
bloquear(10, 12, 10, 12); bloquear(21, 12, 21, 12); // racks del reactor
bloquear(14, 13, 17, 15);  // reactor
bloquear(26, 12, 26, 13);  // caballete (el lienzo con la última imagen ocupa también la casilla de arriba)
bloquear(29, 12, 31, 12);  // estante de pinturas
bloquear(37, 14, 38, 14);  // mesa de la sala de bots
bloquear(4, 20, 6, 20);    // escritorio de Claude
bloquear(1, 19, 2, 19);    // estantería de Claude
bloquear(19, 19, 22, 19);  // sofá
bloquear(15, 22, 16, 22);  // mesita
bloquear(29, 19, 29, 19);  // cafetera
bloquear(32, 19, 34, 19);  // mesa de la sala de trading
bloquear(41, 19, 42, 20);  // cajas
bloquear(42, 23, 42, 24);  // más cajas

const esTransitable = (x, y) => x >= 0 && y >= 0 && x < COLS && y < FILAS && mapa[idx(x, y)] === 0;

// Zona de cada casilla (para el suelo): id de estación o 'pasillo'.
const zona = new Array(COLS * FILAS).fill('pasillo');
for (const id in ESTACIONES) {
  const r = ESTACIONES[id].r;
  for (let y = r[1]; y <= r[3]; y++) for (let x = r[0]; x <= r[2]; x++) zona[idx(x, y)] = id;
}

// Búsqueda en anchura sobre la rejilla (4 direcciones). Devuelve lista de casillas [x,y].
const _padre = new Int32Array(COLS * FILAS);
const _cola = new Int32Array(COLS * FILAS);
function buscarRuta(x0, y0, x1, y1) {
  x0 = clamp(Math.floor(x0), 0, COLS - 1); y0 = clamp(Math.floor(y0), 0, FILAS - 1);
  if (!esTransitable(x1, y1)) return null;
  _padre.fill(-2);
  const ini = idx(x0, y0), fin = idx(x1, y1);
  let cab = 0, col = 0;
  _cola[col++] = ini; _padre[ini] = -1;
  while (cab < col) {
    const c = _cola[cab++];
    if (c === fin) break;
    const cx = c % COLS, cy = (c / COLS) | 0;
    for (let d = 0; d < 4; d++) {
      const nx = cx + (d === 0 ? 1 : d === 1 ? -1 : 0), ny = cy + (d === 2 ? 1 : d === 3 ? -1 : 0);
      if (!esTransitable(nx, ny)) continue;
      const n = idx(nx, ny);
      if (_padre[n] !== -2) continue;
      _padre[n] = c; _cola[col++] = n;
    }
  }
  if (_padre[fin] === -2) return null;
  const ruta = [];
  for (let c = fin; c !== -1 && c !== ini; c = _padre[c]) ruta.push([c % COLS, (c / COLS) | 0]);
  ruta.reverse();
  return ruta;
}

/* ------------------------- Decoración (plantas) ------------------------ */
const PLANTAS = [[1, 1], [16, 7], [18, 7], [33, 7], [42, 7], [8, 17], [10, 17], [21, 17], [23, 17], [42, 17], [1, 24], [10, 24], [12, 24], [29, 24], [35, 24]];
PLANTAS.forEach(([x, y]) => bloquear(x, y, x, y));

/* ------------------------- Fondo estático (canvas) --------------------- */
const SUELOS = {
  pasillo:   { a: '#6d6479', b: '#655c72', estilo: 'baldosa' },
  puerta:    { a: '#5d5868', b: '#555060', estilo: 'piedra' },
  mando:     { a: '#29324f', b: '#252d48', estilo: 'metal' },
  video:     { a: '#393943', b: '#33333c', estilo: 'baldosa' },
  captacion: { a: '#8a5a3c', b: '#7e5236', estilo: 'madera' },
  web:       { a: '#6e2f3a', b: '#672b36', estilo: 'moqueta' },
  taller:    { a: '#6d6860', b: '#655f58', estilo: 'hormigon' },
  cerebro:   { a: '#1b2133', b: '#181d2d', estilo: 'rejilla' },
  pintura:   { a: '#b08a60', b: '#a57f57', estilo: 'madera' },
  bots:      { a: '#2f6f6a', b: '#2a6660', estilo: 'baldosa' },
  claude:    { a: '#4a3566', b: '#44305e', estilo: 'estrellas' },
  descanso:  { a: '#9c6b45', b: '#925f3c', estilo: 'madera' },
  trading:   { a: '#203a2c', b: '#1c3427', estilo: 'baldosa' },
  fuera:     { a: '#4a4a52', b: '#44444b', estilo: 'hormigon' }
};

function crearCanvas(w, h) {
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  return c;
}
function rect(g, x, y, w, h, color) { g.fillStyle = color; g.fillRect(x, y, w, h); }

function dibujarSuelo(g, azar) {
  for (let ty = 0; ty < FILAS; ty++) {
    for (let tx = 0; tx < COLS; tx++) {
      const x = tx * TILE, y = ty * TILE;
      const z = zona[idx(tx, ty)];
      const s = SUELOS[z] || SUELOS.pasillo;
      const par = (tx + ty) & 1;
      switch (s.estilo) {
        case 'madera': {
          rect(g, x, y, TILE, TILE, s.a);
          for (let f = 0; f < 4; f++) {
            rect(g, x, y + f * 4 + 3, TILE, 1, s.b);
            const junta = ((tx * 7 + (ty * 4 + f) * 5) % 16);
            rect(g, x + junta, y + f * 4, 1, 3, s.b);
          }
          break;
        }
        case 'metal':
          rect(g, x, y, TILE, TILE, par ? s.a : s.b);
          rect(g, x, y, TILE, 1, '#343e60'); rect(g, x, y, 1, TILE, '#343e60');
          rect(g, x + 2, y + 2, 1, 1, '#4a5680'); rect(g, x + 13, y + 13, 1, 1, '#4a5680');
          break;
        case 'rejilla':
          rect(g, x, y, TILE, TILE, s.a);
          rect(g, x, y + 15, TILE, 1, '#223a55'); rect(g, x + 15, y, 1, TILE, '#223a55');
          if (azar() < 0.15) rect(g, x + 7, y + 7, 2, 2, '#2b5c7a');
          break;
        case 'moqueta':
          rect(g, x, y, TILE, TILE, s.a);
          for (let i = 0; i < 6; i++) rect(g, x + ((azar() * 16) | 0), y + ((azar() * 16) | 0), 1, 1, s.b);
          if (par) rect(g, x + 6, y + 6, 4, 4, '#7a3744');
          break;
        case 'estrellas':
          rect(g, x, y, TILE, TILE, s.a);
          for (let i = 0; i < 4; i++) rect(g, x + ((azar() * 16) | 0), y + ((azar() * 16) | 0), 1, 1, s.b);
          if (azar() < 0.18) { const sx = x + 3 + ((azar() * 10) | 0), sy = y + 3 + ((azar() * 10) | 0);
            rect(g, sx, sy - 1, 1, 3, '#d9c46a'); rect(g, sx - 1, sy, 3, 1, '#d9c46a'); }
          break;
        case 'hormigon':
          rect(g, x, y, TILE, TILE, s.a);
          for (let i = 0; i < 7; i++) rect(g, x + ((azar() * 16) | 0), y + ((azar() * 16) | 0), 1, 1, azar() < 0.5 ? s.b : '#77726a');
          if (azar() < 0.06) { g.fillStyle = 'rgba(0,0,0,0.12)'; g.fillRect(x + 3, y + 5, 7, 4); }
          break;
        case 'piedra':
          rect(g, x, y, TILE, TILE, s.a);
          rect(g, x, y + 7, TILE, 1, s.b); rect(g, x + (par ? 5 : 11), y, 1, 7, s.b); rect(g, x + (par ? 11 : 4), y + 8, 1, 8, s.b);
          break;
        default: // baldosa
          rect(g, x, y, TILE, TILE, par ? s.a : s.b);
          rect(g, x, y, TILE, 1, 'rgba(255,255,255,0.05)');
      }
    }
  }
  // Rayas de peligro en la zona "fuera de servicio"
  const r = ESTACIONES.fuera.r;
  for (let x = r[0] * TILE; x < (r[2] + 1) * TILE; x += 8) {
    rect(g, x, r[3] * TILE + 12, 4, 4, '#d6b23a'); rect(g, x + 4, r[3] * TILE + 12, 4, 4, '#2a2a2e');
  }
  // Salpicaduras de pintura
  const cols = ['#e2574c', '#4c9be2', '#f2c14e', '#6ac46a', '#b86ad6'];
  for (let i = 0; i < 14; i++) {
    const px = (23 + azar() * 9) * TILE, py = (12 + azar() * 6) * TILE;
    rect(g, px | 0, py | 0, 2 + ((azar() * 2) | 0), 2, cols[i % cols.length]);
  }
  // Alfombra de descanso
  rect(g, 23 * TILE + 4, 20 * TILE + 4, 5 * TILE - 8, 3 * TILE - 8, '#6b3d5e');
  rect(g, 23 * TILE + 7, 20 * TILE + 7, 5 * TILE - 14, 3 * TILE - 14, '#85507a');
  for (let x = 23 * TILE + 10; x < 28 * TILE - 10; x += 6) rect(g, x, 21 * TILE + 7, 3, 3, '#e0b25a');
  // Alfombra del centro de mando
  rect(g, 8 * TILE + 8, 3 * TILE + 8, 7 * TILE, 4 * TILE - 4, '#1f2742');
  rect(g, 8 * TILE + 10, 3 * TILE + 10, 7 * TILE - 4, 1, '#3fd6c6'); rect(g, 8 * TILE + 10, 7 * TILE + 1, 7 * TILE - 4, 1, '#3fd6c6');
}

function dibujarMuros(g) {
  for (let ty = 0; ty < FILAS; ty++) {
    for (let tx = 0; tx < COLS; tx++) {
      if (mapa[idx(tx, ty)] !== MURO) continue;
      const x = tx * TILE, y = ty * TILE;
      const abajoMuro = ty + 1 < FILAS && mapa[idx(tx, ty + 1)] === MURO;
      if (!abajoMuro && ty + 1 < FILAS) {
        // Cara frontal (vista 3/4)
        rect(g, x, y, TILE, 5, '#2c2740');
        rect(g, x, y + 5, TILE, 11, '#544a72');
        for (let f = 0; f < 3; f++) {
          rect(g, x, y + 8 + f * 3, TILE, 1, '#473f63');
          rect(g, x + ((f & 1) ? 3 : 10), y + 5 + f * 3, 1, 3, '#473f63');
        }
        rect(g, x, y + 15, TILE, 1, '#2a2438');
        g.fillStyle = 'rgba(0,0,0,0.28)'; g.fillRect(x, y + 16, TILE, 3);
      } else {
        rect(g, x, y, TILE, TILE, '#2c2740');
        rect(g, x + 1, y, 1, TILE, '#3a3452');
      }
    }
  }
  // Umbrales de las puertas
  for (const [x, y] of PUERTAS) {
    if (x === 0) { rect(g, 0, y * TILE, 4, TILE, '#3b7d4a'); continue; }
    if (mapa[idx(x, y - 1)] === MURO || mapa[idx(x, y + 1)] === MURO) rect(g, x * TILE, y * TILE + 6, TILE, 4, 'rgba(0,0,0,0.18)');
    else rect(g, x * TILE + 6, y * TILE, 4, TILE, 'rgba(0,0,0,0.18)');
  }
  // Ventanas en la fachada (fila 0) sobre el pasillo y salas
  for (const wx of [26, 29, 32, 36, 40]) { rect(g, wx * TILE + 3, 6, 10, 8, '#1b2440'); rect(g, wx * TILE + 3, 6, 10, 1, '#8fb3ff'); rect(g, wx * TILE + 7, 6, 1, 8, '#2c2740'); }
}

// Muebles estáticos. Las partes animadas se pintan cada fotograma.
function dibujarMuebles(g, azar) {
  const T = TILE;
  // --- Torre del vigilante
  rect(g, 2 * T + 2, 1 * T, 2, 2 * T, '#5b3b24'); rect(g, 4 * T + 12, 1 * T, 2, 2 * T, '#5b3b24');
  rect(g, 2 * T, 0 * T + 10, 3 * T, 6, '#8a5a34'); rect(g, 2 * T, 0 * T + 10, 3 * T, 1, '#b07a48');
  for (let i = 0; i < 6; i++) rect(g, 2 * T + 2 + i * 8, 0 * T + 4, 2, 6, '#6b4428');
  rect(g, 3 * T + 4, 1 * T, 8, 2 * T, '#6b4428');
  for (let i = 0; i < 5; i++) rect(g, 3 * T + 4, 1 * T + 3 + i * 6, 8, 1, '#a0703f');
  // --- Centro de mando: consolas
  rect(g, 8 * T, 2 * T + 4, 6 * T, 10, '#3a4468'); rect(g, 8 * T, 2 * T + 4, 6 * T, 2, '#56628f');
  rect(g, 8 * T, 2 * T + 14, 6 * T, 2, '#1c2238');
  for (let i = 0; i < 3; i++) { rect(g, 8 * T + 6 + i * 32, 1 * T + 6, 20, 12, '#11151f'); rect(g, 8 * T + 14 + i * 32, 2 * T + 2, 4, 3, '#11151f'); }
  // Pantallas grandes en la pared del mando
  rect(g, 8 * T + 2, 2, 5 * T + 12, 12, '#0c0f18');
  // Rack del gateway (base)
  rect(g, 15 * T + 2, 0 * T + 10, 2 * T - 4, 2 * T + 4, '#1d2130'); rect(g, 15 * T + 2, 0 * T + 10, 2 * T - 4, 2, '#3a4160');
  for (let i = 0; i < 5; i++) rect(g, 15 * T + 5, 1 * T + i * 5, 2 * T - 10, 3, '#2a3046');
  // --- Estudio de vídeo
  rect(g, 21 * T, 2, 4 * T, T + 8, '#2d8a3e'); rect(g, 21 * T, 2, 4 * T, 2, '#1f5e2b');
  for (let i = 0; i < 8; i++) rect(g, 21 * T + i * 8 + 3, 6, 1, T + 2, '#35a04a');
  rect(g, 19 * T + 7, 2 * T + 4, 2, 12, '#2a2a2a'); rect(g, 19 * T + 3, 2 * T + 14, 10, 2, '#2a2a2a');
  rect(g, 19 * T + 2, 1 * T + 12, 12, 9, '#23232b'); rect(g, 19 * T + 13, 1 * T + 14, 3, 5, '#4a4a55');
  rect(g, 18 * T + 4, 6 * T + 10, 8, 5, '#222'); rect(g, 18 * T + 4, 6 * T + 10, 8, 2, '#eee');
  // --- Oficina de captación: escritorios y tablero con mapa
  for (const dx of [27, 31]) {
    rect(g, dx * T, 2 * T + 3, 2 * T, 9, '#6b4228'); rect(g, dx * T, 2 * T + 3, 2 * T, 2, '#8e5b36');
    rect(g, dx * T + 2, 2 * T + 12, 2, 4, '#4a2d1a'); rect(g, dx * T + 2 * T - 4, 2 * T + 12, 2, 4, '#4a2d1a');
    rect(g, dx * T + 8, 1 * T + 12, 14, 8, '#222733');
    rect(g, dx * T + 21, 2 * T, 4, 3, '#c33'); // teléfono
  }
  rect(g, 28 * T + 4, 2, 3 * T + 8, 13, '#b98a55'); rect(g, 28 * T + 6, 4, 3 * T + 4, 9, '#cfe0c0');
  for (let i = 0; i < 8; i++) rect(g, 28 * T + 8 + ((azar() * 48) | 0), 5 + ((azar() * 6) | 0), 2, 2, i % 2 ? '#e2574c' : '#2e6fd8');
  // --- Biblioteca web: estanterías con libros
  const libros = ['#c0463d', '#3d7cc0', '#d6a53a', '#4f9e56', '#8a55b8', '#e07b39', '#2fa3a0'];
  rect(g, 35 * T, 0 * T + 6, 8 * T, T + 12, '#5b3b24');
  for (let fila = 0; fila < 2; fila++) {
    const by = 8 + fila * 11;
    for (let bx = 35 * T + 2; bx < 43 * T - 3;) {
      const w = 2 + ((azar() * 3) | 0), h = 7 + ((azar() * 3) | 0);
      rect(g, bx, by + (10 - h), w, h, libros[(azar() * libros.length) | 0]);
      bx += w + (azar() < 0.2 ? 2 : 0);
    }
    rect(g, 35 * T, by + 10, 8 * T, 2, '#3e2716');
  }
  rect(g, 38 * T, 4 * T + 2, 2 * T, 11, '#7a4a2a'); rect(g, 38 * T, 4 * T + 2, 2 * T, 2, '#9c6538');
  rect(g, 38 * T + 8, 4 * T + 4, 16, 6, '#f2ead8'); rect(g, 38 * T + 15, 4 * T + 4, 1, 6, '#b8ae98');
  // --- Taller: banco, yunque, panel de herramientas
  rect(g, 1 * T, 12 * T + 2, 3 * T, 11, '#7a5230'); rect(g, 1 * T, 12 * T + 2, 3 * T, 2, '#a06d40');
  rect(g, 1 * T + 6, 12 * T, 8, 3, '#888'); rect(g, 2 * T + 4, 11 * T + 14, 3, 5, '#c33'); rect(g, 3 * T, 12 * T - 1, 10, 3, '#556');
  rect(g, 1 * T + 2, 11 * T + 6, 2 * T + 8, 8, '#8a6a4a');
  for (let i = 0; i < 6; i++) rect(g, 1 * T + 5 + i * 6, 11 * T + 7, 2, 6, i % 2 ? '#aab' : '#d9a441');
  rect(g, 7 * T + 2, 13 * T + 6, 12, 5, '#3b3b44'); rect(g, 7 * T, 13 * T + 4, 16, 3, '#55555f'); rect(g, 7 * T + 5, 13 * T + 11, 6, 5, '#2a2a31');
  // --- Reactor de GPU: base
  rect(g, 14 * T - 2, 13 * T - 2, 4 * T + 4, 3 * T + 4, '#10141f');
  rect(g, 14 * T, 13 * T, 4 * T, 3 * T, '#1d2436');
  rect(g, 14 * T + 4, 13 * T + 4, 4 * T - 8, 3 * T - 8, '#0b0f18');
  for (const rx of [10, 21]) { rect(g, rx * T + 1, 11 * T + 10, 14, T + 6, '#1d2130'); rect(g, rx * T + 1, 11 * T + 10, 14, 2, '#3a4160'); }
  // --- Estudio de pintura: estante con botes, caballete (patas)
  rect(g, 29 * T, 11 * T + 10, 3 * T, 14, '#7a5230');
  for (let i = 0; i < 6; i++) rect(g, 29 * T + 3 + i * 7, 11 * T + 6, 5, 6, cols6(i));
  rect(g, 26 * T + 3, 13 * T + 4, 2, 12, '#6b4428'); rect(g, 26 * T + 11, 13 * T + 4, 2, 12, '#6b4428'); rect(g, 26 * T + 7, 13 * T + 2, 2, 14, '#5b3b24');
  // --- Sala de bots: mesa y perchas
  rect(g, 37 * T, 14 * T + 2, 2 * T, 11, '#3a6f8a'); rect(g, 37 * T, 14 * T + 2, 2 * T, 2, '#57a0c2');
  rect(g, 37 * T + 10, 13 * T + 12, 12, 7, '#20242e');
  for (const [px, py] of [[35, 13], [40, 13], [36, 16], [40, 16], [34, 15]]) {
    rect(g, px * T + 7, py * T + 10, 2, 6, '#6b4428'); rect(g, px * T + 3, py * T + 15, 10, 1, '#4a2d1a');
  }
  rect(g, 34 * T, 11 * T + 3, 3 * T, 11, '#0c1a22');
  // --- Mesa de Claude: escritorio, estantería con pociones, vela
  rect(g, 4 * T, 20 * T + 2, 3 * T, 11, '#5a3a6e'); rect(g, 4 * T, 20 * T + 2, 3 * T, 2, '#7a55a0');
  rect(g, 4 * T + 3, 20 * T + 12, 2, 4, '#3a2548'); rect(g, 7 * T - 5, 20 * T + 12, 2, 4, '#3a2548');
  rect(g, 4 * T + 26, 19 * T + 10, 12, 8, '#e8dcc0'); rect(g, 4 * T + 26, 19 * T + 12, 12, 1, '#b3a584');
  rect(g, 6 * T + 6, 19 * T + 11, 2, 5, '#f3ead0');
  rect(g, 1 * T, 18 * T + 8, 2 * T, T + 8, '#4a2d1a');
  for (let i = 0; i < 6; i++) rect(g, 1 * T + 3 + i * 5, 18 * T + 12 + (i % 2) * 7, 3, 4, ['#6ad6c4', '#d66ab0', '#e0c24a'][i % 3]);
  // --- Zona de descanso: sofá, mesita, cafetera
  rect(g, 19 * T - 2, 18 * T + 10, 4 * T + 4, 6, '#9c2f3c'); rect(g, 19 * T, 19 * T, 4 * T, 12, '#c23b4a');
  rect(g, 19 * T - 3, 19 * T, 5, 12, '#9c2f3c'); rect(g, 23 * T - 2, 19 * T, 5, 12, '#9c2f3c');
  for (let i = 1; i < 4; i++) rect(g, 19 * T + i * T, 19 * T + 1, 1, 9, '#9c2f3c');
  rect(g, 15 * T, 22 * T + 3, 2 * T, 10, '#6b4228'); rect(g, 15 * T, 22 * T + 3, 2 * T, 2, '#8e5b36');
  rect(g, 15 * T + 6, 22 * T, 4, 4, '#f2f2f2'); rect(g, 16 * T + 6, 22 * T, 4, 4, '#3fd6c6');
  rect(g, 29 * T + 2, 18 * T + 10, 12, T + 4, '#3a3a44'); rect(g, 29 * T + 4, 19 * T, 8, 5, '#15151a'); rect(g, 29 * T + 6, 19 * T + 8, 4, 4, '#f2f2f2');
  // --- Sala de trading: mesa larga con tres monitores (las velas se pintan en dibujarAnimados) y el
  // marco del panel de cotizaciones en la pared
  rect(g, 32 * T, 19 * T + 3, 3 * T, 9, '#2c3340'); rect(g, 32 * T, 19 * T + 3, 3 * T, 2, '#4a5466');
  rect(g, 32 * T + 2, 19 * T + 12, 2, 4, '#1c2028'); rect(g, 35 * T - 4, 19 * T + 12, 2, 4, '#1c2028');
  for (let i = 0; i < 3; i++) {
    const mx = 32 * T + 2 + i * 15;
    rect(g, mx - 1, 18 * T + 10, 14, 11, '#11151c');                // marco
    rect(g, mx + 5, 19 * T + 1, 2, 3, '#11151c');                   // pie
  }
  rect(g, 33 * T + 6, 19 * T + 5, 6, 3, '#d9d2c0');                  // teclado
  rect(g, 31 * T + 2, 18 * T + 2, 5 * T - 4, 9, '#0a0f0c'); rect(g, 31 * T + 2, 18 * T + 2, 5 * T - 4, 1, '#3a4a40');
  // --- Fuera de servicio: cajas y chatarra
  for (const [bx, by] of [[41, 19], [42, 19], [41, 20], [42, 20], [42, 23], [42, 24]]) {
    rect(g, bx * T + 1, by * T + 1, 14, 14, '#8a6a3a'); rect(g, bx * T + 1, by * T + 1, 14, 2, '#a88450');
    rect(g, bx * T + 7, by * T + 1, 2, 14, '#6e5230');
  }
  rect(g, 37 * T + 4, 24 * T + 4, 8, 6, '#555a66'); rect(g, 37 * T + 6, 24 * T + 2, 3, 3, '#777');
  // --- Felpudo de la entrada principal
  rect(g, 1 * T, 9 * T + 3, 13, 2 * T - 6, '#6b4428'); rect(g, 1 * T + 1, 9 * T + 4, 11, 2 * T - 8, '#8a5a34');
  for (let y = 9 * T + 6; y < 11 * T - 5; y += 3) rect(g, 1 * T + 3, y, 7, 1, '#b07a48');
  // --- Sombras de contacto bajo los muebles grandes (dan volumen)
  g.fillStyle = 'rgba(0,0,0,0.22)';
  for (const [x, y, w] of [[8 * T, 3 * T, 6 * T], [27 * T, 3 * T, 2 * T], [31 * T, 3 * T, 2 * T], [38 * T, 4 * T + 13, 2 * T],
    [1 * T, 12 * T + 13, 3 * T], [4 * T, 21 * T, 3 * T], [19 * T - 3, 19 * T + 12, 4 * T + 6], [15 * T, 22 * T + 13, 2 * T], [37 * T, 14 * T + 13, 2 * T],
    [32 * T, 19 * T + 12, 3 * T]]) {
    g.fillRect(x + 1, y, w - 2, 2);
  }
}
function cols6(i) { return ['#e2574c', '#4c9be2', '#f2c14e', '#6ac46a', '#b86ad6', '#f28a4e'][i % 6]; }

let fondo = null;
function construirFondo() {
  fondo = crearCanvas(ANCHO, ALTO);
  const g = fondo.getContext('2d');
  const azar = crearAzar(20260930);
  dibujarSuelo(g, azar);
  dibujarMuros(g);
  dibujarMuebles(g, azar);
}

/* --------------------------- Brillos (sprites) ------------------------- */
const BRILLOS = {};
function brillo(color) {
  let c = BRILLOS[color];
  if (c) return c;
  c = crearCanvas(32, 32);
  const g = c.getContext('2d');
  const gr = g.createRadialGradient(16, 16, 0, 16, 16, 16);
  gr.addColorStop(0, color); gr.addColorStop(0.35, color + '88'); gr.addColorStop(1, color + '00');
  g.fillStyle = gr; g.fillRect(0, 0, 32, 32);
  BRILLOS[color] = c;
  return c;
}
function pintarBrillo(g, color, cx, cy, radio, alfa) {
  if (alfa <= 0.01) return;
  const a = g.globalAlpha;
  g.globalAlpha = a * clamp(alfa, 0, 1);
  g.drawImage(brillo(color), cx - radio, cy - radio, radio * 2, radio * 2);
  g.globalAlpha = a;
}
// Brillo de un personaje: va a la capa de luces (gLuz), bajo el contorno oscuro de los sprites,
// para que el halo no se convierta en una mancha negra al perfilarlo.
let gLuz = null;
function brilloDe(c, g, color, cx, cy, radio, alfa) {
  if (gLuz) pintarBrillo(gLuz, color, cx, cy, radio, alfa * c.alfa);
  else pintarBrillo(g, color, cx, cy, radio, alfa);
}
// Círculo "pixelado" (filas de rectángulos) — sin antialias.
function circulo(g, cx, cy, r, color) {
  g.fillStyle = color;
  for (let dy = -r; dy <= r; dy++) {
    const w = Math.round(Math.sqrt(r * r - dy * dy));
    g.fillRect(cx - w, cy + dy, w * 2, 1);
  }
}
function engranaje(g, cx, cy, r, ang, color) {
  circulo(g, cx, cy, r, color);
  g.fillStyle = color;
  for (let i = 0; i < 6; i++) {
    const a = ang + i * Math.PI / 3;
    g.fillRect(Math.round(cx + Math.cos(a) * (r + 1)) - 1, Math.round(cy + Math.sin(a) * (r + 1)) - 1, 2, 2);
  }
  circulo(g, cx, cy, Math.max(1, r - 2), '#1b1f2c');
}

/* ----------------------- Estado de la escena --------------------------- */
// Se rellena a partir de cada instantánea para animar el decorado.
const escena = {
  gpuPct: 0, gpuFraccion: 0, gatewayOn: false, gatewayError: false,
  comfy: 'apagado', comfyProg: null, bots: 'apagado', claude: 'apagado', trading: 'apagado',
  cargando: false, modelosVivos: 0, trabajandoEn: {}, noche: 0, hora: 12, minuto: 0
};

/* ------------------- Última imagen REAL de ComfyUI --------------------- */
// Se carga con Image() desde /api/comfyui/ultima?v=<id> (mismo origen) solo cuando el servidor
// anuncia una imagen nueva; en DEMO nunca. Al cargar se reduce UNA vez a un canvas pequeño (img) y la
// imagen original se suelta: cada fotograma pinta esa copia (barato) y no queda en memoria una imagen
// de 20+ megapíxeles. img = la última cargada bien (se sigue viendo mientras llega la siguiente).
const MAX_LADO_IMAGEN = 16384, MAX_PIXELES_IMAGEN = 70e6;   // como el servidor (comfy_info.py)
const MINI_ANCHO = 640, MINI_ALTO = 800;                     // basta para la ficha (300×380 CSS) con DPR 2
const imagenComfy = { img: null, idCargada: null, idPedida: null, hora: null, pedidoPor: '', fallo: 0, idFallida: null };
function imagenLista() { return !datos.demo && !!imagenComfy.img; }
function olvidarImagen() {
  imagenComfy.img = null; imagenComfy.idCargada = null; imagenComfy.idPedida = null;
  imagenComfy.hora = null; imagenComfy.pedidoPor = '';
}
// Copia reducida (canvas) de una imagen recién cargada; null si es enorme, vacía o no se puede pintar.
function reducirImagen(im) {
  const iw = im.naturalWidth || im.width, ih = im.naturalHeight || im.height;
  if (!(iw > 0 && ih > 0) || iw > MAX_LADO_IMAGEN || ih > MAX_LADO_IMAGEN || iw * ih > MAX_PIXELES_IMAGEN) return null;
  const k = Math.min(1, MINI_ANCHO / iw, MINI_ALTO / ih);
  const cv = document.createElement('canvas');
  cv.width = Math.max(1, Math.round(iw * k)); cv.height = Math.max(1, Math.round(ih * k));
  const g = cv.getContext('2d');
  if (!g) return null;
  g.imageSmoothingEnabled = true; g.imageSmoothingQuality = 'high';
  g.drawImage(im, 0, 0, cv.width, cv.height);
  return cv;
}
function actualizarImagenComfy(inst) {
  if (datos.demo) { olvidarImagen(); return; }
  let u = null;
  for (const a of inst.agentes) if (a.tipo === 'comfyui' && a.ultimaImagen) { u = a.ultimaImagen; break; }
  if (!u) { if (imagenComfy.idPedida || imagenComfy.img) olvidarImagen(); return; }
  imagenComfy.hora = u.hora; imagenComfy.pedidoPor = u.pedidoPor;
  if (u.id === imagenComfy.idPedida) return;
  if (typeof Image !== 'function') return;
  if (performance.now() - imagenComfy.fallo < 10000 && u.id === imagenComfy.idFallida) return;
  const id = u.id, im = new Image();
  imagenComfy.idPedida = id;
  im.decoding = 'async';
  const fallo = () => {
    im.onload = im.onerror = null;
    if (imagenComfy.idPedida !== id) return;
    imagenComfy.idPedida = null; imagenComfy.idFallida = id; imagenComfy.fallo = performance.now();   // se reintenta en 10 s
  };
  im.onload = () => {
    if (imagenComfy.idPedida !== id || datos.demo) { im.onload = im.onerror = null; return; }
    let mini = null;
    try { mini = reducirImagen(im); } catch (e) { mini = null; }
    if (!mini) { fallo(); return; }   // enorme o imposible de pintar: se queda la anterior
    im.onload = im.onerror = null;
    imagenComfy.img = mini; imagenComfy.idCargada = id;
    pintarImagenDetalle(true);
  };
  im.onerror = fallo;
  im.src = '/api/comfyui/ultima?v=' + id;
}

/* ----------------------- Decorado animado ------------------------------ */
function dibujarAnimados(g, t) {
  const T = TILE;
  // Guirnalda de luces en la fachada: "el edificio" del gateway
  for (let i = 0, x = 6; x < ANCHO - 6; x += 12, i++) {
    let c = '#3a3550';
    if (escena.gatewayOn) {
      const chase = !movimientoReducido && ((t * 6) | 0) % 5 === i % 5;
      c = escena.gatewayError ? (((t * 4) | 0) % 2 ? '#ff5d6c' : '#5a2530') : chase ? '#ffffff' : ['#ffd84d', '#3fd6c6', '#ff9f43', '#b48cff'][i % 4];
    }
    rect(g, x, 1, 2, 2, c);
  }
  // Pantallas grandes del mando (gráficas)
  const mandoVivo = !!escena.trabajandoEn.mando || escena.gatewayOn;
  for (let i = 0; i < 22; i++) {
    const h = mandoVivo ? 2 + Math.round((Math.sin(t * 2.3 + i * 0.7) * 0.5 + 0.5) * 7) : 1;
    rect(g, 8 * T + 4 + i * 4, 13 - h, 3, h, i % 6 === 0 ? '#ff9f43' : '#3fd6c6');
  }
  // Monitores de las consolas
  for (let i = 0; i < 3; i++) {
    const x = 8 * T + 7 + i * 32, y = T + 7;
    const vivo = escena.gatewayOn;
    rect(g, x, y, 18, 10, vivo ? '#12403d' : '#141820');
    if (vivo) for (let l = 0; l < 4; l++) {
      const w = 3 + ((Math.sin(t * 1.7 + l * 2 + i) * 0.5 + 0.5) * 12) | 0;
      rect(g, x + 2, y + 2 + l * 2, w, 1, l === 0 ? '#9ff5ea' : '#3fd6c6');
    }
    if (vivo && Math.sin(t * 13 + i * 5) > 0.97) rect(g, x, y, 18, 10, 'rgba(255,255,255,0.15)');
  }
  // LEDs del rack del gateway
  for (let fila = 0; fila < 5; fila++) for (let k = 0; k < 4; k++) {
    let c = '#301818';
    if (escena.gatewayOn) {
      const on = Math.sin(t * (3 + k) + fila * 1.3 + k) > -0.2;
      c = escena.gatewayError ? (on ? '#ff5d6c' : '#401818') : on ? (k === 3 ? '#ffd84d' : '#5ee08a') : '#1d3a26';
    }
    rect(g, 15 * T + 7 + k * 5, T + 1 + fila * 5, 2, 1, c);
  }
  // Portátiles de captación
  const capt = !!escena.trabajandoEn.captacion;
  for (const dx of [27, 31]) {
    rect(g, dx * T + 9, T + 13, 12, 6, capt ? '#2e6fd8' : '#1a1e28');
    if (capt) rect(g, dx * T + 10, T + 14 + (((t * 4) | 0) % 4), 8, 1, '#cfe3ff');
  }
  // Piloto REC de la cámara
  if (escena.trabajandoEn.video && ((t * 2) | 0) % 2 === 0) rect(g, 19 * T + 3, T + 13, 2, 2, '#ff3344');
  // Libro de la biblioteca: páginas que pasan
  if (escena.trabajandoEn.web) { const f = ((t * 3) | 0) % 3; rect(g, 38 * T + 16 + f * 2, 4 * T + 4, 1, 6, '#9c9280'); }
  // Chispa del yunque
  if (escena.trabajandoEn.taller && Math.sin(t * 9) > 0.85) rect(g, 7 * T + 7, 13 * T + 1, 2, 2, '#ffe070');

  // Reactor de GPU: núcleo que late con el uso de la GPU
  const cx = 16 * T, cy = 14 * T + 8;
  const pct = escena.gpuPct / 100;
  const late = Math.sin(t * (2 + pct * 6)) * 0.5 + 0.5;
  const colorNucleo = escena.cargando ? '#6fd3ff' : pct > 0.85 ? '#ff7a59' : '#3fd6c6';
  pintarBrillo(g, colorNucleo, cx, cy, 26 + pct * 14 + late * 4, 0.35 + pct * 0.5);
  circulo(g, cx, cy, 9, '#0e2a33');
  circulo(g, cx, cy, 3 + Math.round(pct * 4 + late * 1.5), colorNucleo);
  circulo(g, cx, cy, 1 + Math.round(pct * 2), '#e8ffff');
  const vel = 0.6 + pct * 4 + (escena.cargando ? 3 : 0);
  for (let i = 0; i < 8; i++) {
    const a = t * vel + i * Math.PI / 4;
    rect(g, Math.round(cx + Math.cos(a) * 14) - 1, Math.round(cy + Math.sin(a) * 9) - 1, 2, 2, i % 2 ? colorNucleo : '#1f5866');
  }
  // Barras de VRAM en el marco del reactor
  const lleno = Math.round(escena.gpuFraccion * 12);
  for (let i = 0; i < 12; i++) rect(g, 14 * T + 4 + i * 5, 16 * T - 3, 4, 2, i < lleno ? (i > 9 ? '#ff5d6c' : i > 7 ? '#ffd84d' : '#5ee08a') : '#232a3c');
  // Engranajes girando cuando algo carga
  if (escena.cargando) {
    engranaje(g, cx - 10, 12 * T + 6, 4, t * 3, '#9fb3c8');
    engranaje(g, cx + 1, 12 * T + 3, 3, -t * 4, '#c8d6e5');
    engranaje(g, cx + 10, 12 * T + 7, 4, t * 3.5, '#9fb3c8');
  }
  // LEDs de los racks del reactor
  for (const rx of [10, 21]) for (let k = 0; k < 6; k++) {
    const on = escena.modelosVivos > 0 && Math.sin(t * 5 + k * 1.9 + rx) > 0;
    rect(g, rx * T + 3 + (k % 3) * 4, 11 * T + 14 + ((k / 3) | 0) * 5, 2, 2, on ? '#5ee08a' : '#1d2a22');
  }
  // Lienzo del caballete (ComfyUI): marco de madera; la imagen REAL se pinta encima, a la resolución
  // de la pantalla (dibujarImagenCaballete). Sin imagen: un boceto a lápiz.
  const E = CABALLETE, lx = E.x + 1, ly = E.y + 1, lw = E.w - 2, lh = E.h - 2;
  rect(g, E.x + 3, E.y + E.h, 2, 4, '#5b3b24'); rect(g, E.x + E.w - 5, E.y + E.h, 2, 4, '#5b3b24');   // patas
  rect(g, E.x - 1, E.y - 1, E.w + 2, E.h + 2, '#3e2716');
  rect(g, E.x, E.y, E.w, E.h, '#7a5230'); rect(g, E.x, E.y, E.w, 1, '#a06d40');
  rect(g, lx, ly, lw, lh, '#f7f3ea');
  if (!imagenLista()) {
    // boceto: horizonte y un sol a lápiz
    const hz = ly + Math.round(lh * 0.62);
    rect(g, lx + 2, hz, lw - 4, 1, '#c9c2b0'); rect(g, lx + 4, hz + 3, lw - 9, 1, '#d9d3c3'); rect(g, lx + 6, hz + 6, lw - 12, 1, '#e3ddcd');
    circulo(g, lx + lw - 6, ly + 7, 2, '#d9d3c3'); circulo(g, lx + lw - 6, ly + 7, 1, '#f7f3ea');
    if (escena.comfy === 'trabajando') {
      const p = (t * 0.15) % 1, filas = Math.round(p * lh);
      for (let r = 0; r < filas; r++) rect(g, lx, ly + r, lw, 1, r < lh * 0.45 ? '#7fb8e8' : r < lh * 0.7 ? '#6ac46a' : '#3f8a4a');
    }
  }
  // Pantalla de chat de la sala de bots
  const botsVivo = escena.bots === 'trabajando';
  rect(g, 34 * T + 1, 11 * T + 4, 3 * T - 2, 9, botsVivo ? '#10303a' : '#0c1a22');
  if (escena.bots !== 'apagado') {
    const off = botsVivo ? ((t * 6) | 0) % 8 : 0;
    for (let i = 0; i < 4; i++) {
      const bx = 34 * T + 3 + ((i * 13 + off * 2) % 40), by = 11 * T + 5 + (i % 2) * 4;
      rect(g, bx, by, 6 + (i % 3) * 2, 3, i % 2 ? '#5ee08a' : '#e8f0ff');
    }
  }
  // Sala de trading: velas en los monitores y panel de cotizaciones. Trabajando, el gráfico avanza y el
  // panel se desplaza; esperando, se quedan quietos; apagado, pantallas negras.
  const tradVivo = escena.trading !== 'apagado', tradTrab = escena.trading === 'trabajando';
  const paso = tradTrab && !movimientoReducido ? (t * 1.5) | 0 : 0;
  for (let i = 0; i < 3; i++) {
    const mx = 32 * T + 2 + i * 15, my = 18 * T + 11;
    rect(g, mx, my, 12, 9, tradVivo ? '#0b1a12' : '#141820');
    if (!tradVivo) continue;
    for (let k = 0; k < 4; k++) {
      const s = Math.sin((k + paso + i * 3) * 1.7) * 0.5 + 0.5, sube = Math.sin((k + paso) * 2.3 + i) > -0.1;
      const h = 2 + Math.round(s * 4), y = my + 1 + Math.round((1 - s) * 3);
      rect(g, mx + 1 + k * 3, y - 1, 1, h + 2, sube ? '#2c9a53' : '#a33a44');   // mecha
      rect(g, mx + 1 + k * 3, y, 2, h, sube ? '#5ee08a' : '#ff5d6c');
    }
  }
  const panelX = 31 * T + 3, panelW = 5 * T - 6;
  if (tradVivo) for (let i = 0; i < 9; i++) {
    const x = panelX + ((i * 9 + (tradTrab && !movimientoReducido ? (t * 12) | 0 : 0)) % panelW);
    if (x + 6 > panelX + panelW) continue;
    rect(g, x, 18 * T + 4, 4, 1, '#c8d6e5'); rect(g, x, 18 * T + 7, 6, 2, i % 3 === 1 ? '#ff5d6c' : '#5ee08a');
  }
  // Bola de cristal y vela de Claude
  const bolaX = 5 * T + 3, bolaY = 19 * T + 12;
  const claudeVivo = escena.claude !== 'apagado';
  if (claudeVivo) pintarBrillo(g, '#ff9d6e', bolaX, bolaY, 12 + Math.sin(t * 2) * 2, 0.55);
  circulo(g, bolaX, bolaY, 4, claudeVivo ? '#f4a27d' : '#6d6480');
  rect(g, bolaX - 2, bolaY - 2, 2, 2, '#fff3e6');
  rect(g, bolaX - 4, bolaY + 4, 8, 2, '#3a2548');
  const llama = Math.sin(t * 17) > 0 ? 1 : 0;
  rect(g, 6 * T + 6, 19 * T + 8 - llama, 2, 3 + llama, '#ffb13b'); rect(g, 6 * T + 6, 19 * T + 10, 2, 1, '#fff2a8');
  // Vapor de la cafetera
  for (let i = 0; i < 3; i++) {
    const f = ((t * 0.8 + i / 3) % 1);
    g.globalAlpha = 0.7 * (1 - f);
    rect(g, 29 * T + 7 + Math.round(Math.sin(f * 6 + i) * 1.5), 19 * T + 7 - Math.round(f * 12), 1, 1, '#ffffff');
  }
  g.globalAlpha = 1;
  // Reloj de pared de la zona de descanso (hora local real)
  const rx = 24 * T + 8, ry = 18 * T + 10;
  circulo(g, rx, ry, 5, '#2a2438'); circulo(g, rx, ry, 4, '#f3ead0');
  rect(g, rx, ry - 4, 1, 1, '#7a6a55'); rect(g, rx, ry + 3, 1, 1, '#7a6a55'); rect(g, rx - 4, ry, 1, 1, '#7a6a55'); rect(g, rx + 3, ry, 1, 1, '#7a6a55');
  const aMin = escena.minuto / 60 * Math.PI * 2 - Math.PI / 2;
  const aHora = ((escena.hora % 12) + escena.minuto / 60) / 12 * Math.PI * 2 - Math.PI / 2;
  for (let k = 1; k <= 3; k++) rect(g, rx + Math.round(Math.cos(aMin) * k), ry + Math.round(Math.sin(aMin) * k), 1, 1, '#2a2438');
  for (let k = 1; k <= 2; k++) rect(g, rx + Math.round(Math.cos(aHora) * k), ry + Math.round(Math.sin(aHora) * k), 1, 1, '#c0463d');
  rect(g, rx, ry, 1, 1, '#2a2438');
  // Farol de la torre
  rect(g, 3 * T + 6, 0 * T + 5, 4, 4, escena.noche > 0.2 ? '#ffe28a' : '#c9a55a');
  // Plantas que se mecen
  for (let i = 0; i < PLANTAS.length; i++) {
    const px = PLANTAS[i][0] * T + 8, py = PLANTAS[i][1] * T + 15;
    const s = Math.round(Math.sin(t * 1.3 + i * 1.7) * 1);
    rect(g, px - 4, py - 5, 8, 5, '#b5653a'); rect(g, px - 4, py - 5, 8, 1, '#d98452');
    rect(g, px - 1 + s, py - 12, 2, 7, '#2f7d3a');
    rect(g, px - 5 + s, py - 11, 4, 3, '#3fa04a'); rect(g, px + 1 + s, py - 13, 4, 3, '#3fa04a');
    rect(g, px - 3 + s * 2, py - 15, 4, 3, '#57c05f'); rect(g, px + s, py - 9, 4, 2, '#2f7d3a');
  }
}

// Luces que brillan de noche (se suman con 'lighter' tras el tinte).
const LUCES = [
  [3 * TILE + 8, 7, '#ffd27a', 26], [12 * TILE, 18, '#3fd6c6', 30], [16 * TILE, 14 * TILE + 8, '#3fd6c6', 40],
  [5 * TILE + 3, 19 * TILE + 12, '#ff9d6e', 24], [6 * TILE + 7, 19 * TILE + 8, '#ffb13b', 18],
  [29 * TILE + 8, 19 * TILE + 8, '#ffd27a', 16], [29 * TILE + 8, 2 * TILE + 2, '#6f9fff', 22],
  [35 * TILE + 8, 11 * TILE + 10, '#5ee08a', 20], [26 * TILE + 8, 12 * TILE + 10, '#ffe7b0', 18],
  [20 * TILE + 8, 21 * TILE, '#ffcf8a', 34], [38 * TILE + 16, 4 * TILE + 6, '#ffe7b0', 20],
  [4 * TILE, 13 * TILE, '#ffcf8a', 24], [0, 10 * TILE, '#ffe28a', 20], [33 * TILE + 8, 19 * TILE, '#5ee08a', 22]
];

/* ------------------------------ Paletas -------------------------------- */
const PALETAS = {
  'openclaw-asistente': { cuerpo: '#3fd6c6', oscuro: '#1f8a80', claro: '#9ff5ea', pantalla: '#0c2624', ojo: '#aefcff', extra: '#ffd84d' },
  'openclaw-autonomo':  { cuerpo: '#ff9f43', oscuro: '#b8651c', claro: '#ffd29e', pantalla: '#2a160a', ojo: '#fff1a8', extra: '#3fd6c6' },
  'openclaw-gateway':   { cuerpo: '#5ee08a', oscuro: '#2c9a53', claro: '#c8ffd9', ojo: '#ffffff', extra: '#ffd84d' },
  'modelo-openclaw':    { cuerpo: '#b06bff', oscuro: '#6d36b5', claro: '#e2c6ff', ojo: '#ffffff', extra: '#b06bff' },
  'llm-8080':           { cuerpo: '#4da3ff', oscuro: '#2462b0', claro: '#bfe0ff', ojo: '#ffffff', extra: '#4da3ff' },
  'llm-8082':           { cuerpo: '#5ee08a', oscuro: '#2c9a53', claro: '#c8ffd9', ojo: '#ffffff', extra: '#5ee08a' },
  comfyui:   { cuerpo: '#f4f4f4', oscuro: '#2d3550', claro: '#4c7de0', piel: '#f1c27d', pelo: '#6b4428', extra: '#d63a3a', ojo: '#1a1a1a' },
  rutina:    { cuerpo: '#c8a86a', oscuro: '#8a6d3b', claro: '#e3cc98', piel: '#e8b58a', pelo: '#5a3e2b', extra: '#9fd8ff', ojo: '#1a1a1a' },
  bots:      { cuerpo: '#3cc05a', oscuro: '#23803a', claro: '#f2d64b', piel: '#ff9f2e', pelo: '#e2463c', extra: '#3d7cc0', ojo: '#ffffff' },
  vigilante: { cuerpo: '#8b5a2b', oscuro: '#5e3a18', claro: '#d9b98a', piel: '#ff9f2e', pelo: '#6b4428', extra: '#ffe28a', ojo: '#ffffff' },
  claude:    { cuerpo: '#d97757', oscuro: '#a2502f', claro: '#f2a785', piel: '#f1c9a5', pelo: '#f4f1ea', extra: '#2b3a8c', ojo: '#1a1a1a', estrella: '#ffd84d' },
  panel:     { cuerpo: '#b48cff', oscuro: '#6f4fb0', claro: '#dccbff', pantalla: '#140f24', ojo: '#7dffb0', extra: '#ffd84d' },
  // Herramientas de imágenes: Journi es un viajero-fotógrafo; las demás, aprendices de pintor.
  'journi-imagenes': { cuerpo: '#4f8a5b', oscuro: '#2f5a3a', claro: '#9fd08f', piel: '#e8b58a', pelo: '#8a5a34', extra: '#e0c27a', ojo: '#1a1a1a', lente: '#9fd8ff' },
  'estudio-zimage':  { cuerpo: '#2e3a5c', oscuro: '#1c2238', claro: '#6f86c9', piel: '#f1c27d', pelo: '#2a1d14', extra: '#3fd6c6', ojo: '#1a1a1a' },
  'panel-workflows': { cuerpo: '#5c2e4e', oscuro: '#3a1d31', claro: '#c96fae', piel: '#e8b58a', pelo: '#5a3e2b', extra: '#ffd84d', ojo: '#1a1a1a' },
  'generador-local': { cuerpo: '#3d5c2e', oscuro: '#243a1a', claro: '#8fc96f', piel: '#f1c9a5', pelo: '#6b4428', extra: '#ff9f43', ojo: '#1a1a1a' },
  // Bot de trading: robot dorado con la pantalla en verde de cotizaciones.
  'bot-trading':     { cuerpo: '#e0b84a', oscuro: '#8a6a1f', claro: '#fff0b0', pantalla: '#0b1a12', ojo: '#5ee08a', extra: '#5ee08a' },
  otro:      { cuerpo: '#9aa3b5', oscuro: '#5d6477', claro: '#d0d6e2', pantalla: '#161a24', ojo: '#9fe7ff', extra: '#ff7ab6' }
};
function hslHex(h, s, l) {
  s /= 100; l /= 100;
  const k = n => (n + h / 30) % 12, a = s * Math.min(l, 1 - l);
  const f = n => Math.round(255 * (l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1))))).toString(16).padStart(2, '0');
  return '#' + f(0) + f(8) + f(4);
}
function paletaPara(id, tipo) {
  if (PALETAS[id]) return PALETAS[id];
  if (tipo !== 'otro' && tipo !== 'modelo' && tipo !== 'openclaw' && PALETAS[tipo]) return PALETAS[tipo];
  const h = hashTexto(id) % 360;
  const base = tipo === 'openclaw' ? PALETAS['openclaw-asistente'] : PALETAS.otro;
  return Object.assign({}, base, { cuerpo: hslHex(h, 65, 62), oscuro: hslHex(h, 55, 38), claro: hslHex(h, 80, 82), extra: hslHex(h, 70, 60) });
}
function paletaGris(P) {
  const r = {};
  for (const k in P) {
    const c = P[k];
    const n = parseInt(c.slice(1), 16);
    const lum = Math.round((((n >> 16) & 255) * 0.3 + ((n >> 8) & 255) * 0.59 + (n & 255) * 0.11) * 0.75 + 20);
    const hx = clamp(lum, 0, 255).toString(16).padStart(2, '0');
    r[k] = '#' + hx + hx + hx;
  }
  return r;
}

/* ------------------------------ Sprites -------------------------------- */
// (fx, fy) = pies del personaje en píxeles lógicos. b = balanceo vertical.
function mirada(c, t) {
  if (c.andando) return c.dir;
  const s = Math.sin(t * 0.45 + c.fase * 7);
  return s > 0.7 ? 1 : s < -0.7 ? -1 : 0;
}
function parpadea(c, t) { return ((t + c.fase * 3) % 3.7) < 0.13; }
function luzEstado(c, t) {
  const col = COLOR_ESTADO[c.estado] || '#b9c3ff';
  if (!movimientoReducido && (c.estado === 'trabajando' || c.estado === 'error') && ((t * 4 + c.fase) | 0) % 2) return '#ffffff';
  return col;
}
function ojosSimples(g, x1, x2, y, c, t, P, tam) {
  if (c.estado === 'dormido' || c.estado === 'apagado' || parpadea(c, t)) {
    rect(g, x1, y + tam - 1, tam, 1, P.ojo); rect(g, x2, y + tam - 1, tam, 1, P.ojo);
  } else {
    const col = c.estado === 'error' ? '#ff5d6c' : P.ojo;
    const dy = c.estado === 'pensando' ? -1 : 0;
    rect(g, x1, y + dy, tam, tam, col); rect(g, x2, y + dy, tam, tam, col);
  }
}
function piernas(g, fx, fy, c, color) {
  const up0 = c.andando && c.paso === 0 ? 1 : 0, up1 = c.andando && c.paso === 1 ? 1 : 0;
  rect(g, fx - 4, fy - 4 - up0, 3, 4 - (up0 ? 0 : 0), color);
  rect(g, fx + 1, fy - 4 - up1, 3, 4, color);
}

function spriteRobot(g, fx, fy, c, t, P, b, tv) {
  piernas(g, fx, fy, c, P.oscuro);
  const y0 = fy - 10 + b;
  rect(g, fx - 5, y0, 10, 7, P.cuerpo); rect(g, fx - 5, y0, 10, 1, P.claro); rect(g, fx - 5, y0 + 6, 10, 1, P.oscuro);
  rect(g, fx - 1, y0 + 2, 2, 2, luzEstado(c, t));
  const trab = c.estado === 'trabajando' && !c.andando;
  const bi = trab ? (((t * 12 + c.fase * 5) | 0) % 2) : 0;
  const sw = c.andando ? (c.paso ? 1 : -1) : 0;
  rect(g, fx - 7, y0 + 1 - bi + sw, 2, 5, P.oscuro);
  rect(g, fx + 5, y0 + 1 - (trab ? 1 - bi : 0) - sw, 2, 5, P.oscuro);
  const hy = y0 - 8, m = mirada(c, t);
  if (tv) {
    rect(g, fx - 6, hy, 12, 8, P.cuerpo); rect(g, fx - 5, hy + 1, 10, 6, P.pantalla);
    for (let i = 0; i < 4; i++) {
      const h = c.estado === 'apagado' ? 1 : 1 + ((Math.sin(t * 3 + i * 1.4 + c.fase) * 0.5 + 0.5) * 4 | 0);
      rect(g, fx - 4 + i * 2 + (i > 1 ? 1 : 0), hy + 6 - h, 1, h, P.ojo);
    }
  } else {
    rect(g, fx - 5, hy + 1, 10, 7, P.cuerpo); rect(g, fx - 5, hy + 1, 10, 1, P.claro);
    rect(g, fx - 4, hy + 2, 8, 5, P.pantalla);
    ojosSimples(g, fx - 3 + m, fx + 1 + m, hy + 3, c, t, P, 2);
  }
  rect(g, fx, hy - 2, 1, 3, P.oscuro);
  rect(g, fx - 1, hy - 4, 3, 2, c.estado === 'apagado' ? P.oscuro : luzEstado(c, t));
}

function spriteBlob(g, fx, fy, c, t, P) {
  const s = Math.sin(t * 3 + c.fase * 6);
  const salto = c.andando ? Math.round(Math.abs(Math.sin(c.dist * 3)) * 4) : 0;
  const flota = c.andando ? 0 : Math.round(Math.sin(t * 1.6 + c.fase * 4) * 1.2) - 1;
  const w = 12 + Math.round(s), h = 10 - Math.round(s);
  const by = fy - salto + flota, x0 = fx - (w >> 1);
  if (c.estado !== 'apagado' && c.estado !== 'dormido') brilloDe(c, g, P.cuerpo, fx, by - (h >> 1), 14, c.estado === 'trabajando' || c.estado === 'pensando' ? 0.7 : 0.35);
  rect(g, x0 + 2, by - h, w - 4, h, P.cuerpo);
  rect(g, x0, by - h + 3, w, h - 4, P.cuerpo);
  rect(g, x0 + 1, by - h + 1, w - 2, h - 1, P.cuerpo);
  rect(g, x0 + 1, by - 2, w - 2, 1, P.oscuro);
  rect(g, x0 + 3, by - h + 2, 3, 1, P.oscuro); rect(g, x0 + 6, by - h + 3, 3, 1, P.oscuro); rect(g, x0 + 5, by - h + 1, 1, 2, P.oscuro);
  rect(g, x0 + 2, by - h + 2, 1, 2, P.claro);
  const m = mirada(c, t), ey = by - 6;
  if (c.estado === 'dormido' || c.estado === 'apagado' || parpadea(c, t)) {
    rect(g, fx - 3 + m, ey + 1, 2, 1, P.oscuro); rect(g, fx + 1 + m, ey + 1, 2, 1, P.oscuro);
  } else {
    rect(g, fx - 3 + m, ey, 2, 2, '#ffffff'); rect(g, fx + 1 + m, ey, 2, 2, '#ffffff');
    rect(g, fx - 2 + m, ey + 1, 1, 1, '#1a1a2a'); rect(g, fx + 2 + m, ey + 1, 1, 1, '#1a1a2a');
  }
  if (c.estado === 'trabajando' && ((t * 8) | 0) % 2) rect(g, fx - 1 + m, ey + 3, 2, 1, P.oscuro);
}

function spritePintor(g, fx, fy, c, t, P, b) {
  piernas(g, fx, fy, c, P.oscuro);
  const y0 = fy - 11 + b;
  rect(g, fx - 5, y0, 10, 7, P.cuerpo); rect(g, fx - 5, y0 + 2, 10, 1, P.claro); rect(g, fx - 5, y0 + 4, 10, 1, P.claro);
  rect(g, fx - 7, y0 + 1, 2, 5, P.cuerpo); rect(g, fx - 7, y0 + 5, 2, 1, P.piel);
  const trab = c.estado === 'trabajando' && !c.andando;
  const dy = trab ? Math.round(Math.sin(t * 8 + c.fase) * 2) : 0;
  rect(g, fx + 5, y0 + 1 + dy, 2, 4, P.cuerpo); rect(g, fx + 5, y0 + 5 + dy, 2, 1, P.piel);
  rect(g, fx + 7, y0 - 2 + dy, 1, 6, '#6b4428');
  rect(g, fx + 7, y0 - 3 + dy, 1, 2, trab ? cols6(((t * 2) | 0)) : P.extra);
  const hy = y0 - 7, m = mirada(c, t);
  rect(g, fx - 4, hy, 8, 7, P.piel);
  rect(g, fx - 4, hy + 1, 1, 4, P.pelo); rect(g, fx + 3, hy + 1, 1, 4, P.pelo);
  ojosSimples(g, fx - 2 + m, fx + 1 + m, hy + 3, c, t, P, 1);
  rect(g, fx - 2 + m, hy + 5, 4, 1, P.pelo);
  rect(g, fx - 5, hy - 1, 10, 2, P.extra); rect(g, fx - 3, hy - 2, 7, 1, P.extra); rect(g, fx + 1, hy - 3, 1, 1, P.extra);
}

// Journi: viajero-fotógrafo con sombrero de ala ancha, mochila y cámara (flash al trabajar).
function spriteViajero(g, fx, fy, c, t, P, b) {
  piernas(g, fx, fy, c, '#3b3f58');
  const y0 = fy - 11 + b, d = c.dir >= 0 ? 1 : -1;
  const mx = d > 0 ? fx - 8 : fx + 5;                     // mochila a la espalda
  rect(g, mx, y0, 3, 8, P.extra); rect(g, mx, y0 + 3, 3, 1, P.pelo);
  rect(g, fx - 5, y0, 10, 7, P.cuerpo); rect(g, fx - 5, y0, 10, 1, P.claro); rect(g, fx - 5, y0 + 6, 10, 1, P.oscuro);
  rect(g, fx - 3, y0, 1, 3, '#2a2a33'); rect(g, fx + 2, y0, 1, 3, '#2a2a33');   // correa
  const trab = c.estado === 'trabajando' && !c.andando;
  const cy = trab ? y0 - 3 : y0 + 2;                     // trabajando: la cámara sube a la cara
  rect(g, fx - 2 + d, cy, 6, 4, '#2a2a33'); rect(g, fx - 1 + d, cy - 1, 2, 1, '#2a2a33');
  rect(g, fx + 1 + d, cy + 1, 2, 2, P.lente || '#9fd8ff');
  rect(g, fx + 5, y0 + 1 - (trab ? 3 : 0), 2, 5, P.cuerpo); rect(g, fx + 5, y0 + 5 - (trab ? 3 : 0), 2, 1, P.piel);
  rect(g, fx - 7, y0 + 1, 2, 5, P.cuerpo); rect(g, fx - 7, y0 + 5, 2, 1, P.piel);
  if (trab && !movimientoReducido && ((t * 1.3 + c.fase) % 1.6) < 0.12) {
    brilloDe(c, g, '#ffffff', fx + 2 + d, cy + 1, 12, 0.9);
    rect(g, fx + 1 + d, cy - 2, 3, 1, '#ffffff');
  }
  const hy = y0 - 7, m = mirada(c, t);
  rect(g, fx - 4, hy, 8, 7, P.piel);
  if (!trab) ojosSimples(g, fx - 2 + m, fx + 1 + m, hy + 3, c, t, P, 1);
  rect(g, fx - 6, hy - 1, 12, 2, P.pelo);                // ala del sombrero
  rect(g, fx - 3, hy - 4, 7, 3, P.pelo); rect(g, fx - 3, hy - 2, 7, 1, P.extra);
}

function spriteDetective(g, fx, fy, c, t, P, b) {
  piernas(g, fx, fy, c, '#4a3524');
  const y0 = fy - 11 + b;
  rect(g, fx - 5, y0, 10, 8, P.cuerpo); rect(g, fx - 6, y0 + 6, 12, 2, P.cuerpo);
  rect(g, fx - 5, y0 + 4, 10, 1, P.oscuro); rect(g, fx - 1, y0, 2, 3, P.claro);
  rect(g, fx - 7, y0 + 1, 2, 5, P.cuerpo);
  const trab = c.estado === 'trabajando' && !c.andando;
  const mx = fx + 8 + (trab ? Math.round(Math.sin(t * 3 + c.fase) * 2) : 0);
  const my = y0 + (trab ? Math.round(Math.cos(t * 2.3) * 1) : 1);
  rect(g, fx + 5, y0 + 1, 2, 4, P.cuerpo);
  rect(g, mx - 1, my + 3, 1, 3, '#5a3e2b');
  rect(g, mx - 2, my - 2, 4, 1, '#c9a227'); rect(g, mx - 2, my + 2, 4, 1, '#c9a227');
  rect(g, mx - 3, my - 1, 1, 3, '#c9a227'); rect(g, mx + 2, my - 1, 1, 3, '#c9a227');
  rect(g, mx - 2, my - 1, 4, 3, P.extra);
  if (trab && ((t * 3) | 0) % 2) rect(g, mx - 1, my - 1, 1, 1, '#ffffff');
  const hy = y0 - 6, m = mirada(c, t);
  rect(g, fx - 4, hy, 8, 6, P.piel);
  ojosSimples(g, fx - 2 + m, fx + 1 + m, hy + 2, c, t, P, 1);
  rect(g, fx - 6, hy, 12, 1, P.pelo); rect(g, fx - 4, hy - 3, 8, 3, P.pelo); rect(g, fx - 4, hy - 1, 8, 1, '#2a1d14');
}

function spriteLoro(g, fx, fy, c, t, P, b) {
  const trab = c.estado === 'trabajando';
  const aleteo = (trab || c.andando) ? ((t * 10 + c.fase) | 0) % 2 : 0;
  const d = c.dir >= 0 ? 1 : -1;
  rect(g, fx - 2, fy - 2, 1, 2, P.piel); rect(g, fx + 1, fy - 2, 1, 2, P.piel);
  rect(g, fx - 1 - d * 2, fy - 4, 2, 5, P.pelo); rect(g, fx - d * 2, fy - 3, 1, 5, P.extra);
  const y0 = fy - 11 + b;
  rect(g, fx - 4, y0, 8, 9, P.cuerpo); rect(g, fx - 2, y0 + 3, 4, 5, P.claro);
  const wx = d > 0 ? fx - 5 : fx + 3;
  rect(g, wx, y0 + 2 - aleteo * 2, 2, 5, P.oscuro);
  rect(g, fx - 3, y0 - 5, 7, 6, P.cuerpo); rect(g, fx - 1, y0 - 7, 2, 2, P.pelo); rect(g, fx, y0 - 8, 1, 1, P.pelo);
  const ex = d > 0 ? fx : fx - 2;
  if (c.estado === 'dormido' || c.estado === 'apagado' || parpadea(c, t)) rect(g, ex, y0 - 3, 2, 1, '#111');
  else { rect(g, ex, y0 - 4, 2, 2, '#ffffff'); rect(g, ex + (d > 0 ? 1 : 0), y0 - 3, 1, 1, '#111'); }
  const bx = d > 0 ? fx + 4 : fx - 5;
  rect(g, bx, y0 - 3, 2, 2, P.piel);
  if (trab && ((t * 8) | 0) % 2) rect(g, bx, y0, 2, 1, P.piel);
}

function spriteBuho(g, fx, fy, c, t, P, b) {
  const y0 = fy - 13 + b;
  const alas = c.andando ? ((t * 10) | 0) % 2 : 0;
  rect(g, fx - 5, y0 + 2, 10, 10, P.cuerpo); rect(g, fx - 6, y0 + 4, 12, 7, P.cuerpo);
  rect(g, fx - 7, y0 + 5 - alas, 2, 5, P.oscuro); rect(g, fx + 5, y0 + 5 - alas, 2, 5, P.oscuro);
  rect(g, fx - 3, y0 + 7, 6, 5, P.claro);
  rect(g, fx - 2, y0 + 8, 1, 1, P.oscuro); rect(g, fx + 1, y0 + 8, 1, 1, P.oscuro); rect(g, fx - 1, y0 + 10, 1, 1, P.oscuro);
  rect(g, fx - 5, y0, 2, 2, P.oscuro); rect(g, fx + 3, y0, 2, 2, P.oscuro);
  const blanco = escena.noche > 0.4 && c.estado !== 'apagado' ? P.extra : '#ffffff';
  if (c.estado === 'dormido' || c.estado === 'apagado' || parpadea(c, t)) {
    rect(g, fx - 5, y0 + 4, 4, 1, P.oscuro); rect(g, fx + 1, y0 + 4, 4, 1, P.oscuro);
  } else {
    rect(g, fx - 5, y0 + 2, 4, 4, blanco); rect(g, fx + 1, y0 + 2, 4, 4, blanco);
    const sc = Math.round(Math.sin(t * (c.estado === 'trabajando' ? 3 : 0.7) + c.fase * 5));
    const px = clamp(sc, -1, 1);
    rect(g, fx - 4 + px + (px < 0 ? 0 : 0), y0 + 3, 2, 2, '#1a1a1a'); rect(g, fx + 2 + px, y0 + 3, 2, 2, '#1a1a1a');
  }
  rect(g, fx - 1, y0 + 5, 2, 2, P.piel);
  rect(g, fx - 3, fy - 1, 2, 1, P.piel); rect(g, fx + 1, fy - 1, 2, 1, P.piel);
}

function spriteMago(g, fx, fy, c, t, P, b) {
  const up0 = c.andando && c.paso === 0 ? 1 : 0, up1 = c.andando && c.paso === 1 ? 1 : 0;
  rect(g, fx - 3, fy - 1 - up0, 2, 1, '#3a2548'); rect(g, fx + 1, fy - 1 - up1, 2, 1, '#3a2548');
  const y0 = fy - 12 + b;
  rect(g, fx - 4, y0, 8, 4, P.cuerpo); rect(g, fx - 5, y0 + 4, 10, 4, P.cuerpo); rect(g, fx - 6, y0 + 8, 12, 3, P.cuerpo);
  rect(g, fx - 6, y0 + 10, 12, 1, P.oscuro); rect(g, fx - 4, y0 + 4, 8, 1, P.extra);
  rect(g, fx - 7, y0 + 2, 3, 4, P.oscuro); rect(g, fx - 7, y0 + 6, 2, 1, P.piel);
  const sx = fx + 6;
  rect(g, sx, y0 - 5, 1, 16, '#7a4a2a');
  const trab = c.estado === 'trabajando';
  const orbe = c.estado === 'apagado' ? P.oscuro : trab ? ['#ffd84d', '#9ff5ea', '#ffb3e6'][((t * 3) | 0) % 3] : P.estrella;
  if (c.estado !== 'apagado') brilloDe(c, g, '#ffd84d', sx, y0 - 7, trab ? 9 : 6, trab ? 0.8 : 0.4);
  rect(g, sx - 1, y0 - 8, 3, 3, orbe);
  rect(g, fx + 4, y0 + 2, 2, 3, P.oscuro); rect(g, fx + 5, y0 + 4, 1, 1, P.piel);
  const hy = y0 - 6, m = mirada(c, t);
  rect(g, fx - 3, hy, 6, 6, P.piel);
  ojosSimples(g, fx - 2 + m, fx + 1 + m, hy + 2, c, t, P, 1);
  rect(g, fx - 3, hy + 4, 6, 3, P.pelo); rect(g, fx - 2, hy + 7, 4, 1, P.pelo);
  const pico = Math.round(Math.sin(t * 1.5 + c.fase) * 1);
  rect(g, fx - 6, hy - 1, 12, 2, P.extra);
  rect(g, fx - 4, hy - 3, 8, 2, P.extra); rect(g, fx - 3, hy - 5, 6, 2, P.extra);
  rect(g, fx - 2 + pico, hy - 7, 4, 2, P.extra); rect(g, fx - 1 + pico * 2, hy - 9, 3, 2, P.extra); rect(g, fx + 1 + pico * 2, hy - 10, 2, 1, P.extra);
  const tw = ((t * 2 + c.fase * 3) | 0) % 3;
  rect(g, fx - 2, hy - 3, 1, 1, tw === 0 ? '#ffffff' : P.estrella);
  rect(g, fx + 1, hy - 5, 1, 1, tw === 1 ? '#ffffff' : P.estrella);
  rect(g, fx + pico, hy - 7, 1, 1, tw === 2 ? '#ffffff' : P.estrella);
}

/* ----------------------------- Partículas ------------------------------ */
const PT_CHISPA = 0, PT_FLOTA = 1, PT_CHECK = 2, PT_CRUZ = 3, PT_HUMO = 4;
const particulas = [];
for (let i = 0; i < MAX_PARTICULAS; i++) particulas.push({ vivo: false, x: 0, y: 0, vx: 0, vy: 0, vida: 0, max: 1, color: '#fff', tipo: 0, tam: 1 });
function emitir(x, y, vx, vy, vida, color, tipo, tam) {
  for (let i = 0; i < MAX_PARTICULAS; i++) {
    const p = particulas[i];
    if (p.vivo) continue;
    p.vivo = true; p.x = x; p.y = y; p.vx = vx; p.vy = vy; p.vida = vida; p.max = vida; p.color = color; p.tipo = tipo; p.tam = tam;
    return p;
  }
  return null;
}
const COLORES_RAFAGA = ['#5ee08a', '#ffd84d', '#ffffff', '#3fd6c6'];
function rafaga(x, y, colores, n) {
  if (movimientoReducido || document.hidden) return;
  for (let i = 0; i < n; i++) {
    const a = Math.random() * Math.PI * 2, v = 25 + Math.random() * 45;
    emitir(x, y, Math.cos(a) * v, Math.sin(a) * v - 30, 0.5 + Math.random() * 0.5, colores[i % colores.length], PT_CHISPA, Math.random() < 0.3 ? 2 : 1);
  }
}
function actualizarParticulas(dt) {
  for (let i = 0; i < MAX_PARTICULAS; i++) {
    const p = particulas[i];
    if (!p.vivo) continue;
    p.vida -= dt;
    if (p.vida <= 0) { p.vivo = false; continue; }
    if (p.tipo === PT_CHISPA) p.vy += 110 * dt;
    else if (p.tipo === PT_HUMO) { p.vx *= 0.98; }
    p.x += p.vx * dt; p.y += p.vy * dt;
  }
}
function dibujarParticulas(g) {
  for (let i = 0; i < MAX_PARTICULAS; i++) {
    const p = particulas[i];
    if (!p.vivo) continue;
    const f = p.vida / p.max;
    const x = Math.round(p.x), y = Math.round(p.y);
    g.globalAlpha = p.tipo === PT_HUMO ? 0.5 * f : Math.min(1, f * 1.6);
    if (p.tipo === PT_CHECK) {
      rect(g, x - 4, y - 1, 9, 7, '#10301c');
      rect(g, x - 3, y + 1, 2, 2, p.color); rect(g, x - 1, y + 3, 2, 2, p.color); rect(g, x + 1, y + 1, 2, 2, p.color); rect(g, x + 3, y - 1, 1, 2, p.color);
    } else if (p.tipo === PT_CRUZ) {
      rect(g, x - 4, y - 1, 9, 8, '#3a0f16');
      for (let k = 0; k < 5; k++) { rect(g, x - 2 + k, y + k, 1, 1, p.color); rect(g, x + 2 - k, y + k, 1, 1, p.color); }
    } else if (p.tipo === PT_HUMO) {
      const s = p.tam + Math.round((1 - f) * 3);
      rect(g, x - (s >> 1), y - (s >> 1), s, s, p.color);
    } else {
      rect(g, x, y, p.tam, p.tipo === PT_FLOTA && p.tam > 1 ? p.tam - 1 : p.tam, p.color);
    }
  }
  g.globalAlpha = 1;
}

/* ----------------------------- Personajes ------------------------------ */
const ALTURAS = { openclaw: 23, otro: 23, panel: 21, modelo: 13, comfyui: 21, rutina: 20, bots: 20, vigilante: 15, claude: 27, gateway: 40 };
const personajes = new Map();     // id -> Personaje
const ordenDibujo = [];           // reutilizado cada fotograma

// ¿Se pinta gris en el almacén "Fuera de servicio"? Solo si está apagado, o si está ausente sin nada
// que contar. Un ausente dormido (p. ej. la rutina programada esperando su hora) duerme en su sala,
// y un error se ve donde ocurre.
function fueraDeServicio(a) {
  return a.estado === 'apagado' || (!a.presente && a.estado !== 'dormido' && a.estado !== 'error');
}
function estacionEfectiva(a) {
  if (a.tipo === 'gateway') return 'mando';
  if (fueraDeServicio(a)) return 'fuera';
  return ESTACIONES_CONTRATO.indexOf(a.estacion) >= 0 ? a.estacion : ESTACION_POR_DEFECTO;
}

class Personaje {
  constructor(a, orden, x, y) {
    this.id = a.id; this.orden = orden;
    this.a = a; this.tipo = a.tipo; this.estado = a.estado;
    this.P = paletaPara(a.id, a.tipo); this.Pgris = paletaGris(this.P);
    this.x = x; this.y = y;
    this.ruta = []; this.meta = null; this.casilla = null;
    this.andando = false; this.paso = 0; this.dist = 0; this.dir = 1;
    this.fase = (hashTexto(a.id) % 1000) / 1000;
    this.alfa = 0; this.retirar = false;
    this.tEfecto = 0; this.tHumo = 0;
    this.desvanecido = fueraDeServicio(a);
    this.altura = ALTURAS[a.tipo] || 22;
    this.fijo = a.tipo === 'gateway';
    this.burbuja = null;             // caché de líneas de texto de la burbuja
  }
  get px() { return Math.round(this.x * TILE); }
  get py() { return Math.round(this.y * TILE + 5); }
}

function irA(c, tx, ty) {
  if (c.fijo) return;
  if (c.casilla && c.casilla[0] === tx && c.casilla[1] === ty) return;
  c.casilla = [tx, ty];
  const cx = Math.floor(c.x), cy = Math.floor(c.y);
  const ruta = buscarRuta(cx, cy, tx, ty);
  if (ruta) {
    // Si estaba a medio camino entre casillas, primero vuelve al centro de la suya.
    if (Math.abs(c.x - cx - 0.5) > 0.02 || Math.abs(c.y - cy - 0.5) > 0.02) ruta.unshift([cx, cy]);
    c.ruta = ruta;
  } else { c.x = tx + 0.5; c.y = ty + 0.5; c.ruta = []; }
}
function colocarEn(c, tx, ty) { c.casilla = [tx, ty]; c.x = tx + 0.5; c.y = ty + 0.5; c.ruta = []; }

function efectoTrabajo(c) {
  const x = c.px + c.dir * 5, y = c.py - c.altura * 0.55;
  const est = c.a.estacion, r = Math.random;
  switch (est) {
    case 'taller': emitir(x, y + 4, (r() - 0.5) * 60, -30 - r() * 30, 0.45, r() < 0.5 ? '#ffe070' : '#ff9f43', PT_CHISPA, 1); break;
    case 'pintura': emitir(x + 3, y - 2, (r() - 0.5) * 30, -20 - r() * 20, 0.7, cols6((r() * 6) | 0), PT_CHISPA, 2); break;
    case 'web': emitir(x, y, (r() - 0.5) * 10, -14, 1.1, '#f2ead8', PT_FLOTA, 3); break;
    case 'bots': emitir(x + c.dir * 3, y - 6, c.dir * 6, -12, 1.2, r() < 0.5 ? '#e8f0ff' : '#5ee08a', PT_FLOTA, 3); break;
    case 'video': emitir(x, y - 4, (r() - 0.5) * 20, -18, 0.5, '#ffffff', PT_FLOTA, 2); break;
    case 'captacion': emitir(x + 3, y - 2, (r() - 0.5) * 16, -16, 0.9, '#9fd8ff', PT_FLOTA, 1); break;
    case 'mando': emitir(x, y, (r() - 0.5) * 12, -20, 0.9, r() < 0.5 ? '#5ee08a' : '#3fd6c6', PT_FLOTA, 1); break;
    case 'cerebro': emitir(x, y, (r() - 0.5) * 16, -16, 1.0, '#6fd3ff', PT_FLOTA, 1); break;
    case 'claude': emitir(c.px + 6 + (r() - 0.5) * 8, c.py - c.altura + 12, (r() - 0.5) * 16, -14, 0.9, r() < 0.5 ? '#ffd84d' : '#ffffff', PT_FLOTA, 1); break;
    default: emitir(x, y, (r() - 0.5) * 30, -25, 0.6, '#ffd84d', PT_CHISPA, 1);
  }
}

function actualizarPersonaje(c, dt) {
  const objetivo = c.retirar ? 0 : c.desvanecido ? 0.42 : 1;
  const k = Math.min(1, dt * 2.5);
  c.alfa += (objetivo - c.alfa) * k;
  if (c.ruta.length) {
    const sig = c.ruta[0];
    const gx = sig[0] + 0.5, gy = sig[1] + 0.5;
    const dx = gx - c.x, dy = gy - c.y, d = Math.sqrt(dx * dx + dy * dy);
    const prisa = 1 + Math.max(0, c.ruta.length - 12) / 12;   // trayectos largos: paso ligero
    const v = VELOCIDAD * prisa * dt * (c.desvanecido ? 0.7 : 1);
    if (d <= v) { c.x = gx; c.y = gy; c.ruta.shift(); } else { c.x += dx / d * v; c.y += dy / d * v; }
    if (Math.abs(dx) > 0.05) c.dir = dx > 0 ? 1 : -1;
    c.dist += Math.min(v, d);
    c.paso = ((c.dist * 3) | 0) % 2;
    c.andando = true;
  } else {
    c.andando = false;
  }
  if (c.desvanecido || c.retirar || movimientoReducido || escenaApagada()) return;
  if (!c.andando && c.estado === 'trabajando') {
    c.tEfecto -= dt;
    if (c.tEfecto <= 0) { c.tEfecto = 0.16 + Math.random() * 0.26; efectoTrabajo(c); }
  }
  if (c.estado === 'error') {
    c.tHumo -= dt;
    if (c.tHumo <= 0) { c.tHumo = 0.28; emitir(c.px + (Math.random() - 0.5) * 6, c.py - c.altura, (Math.random() - 0.5) * 6, -12, 1.4, '#7a7a86', PT_HUMO, 2); }
  }
}

function letraZ(g, x, y, s, color) {
  rect(g, x, y, s, 1, color);
  for (let i = 1; i < s - 1; i++) rect(g, x + s - 1 - i, y + i, 1, 1, color);
  rect(g, x, y + s - 1, s, 1, color);
}

function dibujarEfectos(g, c, fx, fy, t) {
  const top = fy - c.altura;
  switch (c.estado) {
    case 'pensando': {
      rect(g, fx + 3, top - 1, 2, 2, '#ffffff'); rect(g, fx + 5, top - 4, 3, 2, '#ffffff');
      rect(g, fx + 7, top - 13, 14, 8, '#ffffff'); rect(g, fx + 8, top - 14, 12, 10, '#ffffff');
      const n = ((t * 3 + c.fase * 4) | 0) % 4;
      for (let i = 0; i < 3; i++) rect(g, fx + 10 + i * 3, top - 10, 2, 2, i < n ? '#2a2540' : '#c9c4dc');
      break;
    }
    case 'dormido':
      for (let i = 0; i < 3; i++) {
        const f = (t * 0.45 + i / 3 + c.fase) % 1;
        g.globalAlpha = c.alfa * (f < 0.15 ? f / 0.15 : 1 - (f - 0.15) / 0.85);
        letraZ(g, fx + 4 + Math.round(f * 7 + Math.sin(f * 7) * 1.5), top - 2 - Math.round(f * 14), f > 0.5 ? 4 : 3, '#dfe6ff');
      }
      g.globalAlpha = c.alfa;
      break;
    case 'error':
      if (movimientoReducido || ((t * 3) | 0) % 2 === 0) {
        rect(g, fx - 2, top - 13, 5, 11, '#1a0a0e');
        rect(g, fx - 1, top - 12, 3, 6, '#ff5d6c'); rect(g, fx - 1, top - 5, 3, 2, '#ff5d6c');
      }
      break;
    case 'esperando':
      // Un agente de OpenClaw solo "espera" cuando necesita tu permiso: cartel amarillo con "?".
      if (c.tipo === 'openclaw') {
        const y = top - 13 + (movimientoReducido ? 0 : Math.round(Math.sin(t * 4 + c.fase * 6)));
        rect(g, fx - 3, y, 7, 10, '#ffd84d'); rect(g, fx - 3, y + 9, 7, 1, '#c9a227');
        rect(g, fx - 1, y + 2, 3, 1, '#2a2540'); rect(g, fx + 1, y + 3, 1, 1, '#2a2540');
        rect(g, fx, y + 4, 2, 1, '#2a2540'); rect(g, fx, y + 5, 1, 1, '#2a2540'); rect(g, fx, y + 7, 1, 1, '#2a2540');
      }
      break;
    case 'cargando':
      engranaje(g, fx + 8, top - 5, 3, t * 4, '#9fdcff');
      engranaje(g, fx + 14, top - 9, 2, -t * 5, '#c8e8ff');
      break;
  }
}

function anillo(g, fx, fy, color, t, grande) {
  const a = g.globalAlpha;
  g.globalAlpha = 0.6 + Math.sin(t * 6) * 0.35;
  const w = grande ? 16 : 7;
  rect(g, fx - w, fy - 2, w * 2, 1, color); rect(g, fx - w, fy + 2, w * 2, 1, color);
  rect(g, fx - w - 2, fy - 1, 2, 3, color); rect(g, fx + w, fy - 1, 2, 3, color);
  g.globalAlpha = a;
}

// Anillo de selección y sombra en el suelo (van directamente al suelo, sin contorno).
function dibujarSombra(g, c, t) {
  const fx = c.px, fy = c.py;
  g.globalAlpha = c.alfa;
  if (c.id === ui.seleccion) anillo(g, fx, fy, '#3fd6c6', t, c.fijo);
  else if (c.id === ui.hover) anillo(g, fx, fy, '#ffffff', t, c.fijo);
  g.globalAlpha = c.alfa;
  if (!c.fijo) {
    g.fillStyle = 'rgba(0,0,0,0.3)';
    g.fillRect(fx - 5, fy - 1, 10, 2); g.fillRect(fx - 4, fy - 2, 8, 4);
  }
  g.globalAlpha = 1;
}

// Sin conexión: los datos son viejos, todos los personajes se pintan en gris y sin efectos.
const escenaApagada = () => datos.modo === 'sinconexion' || datos.modo === 'conectando';
function dibujarPersonaje(g, c, t) {
  const fx = c.px, fy = c.py;
  const gris = c.desvanecido || escenaApagada();
  const P = gris ? c.Pgris : c.P;
  g.globalAlpha = c.alfa;
  const quieto = c.andando || movimientoReducido ? 0 : 1;
  const vel = c.estado === 'trabajando' ? 9 : c.estado === 'dormido' ? 1.2 : 2.2;
  const b = c.andando ? -(c.paso) : (c.estado === 'apagado' ? 0 : Math.round(Math.sin(t * vel + c.fase * 6) * 0.6 * quieto));
  const figura = FIGURA_ID[c.id];
  if (figura === 'viajero') spriteViajero(g, fx, fy, c, t, P, b);
  else if (figura === 'pintor') spritePintor(g, fx, fy, c, t, P, b);
  else switch (c.tipo) {
    case 'modelo': spriteBlob(g, fx, fy, c, t, P); break;
    case 'comfyui': spritePintor(g, fx, fy, c, t, P, b); break;
    case 'rutina': spriteDetective(g, fx, fy, c, t, P, b); break;
    case 'bots': spriteLoro(g, fx, fy, c, t, P, b); break;
    case 'vigilante': spriteBuho(g, fx, fy, c, t, P, b); break;
    case 'claude': spriteMago(g, fx, fy, c, t, P, b); break;
    case 'gateway': break; // el rack del edificio ya se pinta en el decorado
    case 'panel': spriteRobot(g, fx, fy, c, t, P, b, true); break;
    default: spriteRobot(g, fx, fy, c, t, P, b, false);
  }
  if (!gris && !c.retirar) dibujarEfectos(g, c, fx, fy, t);
  g.globalAlpha = 1;
}

/* ------------------------------- Render -------------------------------- */
const lienzo = document.getElementById('lienzo');
const ctx = lienzo.getContext('2d');
const escenaCanvas = crearCanvas(ANCHO, ALTO);
const gBajo = escenaCanvas.getContext('2d');
// Capa de personajes y su silueta: sirven para perfilar todos los sprites con 1 px oscuro.
const capaCanvas = crearCanvas(ANCHO, ALTO), gCapa = capaCanvas.getContext('2d');
const siluetaCanvas = crearCanvas(ANCHO, ALTO), gSilueta = siluetaCanvas.getContext('2d');
const vista = { dpr: 1, w: 1, h: 1, s: 1, ox: 0, oy: 0, fuente: '', fuenteChica: '', fuenteRotulo: '', px: 11, lh: 13 };
const ui = { seleccion: null, hover: null, caballete: false };
const FAMILIA = 'Consolas, "Lucida Console", "Courier New", monospace';

function redimensionar() {
  const r = lienzo.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(r.width * dpr)), h = Math.max(1, Math.round(r.height * dpr));
  if (lienzo.width !== w) lienzo.width = w;
  if (lienzo.height !== h) lienzo.height = h;
  const bruto = Math.min(w / ANCHO, h / ALTO);
  // Escalado entero (píxeles nítidos) cuando cabe al menos x2; si no, fraccionario.
  const s = bruto >= 2 ? Math.floor(bruto) : Math.max(0.25, bruto);
  vista.dpr = dpr; vista.w = w; vista.h = h; vista.s = s;
  vista.ox = Math.floor((w - ANCHO * s) / 2); vista.oy = Math.floor((h - ALTO * s) / 2);
  const cssEscala = s / dpr;
  vista.px = Math.round(clamp(cssEscala * 5.6, 11, 15) * dpr);
  vista.lh = Math.round(vista.px * 1.25);
  vista.fuente = 'bold ' + vista.px + 'px ' + FAMILIA;
  vista.fuenteChica = Math.round(vista.px * 0.86) + 'px ' + FAMILIA;
  vista.fuenteRotulo = 'bold ' + Math.max(Math.round(10 * dpr), Math.round(vista.px * 0.82)) + 'px ' + FAMILIA;
  for (const c of personajes.values()) c.burbuja = null;   // recalcular textos
}
const aPantallaX = wx => vista.ox + wx * vista.s;
const aPantallaY = wy => vista.oy + wy * vista.s;

function calcularNoche(d) {
  const h = d.getHours() + d.getMinutes() / 60;
  if (h >= 22 || h < 6) return 1;
  if (h >= 19) return (h - 19) / 3;
  if (h < 8) return 1 - (h - 6) / 2;
  return 0;
}
function aplicarLuz(g) {
  const n = escena.noche;
  if (n > 0.01) { g.globalAlpha = 0.5 * n; rect(g, 0, 0, ANCHO, ALTO, '#141a4a'); }
  const calido = n > 0 && n < 1 ? Math.sin(n * Math.PI) * 0.12 : 0;
  if (calido > 0.01) { g.globalAlpha = calido; rect(g, 0, 0, ANCHO, ALTO, '#ff8a3d'); }
  g.globalAlpha = 1;
  if (n > 0.05) {
    g.globalCompositeOperation = 'lighter';
    for (let i = 0; i < LUCES.length; i++) { const L = LUCES[i]; pintarBrillo(g, L[2], L[0], L[1], L[3], 0.5 * n); }
    for (const c of personajes.values()) {
      if (c.desvanecido || c.retirar || c.estado === 'dormido') continue;
      pintarBrillo(g, c.tipo === 'modelo' ? c.P.cuerpo : '#fff2c8', c.px, c.py - (c.altura >> 1), 14, 0.22 * n);
    }
    g.globalCompositeOperation = 'source-over';
  }
}

const porProfundidad = (a, b) => (a.y - b.y) || (a.orden - b.orden);
function dibujar(t) {
  gBajo.imageSmoothingEnabled = false;
  gBajo.drawImage(fondo, 0, 0);
  dibujarAnimados(gBajo, t);
  ordenDibujo.length = 0;
  for (const c of personajes.values()) ordenDibujo.push(c);
  ordenDibujo.sort(porProfundidad);
  for (let i = 0; i < ordenDibujo.length; i++) dibujarSombra(gBajo, ordenDibujo[i], t);
  // Personajes en su capa (los brillos van al suelo, bajo el contorno).
  gCapa.clearRect(0, 0, ANCHO, ALTO);
  gLuz = gBajo;
  for (let i = 0; i < ordenDibujo.length; i++) dibujarPersonaje(gCapa, ordenDibujo[i], t);
  gLuz = null;
  if (ordenDibujo.length) {
    // Contorno: silueta oscura desplazada 1 px en las cuatro direcciones, y encima los sprites.
    gSilueta.globalCompositeOperation = 'source-over';
    gSilueta.clearRect(0, 0, ANCHO, ALTO);
    gSilueta.drawImage(capaCanvas, 0, 0);
    gSilueta.globalCompositeOperation = 'source-in';
    gSilueta.fillStyle = '#120d1d';
    gSilueta.fillRect(0, 0, ANCHO, ALTO);
    gSilueta.globalCompositeOperation = 'source-over';
    gBajo.globalAlpha = 0.8;
    gBajo.drawImage(siluetaCanvas, 1, 0); gBajo.drawImage(siluetaCanvas, -1, 0);
    gBajo.drawImage(siluetaCanvas, 0, 1); gBajo.drawImage(siluetaCanvas, 0, -1);
    gBajo.globalAlpha = 1;
    gBajo.drawImage(capaCanvas, 0, 0);
  }
  dibujarParticulas(gBajo);
  aplicarLuz(gBajo);

  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.imageSmoothingEnabled = false;
  ctx.fillStyle = '#0b0a10';
  ctx.fillRect(0, 0, vista.w, vista.h);
  ctx.drawImage(escenaCanvas, vista.ox, vista.oy, ANCHO * vista.s, ALTO * vista.s);
  dibujarImagenCaballete(t);
  const sinConexion = escenaApagada();
  if (sinConexion) {   // sin datos o datos viejos: la escena se apaga
    ctx.fillStyle = datos.algunaVezOk ? 'rgba(8,6,16,0.45)' : 'rgba(8,6,16,0.6)';
    ctx.fillRect(vista.ox, vista.oy, ANCHO * vista.s, ALTO * vista.s);
  }
  dibujarRotulos();
  dibujarEtiquetas(t);
  dibujarBurbujas(t);
  dibujarPreviaCaballete();
  if (sinConexion) dibujarAvisoConexion();
}

// La última imagen REAL de ComfyUI en el lienzo del caballete: se pinta sobre el mapa ya escalado,
// a la resolución de la pantalla y con suavizado (solo esta imagen; el resto es pixel art).
function dibujarImagenCaballete(t) {
  const im = imagenComfy.img;
  if (!im || datos.demo) return;
  const iw = im.naturalWidth || im.width, ih = im.naturalHeight || im.height;
  if (!(iw > 0 && ih > 0)) return;
  const E = CABALLETE, s = vista.s;
  const bx = aPantallaX(E.x + 1), by = aPantallaY(E.y + 1), bw = (E.w - 2) * s, bh = (E.h - 2) * s;
  const k = Math.min(bw / iw, bh / ih), w = iw * k, h = ih * k;
  const x = bx + (bw - w) / 2, y = by + (bh - h) / 2;
  const pintando = escena.comfy === 'trabajando';
  ctx.save();
  ctx.fillStyle = '#1b1712';
  ctx.fillRect(bx, by, bw, bh);
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = 'high';
  ctx.globalAlpha = pintando ? 0.7 : escenaApagada() ? 0.55 : 1;
  ctx.drawImage(im, x, y, w, h);
  ctx.globalAlpha = 1;
  if (pintando && !movimientoReducido) {   // pincelada que barre el lienzo: está pintando otra
    const f = (t * 0.35) % 1;
    ctx.fillStyle = 'rgba(255,255,255,0.35)';
    ctx.fillRect(bx, by + f * bh, bw, Math.max(1, bh * 0.12));
  }
  if (escena.noche > 0.05) { ctx.fillStyle = 'rgba(20,26,74,' + (0.15 * escena.noche).toFixed(3) + ')'; ctx.fillRect(bx, by, bw, bh); }
  ctx.restore();
  ctx.imageSmoothingEnabled = false;
}

// Cartel sobre el mapa cuando no hay conexión con el servidor (nunca se inventan datos).
function dibujarAvisoConexion() {
  const d = vista.dpr;
  let texto;
  if (datos.modo === 'conectando') texto = 'Conectando con el servidor…';
  else if (!datos.algunaVezOk) texto = 'Sin conexión con el servidor · reintentando';
  else {
    const seg = Math.max(0, Math.round((Date.now() - datos.ultimoOk) / 1000));
    texto = 'Sin conexión con el servidor · reintentando · datos de ' + (seg < 60 ? 'hace ' + seg + ' s' : haceCuanto(new Date(datos.ultimoOk), new Date()));
  }
  ctx.font = vista.fuente;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  const w = Math.min(vista.w - 8 * d, ctx.measureText(texto).width + 24 * d), h = vista.px + 14 * d;
  const x = Math.round(vista.w / 2 - w / 2), y = Math.round(Math.max(6 * d, vista.oy + 8 * d));
  ctx.fillStyle = '#3a0f16'; ctx.fillRect(x, y, w, h);
  ctx.fillStyle = '#ff5d6c'; ctx.fillRect(x, y, w, 2 * d); ctx.fillRect(x, y + h - 2 * d, w, 2 * d);
  ctx.fillStyle = '#ffe3e6';
  ctx.fillText(texto, vista.w / 2, y + h / 2 + d * 0.5, w - 12 * d);
}

function cajaRedondeada(g, x, y, w, h, r) {
  g.beginPath();
  g.moveTo(x + r, y); g.lineTo(x + w - r, y); g.quadraticCurveTo(x + w, y, x + w, y + r);
  g.lineTo(x + w, y + h - r); g.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  g.lineTo(x + r, y + h); g.quadraticCurveTo(x, y + h, x, y + h - r);
  g.lineTo(x, y + r); g.quadraticCurveTo(x, y, x + r, y);
  g.closePath();
}

// Rótulos de las salas (texto nítido sobre el mapa escalado).
function dibujarRotulos() {
  const d = vista.dpr;
  ctx.font = vista.fuenteRotulo;
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'left';
  for (const id in ESTACIONES) {
    const e = ESTACIONES[id];
    const x = aPantallaX(e.r[0] * TILE + 2), y = aPantallaY((e.r[1] - 1) * TILE + 10);
    const w = ctx.measureText(e.nombre).width + 10 * d, h = vista.px + 4 * d;
    ctx.fillStyle = 'rgba(12,10,22,0.82)';
    ctx.fillRect(x, y - h / 2, w, h);
    ctx.fillStyle = id === 'fuera' ? '#d6b23a' : '#3fd6c6';
    ctx.fillRect(x, y - h / 2, 2 * d, h);
    ctx.fillStyle = '#e9e3ff';
    ctx.fillText(e.nombre, x + 6 * d, y + d * 0.5);
  }
}

const etiquetas = [];   // rectángulos ya colocados este fotograma (reutilizados)
function dibujarEtiquetas(t) {
  const d = vista.dpr;
  ctx.font = vista.fuenteChica;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  let n = 0;
  for (let i = 0; i < ordenDibujo.length; i++) {
    const c = ordenDibujo[i];
    const destacado = c.id === ui.seleccion || c.id === ui.hover;
    if (c.retirar || (c.desvanecido && !destacado)) continue;
    const nombre = c.a.nombre;
    if (c.etqTexto !== nombre || c.etqFuente !== ctx.font) { c.etqTexto = nombre; c.etqFuente = ctx.font; c.etqAncho = ctx.measureText(nombre).width; }
    const w = c.etqAncho + 8 * d, h = vista.px + 2 * d;
    const x = aPantallaX(c.px);
    let y = aPantallaY(c.py + 6) + vista.px * 0.3;
    // Si choca con otra etiqueta cercana, baja una fila (vecinos en el sofá, etc.).
    for (let intento = 0; intento < 3; intento++) {
      let choca = false;
      for (let j = 0; j < n; j++) {
        const o = etiquetas[j];
        if (Math.abs(o.x - x) < (o.w + w) / 2 + d && Math.abs(o.y - y) < h) { y = o.y + h + d; choca = true; }
      }
      if (!choca) break;
    }
    if (n === etiquetas.length) etiquetas.push({ x: 0, y: 0, w: 0 });
    const r = etiquetas[n++]; r.x = x; r.y = y; r.w = w;
    ctx.globalAlpha = Math.max(0.3, c.alfa);
    ctx.fillStyle = destacado ? 'rgba(20,60,58,0.92)' : 'rgba(12,10,22,0.72)';
    ctx.fillRect(Math.round(x - w / 2), Math.round(y - h / 2), Math.round(w), Math.round(h));
    ctx.fillStyle = c.id === ui.seleccion ? '#3fd6c6' : c.desvanecido ? '#b0aac8' : '#ffffff';
    ctx.fillText(nombre, x, y + d * 0.5);
  }
  ctx.globalAlpha = 1;
}

// Parte el texto en como mucho maxLineas líneas que quepan en maxW (con "…" si sobra).
function envolver(texto, maxW, maxLineas) {
  const tope = maxLineas || 2;
  const palabras = texto.split(' ');
  const lineas = [];
  let actual = '';
  for (let i = 0; i < palabras.length; i++) {
    const prueba = actual ? actual + ' ' + palabras[i] : palabras[i];
    if (ctx.measureText(prueba).width <= maxW || !actual) { actual = prueba; continue; }
    lineas.push(actual); actual = palabras[i];
    if (lineas.length === tope) break;
  }
  if (lineas.length < tope && actual) { lineas.push(actual); actual = ''; }
  const sobra = lineas.length === tope && !!actual;
  for (let k = 0; k < lineas.length; k++) {
    let l = lineas[k];
    const debeCortar = ctx.measureText(l).width > maxW || (k === lineas.length - 1 && sobra);
    if (!debeCortar) continue;
    while (l.length > 1 && ctx.measureText(l + '…').width > maxW) l = l.slice(0, -1);
    lineas[k] = l.trimEnd() + '…';
  }
  let ancho = 0;
  for (const l of lineas) ancho = Math.max(ancho, ctx.measureText(l).width);
  return { lineas, ancho };
}

const PRIORIDAD = { error: 0, trabajando: 1, cargando: 2, pensando: 3, esperando: 4, dormido: 5, apagado: 6 };
const burbujas = [];
const porPrioridad = (p, q) => (p.pri - q.pri) || (q.ay - p.ay);
// Un agente de OpenClaw en "esperando" está pidiendo permiso: eso siempre se anuncia.
const pidePermiso = c => c.estado === 'esperando' && c.tipo === 'openclaw';
function quiereBurbuja(c, t) {
  if (c.retirar || !c.a.actividad) return false;
  if (c.id === ui.seleccion || c.id === ui.hover) return true;
  if (c.desvanecido || escenaApagada()) return false;   // sin conexión no se anuncian datos viejos
  if (c.estado === 'trabajando' || c.estado === 'pensando' || c.estado === 'cargando' || c.estado === 'error' || pidePermiso(c)) return true;
  return t - c.tActividad < 5;      // cambios recientes se anuncian un momento
}
// Obstáculos para los bocadillos: los bocadillos ya colocados y los demás personajes (cuerpo + nombre),
// para que un bocadillo no tape a un vecino (p. ej. dos modelos uno encima de otro en el reactor).
const cuerpos = [];
let nCuerpos = 0;
function chocaBurbuja(b, i) {
  for (let j = 0; j < i; j++) {
    const o = burbujas[j];
    if (b.x < o.x + o.w + 2 && b.x + b.w + 2 > o.x && b.y < o.y + o.h + 2 && b.y + b.h + 2 > o.y) return o;
  }
  for (let j = 0; j < nCuerpos; j++) {
    const o = cuerpos[j];
    if (o.c !== b.c && b.x < o.x + o.w && b.x + b.w > o.x && b.y < o.y + o.h && b.y + b.h > o.y) return o;
  }
  return null;
}
function prepararCuerpos() {
  nCuerpos = 0;
  const s = vista.s;
  for (let i = 0; i < ordenDibujo.length; i++) {
    const c = ordenDibujo[i];
    if (c.retirar || c.fijo || c.alfa < 0.2) continue;
    if (nCuerpos === cuerpos.length) cuerpos.push({ x: 0, y: 0, w: 0, h: 0, c: null });
    const o = cuerpos[nCuerpos++];
    o.c = c;
    o.x = aPantallaX(c.px - 7); o.w = 14 * s;
    o.y = aPantallaY(c.py - c.altura); o.h = (c.altura + 6) * s + (c.desvanecido ? 0 : vista.px);
  }
  if (imagenLista()) {   // los bocadillos tampoco tapan el lienzo con la última imagen
    if (nCuerpos === cuerpos.length) cuerpos.push({ x: 0, y: 0, w: 0, h: 0, c: null });
    const o = cuerpos[nCuerpos++], E = CABALLETE;
    o.c = null; o.x = aPantallaX(E.x - 1); o.y = aPantallaY(E.y - 1); o.w = (E.w + 2) * s; o.h = (E.h + 2) * s;
  }
}

// ¿El puntero está sobre el lienzo del caballete? (en píxeles de pantalla del canvas)
function enCaballete(mx, my) {
  const E = CABALLETE, wx = (mx - vista.ox) / vista.s, wy = (my - vista.oy) / vista.s;
  return wx >= E.x - 1 && wx <= E.x + E.w + 1 && wy >= E.y - 1 && wy <= E.y + E.h + 1;
}
// Al pasar el ratón por el caballete: la última imagen en grande, junto al lienzo.
function dibujarPreviaCaballete() {
  const im = imagenComfy.img;
  if (!ui.caballete || !im || datos.demo) return;
  const iw = im.naturalWidth || im.width, ih = im.naturalHeight || im.height;
  if (!(iw > 0 && ih > 0)) return;
  const d = vista.dpr, maxW = 190 * d, maxH = 260 * d, pad = 6 * d;
  const k = Math.min(maxW / iw, maxH / ih), w = Math.round(iw * k), h = Math.round(ih * k);
  const E = CABALLETE;
  let x = aPantallaX(E.x + E.w + 3), y = aPantallaY(E.y) - h / 2;
  if (x + w + pad * 2 > vista.w - 2) x = aPantallaX(E.x - 3) - w - pad * 2;
  y = clamp(y, 2, Math.max(2, vista.h - h - pad * 2 - vista.lh - 2));
  ctx.save();
  ctx.fillStyle = '#3e2716'; ctx.fillRect(x, y, w + pad * 2, h + pad * 2 + vista.lh);
  ctx.strokeStyle = '#000'; ctx.lineWidth = 2 * d; ctx.strokeRect(x, y, w + pad * 2, h + pad * 2 + vista.lh);
  ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
  ctx.drawImage(im, x + pad, y + pad, w, h);
  ctx.font = vista.fuenteChica; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillStyle = '#f2e4c8';
  const pie = 'Última imagen' + (imagenComfy.hora ? ' · ' + horaCorta(imagenComfy.hora).slice(0, 5) : '');
  ctx.fillText(pie, x + pad + w / 2, y + pad * 1.5 + h + vista.lh / 2, w);
  ctx.restore();
  ctx.imageSmoothingEnabled = false;
}
function dibujarBurbujas(t) {
  const d = vista.dpr, pad = 5 * d, cola = 6 * d;
  // ~22-28 caracteres por línea: casi todas las actividades reales (≤ 40 car.) caben en 2 líneas.
  const maxW = Math.round(Math.min(210 * d, Math.max(150 * d, vista.s * 80)));
  ctx.font = vista.fuente;
  ctx.textAlign = 'left';
  ctx.textBaseline = 'top';
  burbujas.length = 0;
  for (let i = 0; i < ordenDibujo.length; i++) {
    const c = ordenDibujo[i];
    if (!quiereBurbuja(c, t)) continue;
    // Con título de vídeo o prompt de imagen, hasta 3 líneas (que se vea también la fase).
    const nLineas = (c.a.video || c.a.prompt) ? 3 : 2;
    if (!c.burbuja || c.burbuja.texto !== c.a.actividad || c.burbuja.maxW !== maxW || c.burbuja.nLineas !== nLineas) {
      const r = envolver(c.a.actividad, maxW, nLineas);
      c.burbuja = { texto: c.a.actividad, maxW, nLineas, lineas: r.lineas, ancho: r.ancho, x: 0, y: 0, w: 0, h: 0, ax: 0, ay: 0, pie: 0, abajo: false, c: null, pri: 0 };
    }
    const b = c.burbuja;
    b.c = c; b.abajo = false;
    b.w = Math.ceil(b.ancho + pad * 2); b.h = b.lineas.length * vista.lh + pad * 2 - 2 * d;
    b.ax = aPantallaX(c.px); b.ay = aPantallaY(c.py - c.altura - (c.estado === 'pensando' ? 14 : 2));
    b.pie = aPantallaY(c.py + 1);
    b.bajo = aPantallaY(c.py + 6) + vista.px * 0.8 + 4 * d;   // justo bajo la etiqueta del nombre
    b.x = clamp(b.ax - b.w / 2, 2, vista.w - b.w - 2);
    b.y = Math.max(2, b.ay - b.h - cola);
    b.pri = c.id === ui.seleccion ? -2 : c.id === ui.hover ? -1 : pidePermiso(c) ? 0 : (PRIORIDAD[c.estado] || 5);
    burbujas.push(b);
  }
  burbujas.sort(porPrioridad);
  if (burbujas.length > MAX_BURBUJAS) burbujas.length = MAX_BURBUJAS;   // con muchos agentes, solo los más importantes
  // Evita solapes: cada burbuja sube hasta quedar libre; si no cabe arriba, prueba bajo los pies.
  if (burbujas.length) prepararCuerpos();
  for (let i = 0; i < burbujas.length; i++) {
    const b = burbujas[i], yIni = b.y;
    let o, n = 0;
    while ((o = chocaBurbuja(b, i)) && n++ < 12) b.y = o.y - b.h - 3 * d;
    if (b.y >= 2 && !chocaBurbuja(b, i)) continue;
    b.y = b.bajo; b.abajo = true; n = 0;
    while ((o = chocaBurbuja(b, i)) && n++ < 12) b.y = o.y + o.h + 3 * d;
    if (b.y + b.h > vista.h - 2 || chocaBurbuja(b, i)) { b.y = Math.max(2, yIni); b.abajo = false; }  // último recurso
  }
  for (let i = burbujas.length - 1; i >= 0; i--) {
    const b = burbujas[i], c = b.c;
    const borde = COLOR_ESTADO[c.estado] || '#b9c3ff';
    ctx.globalAlpha = c.desvanecido ? 0.75 : 1;
    // cola (hacia la cabeza, o hacia los pies si el bocadillo quedó debajo)
    const colaX = clamp(b.ax, b.x + 6 * d, b.x + b.w - 6 * d), colaY = b.abajo ? b.y : b.y + b.h, finY = b.abajo ? b.pie : b.ay;
    ctx.strokeStyle = '#1a1628'; ctx.lineWidth = 3 * d;
    ctx.beginPath(); ctx.moveTo(colaX, colaY); ctx.lineTo(b.ax, finY); ctx.stroke();
    ctx.strokeStyle = '#fbf8ff'; ctx.lineWidth = 1.5 * d;
    ctx.beginPath(); ctx.moveTo(colaX, colaY); ctx.lineTo(b.ax, finY); ctx.stroke();
    cajaRedondeada(ctx, b.x, b.y, b.w, b.h, 4 * d);
    ctx.fillStyle = '#fbf8ff'; ctx.fill();
    ctx.lineWidth = 2 * d; ctx.strokeStyle = '#1a1628'; ctx.stroke();
    ctx.fillStyle = borde; ctx.fillRect(b.x + 2 * d, b.y + 2 * d, 3 * d, b.h - 4 * d);
    ctx.fillStyle = '#211c33';
    for (let k = 0; k < b.lineas.length; k++) ctx.fillText(b.lineas[k], b.x + pad + 2 * d, b.y + pad - d + k * vista.lh);
    if (c.a.progreso != null && c.estado !== 'apagado') {
      ctx.fillStyle = '#d8d2ea'; ctx.fillRect(b.x + pad, b.y + b.h - 4 * d, b.w - pad * 2, 2 * d);
      ctx.fillStyle = borde; ctx.fillRect(b.x + pad, b.y + b.h - 4 * d, (b.w - pad * 2) * clamp(c.a.progreso, 0, 1), 2 * d);
    }
  }
  ctx.globalAlpha = 1;
}

function personajeEn(mx, my) {
  const wx = (mx - vista.ox) / vista.s, wy = (my - vista.oy) / vista.s;
  let mejor = null;
  for (const c of personajes.values()) {
    if (c.retirar) continue;
    const fx = c.px, fy = c.py, hw = c.fijo ? 16 : 9;
    if (wx >= fx - hw && wx <= fx + hw && wy >= fy - c.altura - 3 && wy <= fy + 5) {
      if (!mejor || c.y > mejor.y) mejor = c;
    }
  }
  return mejor;
}

/* --------------------- Normalización de los datos ---------------------- */
function normalizarAgente(a) {
  if (!a || typeof a !== 'object') return null;
  const id = textoSeguro(a.id, 64);
  if (!id) return null;
  const tipo = TIPOS.indexOf(a.tipo) >= 0 ? a.tipo : 'otro';
  const presente = a.presente === true;
  const estado = ESTADOS.indexOf(a.estado) >= 0 ? a.estado : (presente ? 'esperando' : 'apagado');
  const detalles = [];
  if (a.detalles && typeof a.detalles === 'object' && !Array.isArray(a.detalles)) {
    for (const k of Object.keys(a.detalles)) {
      if (detalles.length >= 14) break;
      const v = a.detalles[k];
      if (v === null || v === undefined || typeof v === 'object') continue;
      const kk = textoSeguro(k, 24), vv = textoSeguro(typeof v === 'boolean' ? (v ? 'sí' : 'no') : v, 64);
      if (kk) detalles.push([kk, vv]);
    }
  }
  const progreso = (typeof a.progreso === 'number' && Number.isFinite(a.progreso)) ? clamp(a.progreso, 0, 1) : null;
  return Object.assign({
    id, tipo, presente, estado, progreso, detalles,
    nombre: textoSeguro(a.nombre, 30) || id,
    actividad: textoSeguro(a.actividad, 60),
    estacion: (typeof a.estacion === 'string' && ESTACIONES_CONTRATO.indexOf(a.estacion) >= 0) ? a.estacion : ESTACION_POR_DEFECTO,
    desde: parsearFecha(a.desde)
  }, normalizarOpcionales(a));
}
// Campos opcionales del contrato: ComfyUI (en_cola, prompt, pedido_por, ultima_imagen) y vídeo.
const entero = (v, max) => (Number.isInteger(v) && v >= 0 && v <= max) ? v : null;
function normalizarOpcionales(a) {
  const r = { enCola: entero(a.en_cola, 99999), prompt: textoSeguro(a.prompt, 90), pedidoPor: textoSeguro(a.pedido_por, 40),
    ultimaImagen: null, video: null };
  const u = a.ultima_imagen;
  if (u && typeof u === 'object' && typeof u.id === 'string' && RE_ID_IMAGEN.test(u.id)) {
    r.ultimaImagen = { id: u.id, hora: parsearFecha(u.hora), pedidoPor: textoSeguro(u.pedido_por, 40) };
  }
  const v = a.video;
  if (v && typeof v === 'object' && !Array.isArray(v)) {
    r.video = {
      tipo: v.tipo === 'imagen' ? 'imagen' : 'video', titulo: textoSeguro(v.titulo, 60), prompt: textoSeguro(v.prompt, 90),
      marca: textoSeguro(v.marca, 40), escenas: entero(v.escenas, 999), fase: FASES_VIDEO.indexOf(v.fase) >= 0 ? v.fase : null,
      faseTexto: textoSeguro(v.fase_texto, 30), hechas: entero(v.hechas, 999), total: entero(v.total, 999),
      aspecto: (typeof v.aspecto === 'string' && /^\d{1,2}:\d{1,2}$/.test(v.aspecto)) ? v.aspecto : '',
      idiomas: Array.isArray(v.idiomas) ? v.idiomas.slice(0, 4).filter(i => typeof i === 'string' && RE_IDIOMA.test(i)) : []
    };
  }
  return r;
}
function normalizarInstantanea(j) {
  if (!j || typeof j !== 'object' || !Array.isArray(j.agentes)) throw new Error('Formato inesperado');
  const agentes = [], vistos = new Set();
  for (const a of j.agentes.slice(0, 40)) {
    const n = normalizarAgente(a);
    if (n && !vistos.has(n.id)) { vistos.add(n.id); agentes.push(n); }
  }
  let gpu = null;
  if (j.gpu && typeof j.gpu === 'object') {
    const u = Number(j.gpu.usada_mib), tot = Number(j.gpu.total_mib), p = Number(j.gpu.uso_pct);
    if (Number.isFinite(u) && Number.isFinite(tot) && tot > 0) gpu = { usada: clamp(u, 0, tot), total: tot, pct: Number.isFinite(p) ? clamp(p, 0, 100) : 0 };
  }
  const eventos = [];
  if (Array.isArray(j.eventos)) {
    for (const e of j.eventos.slice(-MAX_EVENTOS)) {
      if (!e || typeof e !== 'object') continue;
      const texto = textoSeguro(e.texto, 80);
      if (!texto) continue;
      const tRaw = textoSeguro(e.t, 40), agente = textoSeguro(e.agente, 64);
      eventos.push({ t: parsearFecha(e.t), agente, texto, nivel: NIVELES.indexOf(e.nivel) >= 0 ? e.nivel : 'info', clave: tRaw + '|' + agente + '|' + texto });
    }
  }
  return { hora: parsearFecha(j.hora), gpu, agentes, eventos };
}

/* ----------------------- Aplicar una instantánea ----------------------- */
const DUENO = { pintura: 'comfyui', claude: 'claude', bots: 'bots', puerta: 'vigilante', cerebro: 'modelo', captacion: 'rutina', mando: 'openclaw' };
let primeraInstantanea = true;
let ultimaInstantanea = null;
let clavesEventos = new Set();
let reloj0 = 0;   // segundos del bucle (para marcas de tiempo internas)

function prioridadPuesto(c) { return (DUENO[estacionEfectiva(c.a)] === c.tipo ? 0 : 100) + c.orden; }
function asignarPuestos(teletransporte) {
  const lista = [];
  for (const c of personajes.values()) if (!c.retirar && !c.fijo) { c._pri = prioridadPuesto(c); lista.push(c); }
  lista.sort((p, q) => p._pri - q._pri);
  const ocupado = new Set();
  const pendientes = [];
  // 1ª pasada: quien ya tiene un puesto válido en su estación (un punto o, si la sala se llenó,
  // cualquier casilla libre de ella), lo conserva (evita "sillas musicales").
  for (const c of lista) {
    const est = estacionEfectiva(c.a), r = ESTACIONES[est].r;
    const k = c.casilla ? c.casilla[0] + ',' + c.casilla[1] : '';
    const valido = c.estAsignada === est && c.casilla && esTransitable(c.casilla[0], c.casilla[1]) &&
      c.casilla[0] >= r[0] && c.casilla[0] <= r[2] && c.casilla[1] >= r[1] && c.casilla[1] <= r[3];
    if (valido && !ocupado.has(k)) { ocupado.add(k); continue; }
    pendientes.push(c);
  }
  // 2ª pasada: el resto recibe el primer punto libre (o una casilla libre de la sala).
  for (const c of pendientes) {
    const est = estacionEfectiva(c.a), e = ESTACIONES[est];
    let elegido = null;
    for (const p of e.puntos) if (!ocupado.has(p[0] + ',' + p[1])) { elegido = p; break; }
    if (!elegido) {
      for (let y = e.r[1]; y <= e.r[3] && !elegido; y++) for (let x = e.r[0]; x <= e.r[2]; x++) {
        if (esTransitable(x, y) && !ocupado.has(x + ',' + y)) { elegido = [x, y]; break; }
      }
    }
    if (!elegido) elegido = e.puntos[0];
    ocupado.add(elegido[0] + ',' + elegido[1]);
    c.estAsignada = est;
    if (teletransporte || c.colocarDirecto) colocarEn(c, elegido[0], elegido[1]);
    else irA(c, elegido[0], elegido[1]);
    c.colocarDirecto = false;
  }
}

function actualizarEscena(inst) {
  for (const k in escena.trabajandoEn) delete escena.trabajandoEn[k];
  escena.gpuPct = inst.gpu ? inst.gpu.pct : 0;
  escena.gpuFraccion = inst.gpu ? inst.gpu.usada / inst.gpu.total : 0;
  escena.gatewayOn = false; escena.gatewayError = false; escena.cargando = false; escena.modelosVivos = 0;
  escena.comfy = 'apagado'; escena.comfyProg = null; escena.bots = 'apagado'; escena.claude = 'apagado'; escena.trading = 'apagado';
  for (const a of inst.agentes) {
    const vivo = a.presente && a.estado !== 'apagado';
    if (a.tipo === 'gateway') { escena.gatewayOn = escena.gatewayOn || vivo; escena.gatewayError = escena.gatewayError || a.estado === 'error'; }
    if (!vivo) continue;
    if (a.estado === 'cargando') escena.cargando = true;
    if (a.tipo === 'modelo') escena.modelosVivos++;
    if (a.tipo === 'comfyui') { escena.comfy = a.estado; escena.comfyProg = a.progreso; }
    if (a.tipo === 'bots') escena.bots = a.estado;
    if (a.tipo === 'claude') escena.claude = a.estado;
    if (a.id === 'bot-trading') escena.trading = a.estado;
    if (a.estado === 'trabajando') escena.trabajandoEn[a.estacion] = true;
  }
}

function aplicar(inst) {
  const t = reloj0;
  ultimaInstantanea = inst;
  const ids = new Set();
  inst.agentes.forEach((a, i) => {
    ids.add(a.id);
    let c = personajes.get(a.id);
    const nuevo = !c;
    if (nuevo) {
      c = new Personaje(a, i, ENTRADA[0] + 0.5, ENTRADA[1] + 0.5);
      personajes.set(a.id, c);
      c.tActividad = t;
      // Los que ya estaban al abrir (o llegan apagados) aparecen en su sitio; los nuevos entran por la puerta.
      c.colocarDirecto = primeraInstantanea || fueraDeServicio(a);
      if (c.colocarDirecto) c.alfa = fueraDeServicio(a) ? 0.42 : 1;
    } else {
      if (c.a.actividad !== a.actividad) c.tActividad = t;
      if (c.estado !== a.estado && a.estado === 'trabajando' && !fueraDeServicio(a)) rafaga(c.px, c.py - c.altura * 0.6, COLORES_RAFAGA, 14);
    }
    c.orden = i; c.a = a; c.estado = a.estado;
    if (c.tipo !== a.tipo) { c.tipo = a.tipo; c.P = paletaPara(a.id, a.tipo); c.Pgris = paletaGris(c.P); }
    c.altura = ALTURAS[a.tipo] || 22;
    c.desvanecido = fueraDeServicio(a);
    if (c.retirar) { c.retirar = false; c.casilla = null; }
    // El gateway es "el edificio": siempre en su rack, aunque antes fuera otro tipo o se hubiera ido.
    c.fijo = a.tipo === 'gateway';
    if (c.fijo) { c.x = PUESTO_GATEWAY[0]; c.y = PUESTO_GATEWAY[1] - 5 / TILE; c.ruta = []; c.casilla = null; }
  });
  for (const c of personajes.values()) {
    if (!ids.has(c.id) && !c.retirar) { c.retirar = true; c.casilla = null; c.fijo = false; irA(c, ENTRADA[0], ENTRADA[1]); }
  }
  asignarPuestos(false);
  actualizarEscena(inst);
  actualizarImagenComfy(inst);

  // Eventos nuevos: celebración o alarma sobre el personaje.
  const nuevas = new Set();
  let pops = 0;
  const sube = movimientoReducido ? 0 : 1;
  for (const e of inst.eventos) {
    nuevas.add(e.clave);
    if (primeraInstantanea || clavesEventos.has(e.clave) || pops >= 6 || document.hidden) continue;
    const c = personajes.get(e.agente);
    if (!c || c.retirar) continue;
    const x = c.px, y = c.py - c.altura - 6;
    if (e.nivel === 'ok') { emitir(x, y, 0, -14 * sube, 1.7, '#5ee08a', PT_CHECK, 1); rafaga(x, y, ['#5ee08a', '#ffffff'], 6); pops++; }
    else if (e.nivel === 'error') { emitir(x, y, 0, -12 * sube, 1.9, '#ff5d6c', PT_CRUZ, 1); rafaga(x, y, ['#ff5d6c', '#ffb0b8'], 6); pops++; }
    else if (e.nivel === 'aviso') { rafaga(x, y, ['#ffd84d'], 5); pops++; }
  }
  const eventosNuevos = primeraInstantanea ? new Set() : new Set([...nuevas].filter(k => !clavesEventos.has(k)));
  clavesEventos = nuevas;
  primeraInstantanea = false;
  refrescarUI(inst, eventosNuevos);
}

/* ------------------------------ Interfaz ------------------------------- */
const $ = id => document.getElementById(id);
const dom = {
  reloj: $('hud-reloj'), gpuRelleno: $('gpu-relleno'), gpuTexto: $('gpu-texto'),
  activos: $('cont-activos'), trabajando: $('cont-trabajando'),
  conexion: $('conexion'), conexionTexto: $('conexion-texto'), insignia: $('insignia-demo'),
  listaAgentes: $('lista-agentes'), listaEventos: $('lista-eventos'),
  detalle: $('detalle'), detNombre: $('det-nombre'), detColor: $('det-color'), detEstado: $('det-estado'),
  detDesde: $('det-desde'), detActividad: $('det-actividad'), detProgreso: $('det-progreso'),
  detProgresoRelleno: $('det-progreso-relleno'), detLista: $('det-lista'), detCerrar: $('det-cerrar'),
  detImagen: $('det-imagen'), detLienzo: $('det-lienzo'), detImagenPie: $('det-imagen-pie'),
  btnPanel: $('btn-panel'), lateral: $('lateral')
};
const estrecho = window.matchMedia('(max-width: 1100px)');

function setConexion(modo) {
  const antes = datos.modo;
  datos.modo = modo;
  dom.conexion.dataset.modo = modo;
  const texto =
    modo === 'vivo' ? 'En vivo' :
    modo === 'sinconexion' ? 'Sin conexión · reintentando' :
    modo === 'demo' ? 'MODO DEMO' : 'Conectando…';
  if (dom.conexionTexto.textContent !== texto) dom.conexionTexto.textContent = texto;
  dom.insignia.hidden = modo !== 'demo';
  const demo = modo === 'demo';
  if (document.body.classList.contains('modo-demo') !== demo) {
    document.body.classList.toggle('modo-demo', demo);
    redimensionar();   // la franja DEMO ocupa sitio encima del mapa
  }
  if (antes !== modo) { for (const c of personajes.values()) c.burbuja = null; }
}

const unDecimal = n => n.toFixed(1).replace('.', ',');   // 7,6 (coma decimal)
function refrescarHUD(inst) {
  if (inst.gpu) {
    const f = inst.gpu.usada / inst.gpu.total;
    dom.gpuRelleno.style.width = (f * 100).toFixed(1) + '%';
    dom.gpuRelleno.style.backgroundColor = f < 0.6 ? '#5ee08a' : f < 0.85 ? '#ffd84d' : '#ff5d6c';
    dom.gpuTexto.textContent = unDecimal(inst.gpu.usada / 1024) + ' / ' + unDecimal(inst.gpu.total / 1024) + ' GB · ' + Math.round(inst.gpu.pct) + ' %';
  } else {
    dom.gpuRelleno.style.width = '0%';
    dom.gpuTexto.textContent = 'sin datos';
  }
  let activos = 0, ocupados = 0;
  for (const a of inst.agentes) {
    if (a.presente && a.estado !== 'apagado') activos++;
    if (a.presente && (a.estado === 'trabajando' || a.estado === 'pensando' || a.estado === 'cargando')) ocupados++;
  }
  dom.activos.textContent = String(activos);
  dom.trabajando.textContent = String(ocupados);
  // Resumen para lectores de pantalla (el mapa es un canvas).
  const resumen = 'Mapa del cuartel: ' + inst.agentes.length + ' agentes, ' + activos + ' activos, ' + ocupados + ' ocupados';
  if (lienzo.getAttribute('aria-label') !== resumen) lienzo.setAttribute('aria-label', resumen);
}

// Plantilla: una fila por agente (se reutilizan los nodos).
// Cada fila es un botón: se llega con Tab y se activa con Intro/Espacio.
const filasPlantilla = new Map();
const plantillaVacia = document.createElement('li');
plantillaVacia.className = 'vacio';
plantillaVacia.textContent = 'Ningún agente a la vista';
function renderPlantilla(inst) {
  const vivos = new Set();
  if (inst.agentes.length && plantillaVacia.parentNode) plantillaVacia.remove();
  inst.agentes.forEach((a, i) => {
    vivos.add(a.id);
    let f = filasPlantilla.get(a.id);
    if (!f) {
      const li = document.createElement('li');
      const btn = document.createElement('button'); btn.type = 'button'; btn.className = 'fila-agente';
      const tecla = document.createElement('span'); tecla.className = 'tecla'; tecla.setAttribute('aria-hidden', 'true');
      const muestra = document.createElement('span'); muestra.className = 'muestra'; muestra.setAttribute('aria-hidden', 'true');
      const nombre = document.createElement('span'); nombre.className = 'nombre';
      const estado = document.createElement('span'); estado.className = 'estado';
      btn.append(tecla, muestra, nombre, estado);
      li.appendChild(btn);
      const id = a.id;
      btn.addEventListener('click', () => { if (ui.seleccion === id) cerrarDetalle(); else seleccionar(id); });
      f = { li, btn, tecla, muestra, nombre, estado };
      filasPlantilla.set(a.id, f);
    }
    const c = personajes.get(a.id);
    const tecla = i < 9 ? String(i + 1) : '';
    if (f.tecla.textContent !== tecla) f.tecla.textContent = tecla;
    f.muestra.style.backgroundColor = c ? c.P.cuerpo : '#888';
    if (f.nombre.textContent !== a.nombre) f.nombre.textContent = a.nombre;
    const titulo = a.actividad ? a.nombre + ' — ' + a.actividad : a.nombre;
    if (f.btn.title !== titulo) f.btn.title = titulo;
    const est = NOMBRE_ESTADO[a.estado] || a.estado;
    if (f.estado.textContent !== est) f.estado.textContent = est;
    f.estado.dataset.estado = a.estado;
    f.li.dataset.presente = String(a.presente && a.estado !== 'apagado');
    f.btn.setAttribute('aria-pressed', String(ui.seleccion === a.id));
    if (dom.listaAgentes.children[i] !== f.li) dom.listaAgentes.insertBefore(f.li, dom.listaAgentes.children[i] || null);
  });
  for (const [id, f] of filasPlantilla) if (!vivos.has(id)) { f.li.remove(); filasPlantilla.delete(id); }
  const vacio = (datos.algunaVezOk || datos.demo) ? 'Ningún agente a la vista' : 'Sin datos: esperando al servidor';
  if (plantillaVacia.textContent !== vacio) plantillaVacia.textContent = vacio;
  if (!inst.agentes.length && !plantillaVacia.parentNode) dom.listaAgentes.appendChild(plantillaVacia);
}

let firmaEventos = '';
function renderEventos(inst, nuevos) {
  const ult = inst.eventos.length ? inst.eventos[inst.eventos.length - 1].clave : '';
  const firma = inst.eventos.length + '#' + ult;
  if (firma === firmaEventos) return;
  firmaEventos = firma;
  const frag = document.createDocumentFragment();
  if (!inst.eventos.length) {
    const li = document.createElement('li'); li.className = 'vacio'; li.textContent = 'Sin eventos todavía';
    frag.appendChild(li);
  }
  for (let i = inst.eventos.length - 1; i >= 0; i--) {
    const e = inst.eventos[i];
    const li = document.createElement('li');
    if (nuevos.has(e.clave)) li.className = 'nuevo';
    const punto = document.createElement('span'); punto.className = 'punto'; punto.dataset.nivel = e.nivel;
    const hora = document.createElement('span'); hora.className = 'hora'; hora.textContent = e.t ? horaCorta(e.t).slice(0, 5) : '--:--';
    const texto = document.createElement('span'); texto.className = 'texto';
    const c = personajes.get(e.agente);
    // "Asistente: Asistente terminó" no: si el texto ya nombra al agente, no se repite.
    if (c && e.texto.toLocaleLowerCase('es').indexOf(c.a.nombre.toLocaleLowerCase('es')) < 0) {
      const quien = document.createElement('span'); quien.className = 'quien'; quien.textContent = c.a.nombre + ': '; texto.appendChild(quien);
    }
    texto.appendChild(document.createTextNode(e.texto));
    li.append(punto, hora, texto);
    frag.appendChild(li);
  }
  dom.listaEventos.replaceChildren(frag);
}

function actualizarDetalle() {
  if (!ui.seleccion) return;
  const c = personajes.get(ui.seleccion);
  if (!c || c.retirar) { cerrarDetalle(); return; }
  const a = c.a;
  dom.detNombre.textContent = a.nombre;
  dom.detColor.style.backgroundColor = c.P.cuerpo;
  dom.detEstado.textContent = (NOMBRE_ESTADO[a.estado] || a.estado) + (a.presente ? '' : ' · ausente');
  dom.detEstado.dataset.estado = a.estado;
  dom.detDesde.textContent = a.desde ? 'desde ' + horaCorta(a.desde).slice(0, 5) + ' (' + haceCuanto(a.desde, new Date()) + ')' : '';
  dom.detActividad.textContent = a.actividad || '—';
  if (a.progreso != null) { dom.detProgreso.hidden = false; dom.detProgresoRelleno.style.width = (a.progreso * 100).toFixed(0) + '%'; }
  else dom.detProgreso.hidden = true;
  const filas = [['Tipo', DESCRIPCION_ID[a.id] || NOMBRE_TIPO[a.tipo] || a.tipo], ['Sala', ESTACIONES[estacionEfectiva(a)].nombre]]
    .concat(filasExtra(a));
  const repetidas = new Set(filas.map(f => f[0].toLocaleLowerCase('es')).concat(CLAVES_YA_MOSTRADAS));
  for (const f of a.detalles) if (!repetidas.has(f[0].toLocaleLowerCase('es'))) filas.push(f);
  pintarImagenDetalle(false);
  const firma = JSON.stringify(filas);
  if (dom.detLista.dataset.firma !== firma) {
    dom.detLista.dataset.firma = firma;
    const frag = document.createDocumentFragment();
    for (const [k, v] of filas) {
      const dt = document.createElement('dt'); dt.textContent = k;
      const dd = document.createElement('dd'); dd.textContent = v === '' ? '—' : v;
      frag.append(dt, dd);
    }
    dom.detLista.replaceChildren(frag);
  }
}

// Filas de los campos opcionales: qué pinta ComfyUI y para quién, y el vídeo/imagen de la fábrica.
const CLAVES_YA_MOSTRADAS = ['en cola', 'pedido por', 'última imagen', 'vídeo', 'marca', 'escenas', 'idiomas', 'fase', 'aspecto'];
function filasExtra(a) {
  const f = [];
  if (a.prompt) f.push([a.tipo === 'comfyui' ? 'Pintando' : 'Prompt', a.prompt]);
  if (a.pedidoPor) f.push(['Pedido por', a.pedidoPor]);
  if (a.enCola != null) f.push(['En cola', String(a.enCola)]);
  if (a.ultimaImagen) {
    const u = a.ultimaImagen;
    f.push(['Última imagen', (u.hora ? horaCorta(u.hora) : '—') + (u.pedidoPor ? ' · ' + u.pedidoPor : '')]);
  }
  const v = a.video;
  if (v) {
    if (v.tipo === 'video') { if (v.titulo) f.push(['Vídeo', v.titulo]); }
    else if (v.prompt) f.push(['Imagen', v.prompt]);
    if (v.marca) f.push(['Marca', v.marca]);
    if (v.escenas != null) f.push(['Escenas', String(v.escenas)]);
    if (v.idiomas.length) f.push(['Idiomas', v.idiomas.join(', ')]);
    if (v.aspecto) f.push(['Aspecto', v.aspecto]);
    if (v.faseTexto) f.push(['Fase', v.faseTexto]);
  }
  return f;
}

// Ficha de ComfyUI: la última imagen terminada, en grande (canvas con suavizado).
function pintarImagenDetalle(forzar) {
  const cont = dom.detImagen, cv = dom.detLienzo;
  if (!cont || !cv) return;
  const c = ui.seleccion ? personajes.get(ui.seleccion) : null;
  if (!c || c.tipo !== 'comfyui' || datos.demo) { if (!cont.hidden) cont.hidden = true; return; }
  cont.hidden = false;
  const im = imagenComfy.img;
  if (!im) {
    cv.hidden = true; cv.dataset.firma = '';
    const t = 'Todavía no hay ninguna imagen terminada';
    if (dom.detImagenPie.textContent !== t) dom.detImagenPie.textContent = t;
    return;
  }
  const pie = 'Última imagen · ' + (imagenComfy.hora ? horaCorta(imagenComfy.hora) : '—') +
    (imagenComfy.pedidoPor ? ' · ' + imagenComfy.pedidoPor : '');
  if (dom.detImagenPie.textContent !== pie) dom.detImagenPie.textContent = pie;
  const firma = imagenComfy.idCargada + '|' + vista.dpr;
  if (!forzar && cv.dataset.firma === firma && !cv.hidden) return;
  const iw = im.naturalWidth || im.width, ih = im.naturalHeight || im.height;
  if (!(iw > 0 && ih > 0)) return;
  const anchoCss = Math.max(120, Math.min(300, (cont.clientWidth || 290))), altoMax = 380;
  const k = Math.min(anchoCss / iw, altoMax / ih);
  const wCss = Math.max(1, Math.round(iw * k)), hCss = Math.max(1, Math.round(ih * k));
  cv.width = Math.round(wCss * vista.dpr); cv.height = Math.round(hCss * vista.dpr);
  cv.style.width = wCss + 'px'; cv.style.height = hCss + 'px';
  const g = cv.getContext('2d');
  g.imageSmoothingEnabled = true;
  g.imageSmoothingQuality = 'high';
  g.drawImage(im, 0, 0, cv.width, cv.height);
  cv.hidden = false;
  cv.dataset.firma = firma;
}

function seleccionar(id) {
  const c = personajes.get(id);
  if (!c) return;
  ui.seleccion = id;
  dom.detalle.hidden = false;
  dom.detLista.dataset.firma = '';
  actualizarDetalle();
  if (c.andando === false) rafaga(c.px, c.py - c.altura - 2, ['#3fd6c6', '#ffffff'], 6);
  if (estrecho.matches) abrirPanel(true);
  if (ultimaInstantanea) renderPlantilla(ultimaInstantanea);
  dom.lateral.scrollTop = 0;   // la ficha es lo primero del panel
}
function cerrarDetalle() {
  const previo = ui.seleccion;
  const focoDentro = dom.detalle.contains(document.activeElement);
  ui.seleccion = null;
  dom.detalle.hidden = true;
  if (ultimaInstantanea) renderPlantilla(ultimaInstantanea);
  // Si el foco estaba en la ficha (p. ej. en ×), vuelve a la fila del agente para no perderlo.
  if (focoDentro) { const f = filasPlantilla.get(previo); if (f) f.btn.focus(); }
}
function abrirPanel(abrir) {
  document.body.classList.toggle('panel-abierto', abrir);
  dom.btnPanel.setAttribute('aria-expanded', String(abrir));
}

function refrescarUI(inst, nuevos) {
  refrescarHUD(inst);
  renderPlantilla(inst);
  renderEventos(inst, nuevos);
  actualizarDetalle();
}

/* ------------------------------- Entrada ------------------------------- */
function posicionPuntero(ev) {
  const r = lienzo.getBoundingClientRect();
  return [(ev.clientX - r.left) * vista.dpr, (ev.clientY - r.top) * vista.dpr];
}
lienzo.addEventListener('pointermove', ev => {
  const [mx, my] = posicionPuntero(ev);
  const c = personajeEn(mx, my);
  ui.hover = c ? c.id : null;
  ui.caballete = !c && imagenLista() && enCaballete(mx, my);
  lienzo.style.cursor = (c || ui.caballete) ? 'pointer' : 'default';
});
lienzo.addEventListener('pointerleave', () => { ui.hover = null; ui.caballete = false; lienzo.style.cursor = 'default'; });
lienzo.addEventListener('click', ev => {
  const [mx, my] = posicionPuntero(ev);
  const c = personajeEn(mx, my);
  if (c) seleccionar(c.id);
  else if (imagenLista() && enCaballete(mx, my) && personajes.has('comfyui')) seleccionar('comfyui');   // el caballete abre la ficha de ComfyUI
  else if (ui.seleccion) cerrarDetalle();
});
dom.detCerrar.addEventListener('click', cerrarDetalle);
dom.btnPanel.addEventListener('click', () => abrirPanel(!document.body.classList.contains('panel-abierto')));
window.addEventListener('keydown', ev => {
  if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
  const tag = ev.target && ev.target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
  if (ev.key === 'Escape') {
    if (ui.seleccion) cerrarDetalle();
    else if (document.body.classList.contains('panel-abierto')) abrirPanel(false);
    return;
  }
  if (ev.key >= '1' && ev.key <= '9') {
    const inst = ultimaInstantanea;
    const i = ev.key.charCodeAt(0) - 49;
    if (inst && inst.agentes[i]) seleccionar(inst.agentes[i].id);
    return;
  }
  if ((ev.key === 'd' || ev.key === 'D') && !ev.repeat) alternarDemo();   // mantenerla pulsada no alterna sin parar
});

/* ------------------------- Simulador (modo DEMO) ----------------------- */
// Genera instantáneas con el mismo formato, nombres y textos que /api/estado (colector.py),
// para que la demo se parezca a lo que se verá en vivo.
function crearSimulador() {
  const r = Math.random;
  const entre = (a, b) => a + ((r() * (b - a + 1)) | 0);
  const ahora = () => isoLocal(new Date());
  const horaHM = () => horaCorta(new Date()).slice(0, 5);
  const duracion = s => s < 60 ? s + ' s' : Math.floor(s / 60) + ' min';
  const ag = {}, orden = [], eventos = [];
  function def(id, nombre, tipo, estacion, extra) {
    ag[id] = Object.assign({ id, nombre, tipo, presente: true, estado: 'esperando', actividad: '', estacion, progreso: null, desde: ahora(), detalles: {} }, extra || {});
    orden.push(id);
  }
  function poner(id, cambios) {
    const a = ag[id];
    if ((cambios.estado && cambios.estado !== a.estado) || (cambios.estacion && cambios.estacion !== a.estacion)) a.desde = ahora();
    if (cambios.estado && !('video' in cambios)) delete a.video;
    Object.assign(a, cambios);
  }
  function ev(agente, texto, nivel) {
    eventos.push({ t: ahora(), agente, texto, nivel: nivel || 'info' });
    if (eventos.length > MAX_EVENTOS) eventos.shift();
  }

  // Mismo orden, nombres y textos que el colector real.
  def('openclaw-asistente', 'Asistente', 'openclaw', 'descanso', { estado: 'dormido', actividad: 'Durmiendo · último encargo 12:40', detalles: { 'último resultado': 'ok 12:40' } });
  def('openclaw-autonomo', 'Autónomo', 'openclaw', 'descanso', { estado: 'dormido', actividad: 'Durmiendo', detalles: {} });
  def('openclaw-gateway', 'Gateway', 'gateway', 'mando', { actividad: 'Listo, esperando encargos', detalles: { puerto: 18789, PID: 11840, 'versión': '2026.9.6', 'en marcha': '3 h 12 min', 'chat web': 'abierto' } });
  def('modelo-openclaw', 'Modelo de OpenClaw', 'modelo', 'cerebro', { presente: false, estado: 'apagado', actividad: 'Apagado · se enciende a demanda', detalles: { puerto: 8084, alias: 'qwen3.5-9b', 'carga típica': '39 s' } });
  def('vigilante', 'Vigilante', 'vigilante', 'puerta', { actividad: 'Vigilando', detalles: { PID: 5528, estado: 'esperando' } });
  def('panel', 'Panel de revisión', 'panel', 'puerta', { actividad: 'Abierto en 127.0.0.1:8195', detalles: { puerto: 8195, PID: 6120 } });
  def('comfyui', 'ComfyUI', 'comfyui', 'pintura', { actividad: 'Esperando encargos', detalles: { puerto: 8188, PID: 4410, 'en cola': 0 } });
  def('rutina-pr3cise', 'Rutina Pr3cise', 'rutina', 'descanso', { presente: false, estado: 'dormido', actividad: 'Durmiendo · próxima 19:00', detalles: { 'próxima': 'hoy 19:00', 'última': '14:30 · ok' } });
  def('llm-8082', 'Modelo Pr3cise (8082)', 'modelo', 'cerebro', { presente: false, estado: 'apagado', actividad: 'Apagado', detalles: { puerto: 8082, 'usado por': 'rutina de Pr3cise' } });
  def('llm-8080', 'IA local (8080)', 'modelo', 'cerebro', { actividad: 'Listo, esperando peticiones', detalles: { puerto: 8080, PID: 9120, 'usado por': 'bots de chat' } });
  def('bots-chat', 'Bots de chat', 'bots', 'bots', { actividad: 'Atendiendo el chat de bots', detalles: { PID: 7712, modelo: 'IA local 8080' } });
  def('claude', 'Claude', 'claude', 'claude', { estado: 'trabajando', actividad: 'Trabajando en 1 de 2 sesiones', detalles: { sesiones: 2, trabajando: 1, app: 'abierta' } });
  def('journi-imagenes', 'Journi · imágenes', 'otro', 'descanso', { actividad: 'Esperando: repasa el guide cada 30 min', detalles: { PID: 13620, 'qué hace': 'ilustra el guide de Journi y lo sube' } });
  def('bot-trading', 'Bot de trading', 'otro', 'trading', { actividad: 'Vigilando 5.732 fuentes · 13.909 noticias/h', detalles: { web: '127.0.0.1:8765', PID: 4136, 'IA local': 'compartida (8080)', 'en cola de la IA': 0 } });
  ev('openclaw-gateway', 'Gateway de OpenClaw listo', 'ok');
  ev('vigilante', 'Vigilante en marcha', 'info');

  const HERRAMIENTAS = [
    { h: 'exec', s: 'crear_video', est: 'video', dur: [4, 8] },
    { h: 'exec', s: 'generar_imagen', est: 'video', dur: [3, 6] },
    { h: 'exec', s: 'captacion', est: 'captacion', dur: [3, 7] },
    { h: 'exec', s: 'leer_web', est: 'web', dur: [2, 5] },
    { h: 'exec', s: 'estado', est: 'mando', dur: [1, 3] },
    { h: 'web_fetch', s: '', est: 'web', dur: [2, 4] },
    { h: 'read', s: '', est: 'taller', dur: [1, 3] },
    { h: 'write', s: '', est: 'taller', dur: [1, 3] },
    { h: 'edit', s: '', est: 'taller', dur: [1, 2] },
    { h: 'ls', s: '', est: 'taller', dur: [1, 2] }
  ];
  const TEXTO_HERR = { read: 'Leyendo un archivo', write: 'Escribiendo un archivo', edit: 'Editando un archivo', ls: 'Mirando una carpeta', web_fetch: 'Leyendo una web' };
  const ACCIONES = { crear_video: ['montar', 'renderizar'], captacion: ['buscar', 'resumir'], generar_imagen: [''], leer_web: [''], estado: [''] };
  const oc = {
    'openclaw-asistente': { nombre: 'Asistente', fase: 'dormido', t: 2, pasos: 0, herr: null, siesta: [10, 24], llamadas: 0, inicio: 0 },
    'openclaw-autonomo':  { nombre: 'Autónomo', fase: 'dormido', t: 6, pasos: 0, herr: null, siesta: [5, 14], llamadas: 0, inicio: 0 }
  };
  const modelo = { listo: false, cargando: false, carga: 0, ocioso: 0, tokens: 0, t0: 0 };
  const rutina = { activa: false, t: 9, etapa: 0, sub: 0, dur: 4 };
  const ETAPAS = ['arrancar la IA', 'revisar la bandeja', 'eventos', 'envío', 'triaje de respuestas', 'resumen', 'parar la IA', 'registro'];
  const comfy = { cola: 0, t: 5, trabajo: 0 };
  const bots = { t: 4, ocupado: 0, tokens: 0 };
  let claudeT = 10, tick = 0, tareaVig = 40;

  function detallesRun(id) {
    const s = oc[id], d = ag[id].detalles;
    d['en marcha'] = duracion(Math.round((tick - s.inicio) * 1.5));
    d['llamadas al modelo'] = s.llamadas;
  }
  function pensar(id) {
    const s = oc[id];
    s.fase = 'pensando'; s.t = entre(2, 4); s.llamadas++;
    delete ag[id].detalles['PID herramienta'];
    poner(id, { estado: 'pensando', estacion: 'mando', actividad: 'Pensando…', progreso: null });
  }
  function usarHerramienta(id, h) {
    const s = oc[id];
    s.fase = 'herramienta'; s.herr = h; s.t = entre(h.dur[0], h.dur[1]);
    let texto, video = null;
    if (h.h === 'exec') {
      const acc = ACCIONES[h.s][entre(0, ACCIONES[h.s].length - 1)];
      texto = 'Ejecutando ' + h.s + '.py' + (acc ? ' · ' + acc : '');
      if (h.s === 'crear_video') {   // como el colector: título y fase del job de vídeo
        const n = entre(1, 5);
        video = { tipo: 'video', titulo: 'Demo: 3 errores al presupuestar', marca: 'pr3cise', escenas: 6, idiomas: ['es', 'en'], fase: 'imagenes', fase_texto: 'imágenes ' + n + '/6', hechas: n, total: 6 };
        texto = 'Creando vídeo «Demo: 3 errores al presupuestar» · imágenes ' + n + '/6';
      }
      ag[id].detalles['PID herramienta'] = entre(12000, 30000);
      ev(id, s.nombre + ' ejecuta ' + h.s + '.py', 'info');
    } else texto = TEXTO_HERR[h.h];
    ag[id].detalles['última herramienta'] = h.h;
    poner(id, { estado: 'trabajando', estacion: h.est, actividad: texto, progreso: null, video });
    if (h.s === 'generar_imagen') comfy.cola++;
  }
  function herramienta(id) {
    const h = HERRAMIENTAS[entre(0, HERRAMIENTAS.length - 1)];
    // El Asistente pide permiso antes de ejecutar comandos (a veces).
    if (id === 'openclaw-asistente' && h.h === 'exec' && r() < 0.35) {
      const s = oc[id];
      s.fase = 'permiso'; s.herr = h; s.t = entre(3, 6);
      poner(id, { estado: 'esperando', estacion: 'mando', actividad: 'Esperando tu permiso para ejecutar', progreso: null });
      ev(id, s.nombre + ' espera tu permiso para ejecutar un comando', 'aviso');
      return;
    }
    usarHerramienta(id, h);
  }
  function arrancarModelo() {
    if (modelo.cargando || modelo.listo) return;
    modelo.cargando = true; modelo.carga = 0; modelo.t0 = tick;
    poner('modelo-openclaw', { presente: true, estado: 'cargando', actividad: 'Cargando el modelo en la GPU…', progreso: 0 });
    ag['modelo-openclaw'].detalles.PID = entre(20000, 40000);
    ev('modelo-openclaw', 'Arrancando el modelo de OpenClaw', 'info');
  }
  function terminar(id, conError) {
    const s = oc[id], d = ag[id].detalles;
    s.fase = conError ? 'error' : 'dormido'; s.t = conError ? entre(5, 8) : entre(s.siesta[0], s.siesta[1]);
    for (const k of ['en marcha', 'llamadas al modelo', 'encargo', 'PID herramienta', 'última herramienta']) delete d[k];
    d['último resultado'] = (conError ? 'error ' : 'ok ') + horaHM();
    if (conError) {
      poner(id, { estado: 'error', estacion: 'descanso', actividad: 'El último encargo falló', progreso: null });
      ev(id, s.nombre + ' terminó con error', 'error');
    } else {
      poner(id, { estado: 'dormido', estacion: 'descanso', actividad: 'Durmiendo · último encargo ' + horaHM(), progreso: null });
      ev(id, s.nombre + ' terminó el encargo', 'ok');
    }
  }
  function tickOpenclaw(id) {
    const s = oc[id];
    if (s.fase !== 'dormido' && s.fase !== 'error') detallesRun(id);
    if (s.fase === 'esperaModelo') {
      poner(id, { progreso: modelo.cargando ? modelo.carga : null });
      if (modelo.listo) pensar(id);
      return;
    }
    if (--s.t > 0) return;
    switch (s.fase) {
      case 'error':
        s.fase = 'dormido'; s.t = entre(s.siesta[0], s.siesta[1]);
        poner(id, { estado: 'dormido', actividad: 'Durmiendo · último encargo ' + horaHM() });
        break;
      case 'dormido': {
        s.pasos = entre(2, 5); s.llamadas = 0; s.inicio = tick;
        const origen = id === 'openclaw-autonomo' ? 'vigilante' : (r() < 0.6 ? 'chat web' : 'línea de comandos');
        ag[id].detalles.encargo = origen;
        ev(id, origen === 'chat web' ? s.nombre + ' recibe un mensaje del chat' : s.nombre + ' recibe un encargo', 'info');
        if (id === 'openclaw-autonomo') tareaVig++;
        s.fase = 'preparando'; s.t = 1;
        poner(id, { estado: 'pensando', estacion: 'mando', actividad: 'Preparando el encargo…', progreso: null });
        break;
      }
      case 'preparando':
        if (!modelo.listo) {
          s.fase = 'esperaModelo';
          poner(id, { estado: 'cargando', estacion: 'cerebro', actividad: 'Esperando a que cargue el modelo…', progreso: 0 });
          arrancarModelo();
        } else pensar(id);
        break;
      case 'pensando':
        if (s.pasos-- <= 0) terminar(id, r() < 0.05);
        else herramienta(id);
        break;
      case 'permiso':
        ev(id, s.nombre + ': permiso concedido', 'ok');
        usarHerramienta(id, s.herr);
        break;
      case 'herramienta':
        if (r() < 0.07) ev(id, s.nombre + ': falló la herramienta ' + s.herr.h, 'aviso');
        else if (s.herr.h === 'exec') ev(id, s.nombre + ' acabó con ' + s.herr.s + '.py', 'info');
        pensar(id);
        break;
    }
  }
  function tickModelo() {
    const hayRun = Object.keys(oc).some(k => oc[k].fase !== 'dormido' && oc[k].fase !== 'error');
    if (modelo.cargando) {
      modelo.carga = Math.min(1, modelo.carga + 0.1 + r() * 0.1);
      poner('modelo-openclaw', { progreso: Math.round(modelo.carga * 100) / 100 });
      if (modelo.carga >= 1) {
        modelo.cargando = false; modelo.listo = true; modelo.ocioso = 0;
        poner('modelo-openclaw', { estado: 'esperando', actividad: 'Listo, esperando peticiones', progreso: null });
        ev('modelo-openclaw', 'Modelo de OpenClaw listo en ' + duracion(Math.round((tick - modelo.t0) * 1.5)), 'ok');
      }
      return;
    }
    if (!modelo.listo) return;
    const piensa = Object.keys(oc).some(k => oc[k].fase === 'pensando' || oc[k].fase === 'preparando');
    if (piensa) { modelo.tokens += entre(40, 160); poner('modelo-openclaw', { estado: 'trabajando', actividad: 'Generando texto (' + modelo.tokens + ' tokens)' }); }
    else { modelo.tokens = 0; poner('modelo-openclaw', { estado: 'esperando', actividad: 'Listo, esperando peticiones' }); }
    modelo.ocioso = hayRun ? 0 : modelo.ocioso + 1;
    if (modelo.ocioso > 20) {
      modelo.listo = false;
      delete ag['modelo-openclaw'].detalles.PID;
      poner('modelo-openclaw', { presente: false, estado: 'apagado', actividad: 'Apagado · se enciende a demanda', progreso: null });
      ev('modelo-openclaw', 'Modelo apagado por inactividad', 'info');
    }
  }
  function tickRutina() {
    const d = ag['rutina-pr3cise'].detalles;
    if (!rutina.activa) {
      if (--rutina.t > 0) return;
      rutina.activa = true; rutina.etapa = 0; rutina.sub = 0; rutina.dur = entre(3, 5);
      d.PID = entre(8000, 9000); d.tipo = 'tarde';
      poner('rutina-pr3cise', { presente: true, estado: 'trabajando', estacion: 'captacion', actividad: 'Arrancando la rutina…', progreso: null });
      ev('rutina-pr3cise', 'Rutina de Pr3cise en marcha', 'info');
      return;
    }
    const etapa = ETAPAS[rutina.etapa];
    const llm = ag['llm-8082'];
    if (etapa === 'arrancar la IA' && !llm.presente) poner('llm-8082', { presente: true, estado: 'cargando', actividad: 'Cargando el modelo…' });
    else if (llm.presente && llm.estado === 'cargando') { poner('llm-8082', { estado: 'esperando', actividad: 'Listo, esperando peticiones' }); llm.detalles.PID = entre(30000, 40000); }
    else if (llm.presente && (etapa === 'triaje de respuestas' || etapa === 'envío')) poner('llm-8082', { estado: 'trabajando', actividad: 'Generando texto (' + entre(80, 900) + ' tokens)' });
    else if (llm.presente && etapa === 'parar la IA') { delete llm.detalles.PID; poner('llm-8082', { presente: false, estado: 'apagado', actividad: 'Apagado' }); }
    else if (llm.presente) poner('llm-8082', { estado: 'esperando', actividad: 'Listo, esperando peticiones' });
    rutina.sub++;
    if (rutina.sub >= rutina.dur) {
      rutina.etapa++; rutina.sub = 0; rutina.dur = entre(2, 4);
      if (rutina.etapa >= ETAPAS.length) {
        rutina.activa = false; rutina.t = entre(40, 60);
        delete d.PID; delete d.tipo; d['última'] = horaHM() + ' · ok';
        poner('rutina-pr3cise', { presente: false, estado: 'dormido', estacion: 'descanso', actividad: 'Durmiendo · próxima mañana 14:30', progreso: null });
        if (llm.presente) poner('llm-8082', { presente: false, estado: 'apagado', actividad: 'Apagado' });
        ev('rutina-pr3cise', 'Rutina de Pr3cise terminada: ' + entre(8, 20) + ' leads', 'ok');
        return;
      }
    }
    poner('rutina-pr3cise', { actividad: 'Etapa: ' + ETAPAS[rutina.etapa], progreso: Math.round((rutina.etapa + 0.5) / ETAPAS.length * 100) / 100 });
  }
  // ComfyUI de mentira: imágenes pedidas por Journi (lo único que pinta la demo). Nunca hay imagen real.
  const PROMPTS_DEMO = ['demo: cala de Ibiza al atardecer', 'demo: calle de Dalt Vila con buganvillas', 'demo: faro de Es Vedrà entre la bruma'];
  function tickComfy() {
    const a = ag.comfyui;
    if (comfy.cola === 0 && --comfy.t <= 0) { comfy.cola = entre(1, 3); comfy.t = entre(14, 30); comfy.prompt = PROMPTS_DEMO[entre(0, 2)]; }
    if (comfy.cola > 0) {
      if (a.estado !== 'trabajando') { comfy.trabajo = 0; ev('comfyui', 'ComfyUI empieza una imagen (Journi · imágenes de guías)', 'info'); }
      if (++comfy.trabajo >= entre(4, 7)) {
        comfy.cola--; comfy.trabajo = 0; comfy.prompt = PROMPTS_DEMO[entre(0, 2)];
        ev('comfyui', 'ComfyUI terminó una imagen (Journi · imágenes de guías)', 'ok');
      }
    }
    a.detalles['en cola'] = comfy.cola;
    if (comfy.cola > 0) {
      poner('comfyui', { estado: 'trabajando', actividad: 'Pintando: «' + comfy.prompt + '»' + (comfy.cola > 1 ? ' · ' + comfy.cola + ' en cola' : ''),
        en_cola: comfy.cola, prompt: comfy.prompt, pedido_por: 'Journi · imágenes de guías' });
      poner('journi-imagenes', { estado: 'trabajando', estacion: 'pintura', actividad: 'Ilustrando: «' + comfy.prompt + '»', prompt: comfy.prompt });
    } else {
      poner('comfyui', { estado: 'esperando', actividad: 'Esperando encargos', en_cola: 0, prompt: null, pedido_por: null });
      poner('journi-imagenes', { estado: 'esperando', estacion: 'descanso', actividad: 'Esperando: repasa el guide cada 30 min', prompt: null });
    }
  }
  function tickBots() {
    if (bots.ocupado > 0) {
      bots.tokens += entre(30, 120);
      if (--bots.ocupado === 0) { bots.tokens = 0; poner('bots-chat', { estado: 'esperando', actividad: 'Atendiendo el chat de bots' }); }
    } else if (--bots.t <= 0) {
      bots.t = entre(6, 16); bots.ocupado = entre(2, 4);
      poner('bots-chat', { estado: 'trabajando', actividad: 'Escribiendo con la IA local' });
    }
    poner('llm-8080', bots.ocupado > 0 ? { estado: 'trabajando', actividad: 'Generando texto (' + (bots.tokens || entre(20, 60)) + ' tokens)' }
                                       : { estado: 'esperando', actividad: 'Listo, esperando peticiones' });
  }
  // Bot de trading de mentira: a ratos le llega una ráfaga de noticias y las clasifica con la IA local.
  const trading = { t: 6, cola: 0, hechas: 0 };
  function tickTrading() {
    const d = ag['bot-trading'].detalles;
    if (trading.cola === 0 && --trading.t <= 0) { trading.cola = entre(4, 30); trading.t = entre(12, 30); }
    if (trading.cola > 0) {
      const n = Math.min(trading.cola, entre(1, 3));
      trading.cola -= n; trading.hechas += n;
      poner('bot-trading', { estado: 'trabajando', actividad: 'Clasificando noticias con la IA (8080)' + (trading.cola ? ' · ' + trading.cola + ' en cola' : '') });
    } else poner('bot-trading', { estado: 'esperando', actividad: 'Vigilando 5.732 fuentes · 13.909 noticias/h' });
    d['en cola de la IA'] = trading.cola; d['clasificadas por la IA'] = trading.hechas;
  }
  function tickVigilante() {
    const auto = oc['openclaw-autonomo'].fase;
    const d = ag.vigilante.detalles;
    if (auto !== 'dormido' && auto !== 'error') {
      d.estado = 'trabajando'; d.tarea = 'tarea-' + tareaVig;
      poner('vigilante', { estado: 'trabajando', actividad: 'Vigilando la tarea tarea-' + tareaVig });
    } else if (ag.comfyui.estado === 'trabajando') {
      d.estado = 'comfyui_ocupado'; delete d.tarea;
      poner('vigilante', { estado: 'esperando', actividad: 'ComfyUI está ocupado' });
    } else {
      d.estado = 'esperando'; delete d.tarea;
      poner('vigilante', { estado: 'esperando', actividad: 'Vigilando' });
    }
  }
  function tickClaude() {
    if (--claudeT > 0) return;
    claudeT = entre(8, 20);
    const n = entre(1, 4), k = entre(0, n);
    Object.assign(ag.claude.detalles, { sesiones: n, trabajando: k });
    if (k > 0) poner('claude', { estado: 'trabajando', actividad: n === 1 ? 'Trabajando en una sesión' : 'Trabajando en ' + k + ' de ' + n + ' sesiones' });
    else poner('claude', { estado: 'esperando', actividad: n === 1 ? 'Una sesión abierta, esperando' : n + ' sesiones abiertas, esperando' });
  }
  // GPU de 8 GB como la del PC: el modelo de OpenClaw ocupa casi todo.
  function gpu() {
    const total = 8192;
    let usada = 700, uso = 2;
    const m = ag['modelo-openclaw'];
    if (m.presente) usada += m.estado === 'cargando' ? Math.round(5300 * (m.progreso || 0)) : 5300;
    if (ag['llm-8080'].presente) usada += 900;
    if (ag['llm-8082'].presente) usada += 1600;
    // Con el modelo de OpenClaw cargado, ComfyUI trabaja con poca VRAM (el vigilante reparte la GPU).
    if (ag.comfyui.estado === 'trabajando') { usada += m.presente ? 900 : 2400; uso += 60; }
    for (const id of ['modelo-openclaw', 'llm-8080', 'llm-8082']) if (ag[id].estado === 'trabajando') uso += 22;
    if (m.estado === 'cargando') uso += 15;
    uso = clamp(uso + entre(0, 6), 0, 100);
    return { usada_mib: clamp(usada + entre(-40, 40), 0, total - 60), total_mib: total, uso_pct: uso };
  }
  function paso() {
    tick++;
    for (const id in oc) tickOpenclaw(id);
    tickModelo(); tickRutina(); tickComfy(); tickBots(); tickTrading(); tickVigilante(); tickClaude();
    const activos = Object.keys(oc).filter(k => oc[k].fase !== 'dormido' && oc[k].fase !== 'error').map(k => oc[k].nombre);
    poner('openclaw-gateway', activos.length ? { estado: 'trabajando', actividad: 'Coordinando a ' + activos.join(' y ') }
                                             : { estado: 'esperando', actividad: 'Listo, esperando encargos' });
    return {
      hora: ahora(),
      gpu: gpu(),
      agentes: orden.map(id => Object.assign({}, ag[id], { detalles: Object.assign({}, ag[id].detalles) })),
      eventos: eventos.slice()
    };
  }
  return { paso };
}

/* --------------------------- Sondeo de datos --------------------------- */
// Estrictamente real: si el servidor no contesta se dice («Conectando…», luego «Sin conexión con el
// servidor · reintentando», cada 3 s) y el mapa queda vacío o en gris. La DEMO solo con ?demo=1 o D.
const datos = {
  demo: false, algunaVezOk: false, sim: null,
  temporizador: 0,        // 0 = hay un ciclo en marcha (o ninguno programado)
  generacion: 0,
  modo: 'conectando', ultimoOk: 0
};

async function pedirJSON(url) {
  const ctrl = new AbortController();
  const to = setTimeout(() => ctrl.abort(), TIMEOUT_FETCH);
  try {
    const r = await fetch(url, { cache: 'no-store', signal: ctrl.signal, headers: { 'Accept': 'application/json' } });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const tipo = r.headers.get('content-type') || '';
    if (tipo.indexOf('json') < 0) throw new Error('Respuesta no JSON');
    return await r.json();
  } finally {
    clearTimeout(to);
  }
}

// En vivo cada 1,5 s (5 s con la pestaña oculta: el servidor se apaga solo si nadie pregunta en
// 30 min); sin conexión, cada 3 s.
function programar(ms) {
  clearTimeout(datos.temporizador);
  datos.temporizador = setTimeout(ciclo, ms != null ? ms : esperaSondeo(datos.modo, document.hidden));
}

// Un fallo al pintar una instantánea rara no debe tumbar el sondeo ni confundirse con "sin conexión".
function aplicarSeguro(inst) {
  try { aplicar(inst); }
  catch (e) { console.error('Gráfica de agentes: no se pudo aplicar la instantánea', e); }
}

async function ciclo() {
  datos.temporizador = 0;
  const gen = datos.generacion;
  if (datos.demo) {
    let inst = null;
    try { inst = normalizarInstantanea(datos.sim.paso()); }
    catch (e) { console.error('Simulador:', e); }
    if (inst) aplicarSeguro(inst);
  } else {
    let inst = null, resultado = 'fallo';
    try { inst = normalizarInstantanea(await pedirJSON('/api/estado')); resultado = 'ok'; }
    catch (e) { /* sin conexión (o respuesta rara): se conserva lo último bueno, en gris */ }
    if (gen !== datos.generacion) return;   // mientras tanto se pulsó D
    if (inst) { datos.algunaVezOk = true; datos.ultimoOk = Date.now(); }
    setConexion(decidirModo(false, resultado));
    if (inst) aplicarSeguro(inst);
  }
  if (gen === datos.generacion) programar();
}

// Quita personajes, eventos e imagen: al entrar o salir de la DEMO nunca se mezclan datos reales e inventados.
const INSTANTANEA_VACIA = { hora: null, gpu: null, agentes: [], eventos: [] };
function vaciarEscena() {
  personajes.clear();
  for (let i = 0; i < MAX_PARTICULAS; i++) particulas[i].vivo = false;
  primeraInstantanea = true; ultimaInstantanea = null; clavesEventos = new Set();
  olvidarImagen();
  if (ui.seleccion) cerrarDetalle();
  ui.hover = null; ui.caballete = false;
  refrescarUI(INSTANTANEA_VACIA, new Set());
}
function entrarDemo() {
  datos.demo = true;
  datos.sim = crearSimulador();
  vaciarEscena();
  setConexion(decidirModo(true, null));
}
function salirDemo() {
  datos.demo = false; datos.sim = null; datos.algunaVezOk = false; datos.ultimoOk = 0;
  vaciarEscena();
  setConexion(decidirModo(false, null));   // «Conectando…» hasta que conteste el servidor
}
function alternarDemo() {
  datos.generacion++;
  clearTimeout(datos.temporizador);
  datos.temporizador = 0;
  if (datos.demo) salirDemo(); else entrarDemo();
  ciclo();
}

// Al volver a la pestaña se pide el estado enseguida (si no hay ya una petición en vuelo).
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && datos.temporizador) programar(30);
});

/* ---------------------------- Bucle principal -------------------------- */
let ultimoT = 0, errorBucleAvisado = false;
function bucle(ms) {
  // Se pide el siguiente fotograma primero: un error puntual no congela el juego.
  // (Con la pestaña oculta el navegador no da fotogramas: el render queda en pausa solo.)
  requestAnimationFrame(bucle);
  try {
    const t = ms / 1000;
    const dt = ultimoT ? Math.min(0.05, Math.max(0, t - ultimoT)) : 1 / 60;
    const salto = ultimoT ? t - ultimoT : 0;
    ultimoT = t; reloj0 = t;
    // Si la pestaña estuvo oculta (sin fotogramas), cada uno aparece ya en su destino.
    if (salto > 1) {
      for (const c of personajes.values()) {
        if (c.retirar) c.alfa = 0;
        if (!c.ruta.length) continue;
        const f = c.ruta[c.ruta.length - 1];
        c.x = f[0] + 0.5; c.y = f[1] + 0.5; c.ruta = [];
      }
      for (let i = 0; i < MAX_PARTICULAS; i++) particulas[i].vivo = false;
    }
    for (const c of personajes.values()) actualizarPersonaje(c, dt);
    for (const [id, c] of personajes) if (c.retirar && c.alfa < 0.03) personajes.delete(id);
    actualizarParticulas(dt);
    dibujar(t);
  } catch (e) {
    if (!errorBucleAvisado) { errorBucleAvisado = true; console.error('Gráfica de agentes: error al dibujar', e); }
  }
}

const HORA_FORZADA = (() => { const h = Number(parametros.get('hora')); return parametros.has('hora') && h >= 0 && h < 24 ? h : null; })();
function tictac() {
  const d = new Date();
  dom.reloj.textContent = horaCorta(d);
  if (HORA_FORZADA !== null) d.setHours(Math.floor(HORA_FORZADA), Math.round((HORA_FORZADA % 1) * 60));
  escena.noche = calcularNoche(d);
  escena.hora = d.getHours(); escena.minuto = d.getMinutes();
  actualizarDetalle();
}

// Comprobación del mapa: todos los puestos deben ser alcanzables desde la entrada.
function comprobarMapa() {
  const malos = [];
  for (const id in ESTACIONES) for (const p of ESTACIONES[id].puntos) {
    if (!esTransitable(p[0], p[1]) || !buscarRuta(ENTRADA[0], ENTRADA[1], p[0], p[1])) malos.push(id + '@' + p.join(','));
  }
  if (malos.length) console.warn('Gráfica de agentes: puestos inalcanzables', malos);
  return malos;
}

function iniciar() {
  construirFondo();
  redimensionar();
  if (window.ResizeObserver) new ResizeObserver(redimensionar).observe($('escenario'));
  window.addEventListener('resize', redimensionar);
  tictac();
  setInterval(tictac, 1000);
  comprobarMapa();
  setConexion(decidirModo(DEMO_POR_URL, null));
  refrescarUI(INSTANTANEA_VACIA, new Set());
  requestAnimationFrame(bucle);
  if (DEMO_POR_URL) entrarDemo();
  ciclo();
  // Gancho de depuración de solo lectura (útil desde la consola del navegador y en las pruebas).
  window.graficaAgentes = Object.freeze({ personajes, escena, vista, comprobarMapa, datos, ui, particulas,
    decidirModo, esperaSondeo, imagenComfy, CABALLETE });
}
iniciar();
})();
