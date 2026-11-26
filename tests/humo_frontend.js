/* Prueba de humo del frontend (web\juego.js) sin navegador.
   Ejecuta el juego entero dentro de Node con un DOM y un canvas de mentira, reloj virtual y un
   "servidor" simulado, y comprueba: sin API nunca hay demo (solo con ?demo=1 o D), paso a en vivo,
   la última imagen real de ComfyUI (caballete y ficha; reducida una vez, sin imágenes gigantes), el vídeo en curso, datos raros (30 agentes,
   textos enormes, ids repetidos, tipos/estados/estaciones desconocidos, gpu nula), 0 agentes,
   caída y recuperación del servidor, pestaña oculta, teclado, reducir movimiento y que nunca se
   usa innerHTML ni se pintan coordenadas NaN.
   Uso:  node tests\humo_frontend.js
   Solo lee web\juego.js y web\index.html; no escribe nada ni abre la red. */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const WEB = path.join(__dirname, '..', 'web');
const CODIGO = fs.readFileSync(path.join(WEB, 'juego.js'), 'utf8');
const HTML = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
const IDS_HTML = [...HTML.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]);
const ahoraReal = () => new Promise(r => setImmediate(r));

let fallos = 0;
function comprobar(cond, texto) {
  if (cond) console.log('  ok   ' + texto);
  else { fallos++; console.log('  FALLO ' + texto); }
}

/* ------------------------------------------------------------------ entorno falso */
function crearEntorno(opciones) {
  const env = { ms: 0, timers: new Map(), sigId: 1, raf: null, errores: [], avisos: [], textos: [], peticiones: 0,
    imagenes: [], dibujadas: [], imagenFalla: false, dimsImagen: [1152, 2048],
    servidor: { modo: 'caido', cuerpo: null }, reducido: !!opciones.reducido, ancho: opciones.ancho || 1400, alto: opciones.alto || 800 };

  class Texto { constructor(s) { this._t = String(s); this.parentNode = null; } get textContent() { return this._t; } }
  class Elem {
    constructor(tag) {
      this.tagName = String(tag || 'div').toUpperCase(); this.children = []; this.parentNode = null;
      this.style = {}; this.dataset = {}; this.attrs = {}; this._t = ''; this.hidden = false; this.title = '';
      this.className = ''; this.listeners = {}; this.scrollTop = 0; this.type = '';
      const cl = new Set();
      this.classList = {
        toggle: (c, v) => { const on = v === undefined ? !cl.has(c) : !!v; if (on) cl.add(c); else cl.delete(c); return on; },
        contains: c => cl.has(c), add: c => cl.add(c), remove: c => cl.delete(c)
      };
    }
    get textContent() { return this._t + this.children.map(c => c.textContent).join(''); }
    set textContent(v) { this.children.forEach(c => { c.parentNode = null; }); this.children = []; this._t = String(v); }
    get innerHTML() { throw new Error('innerHTML leído'); }
    set innerHTML(v) { throw new Error('innerHTML usado'); }
    get outerHTML() { throw new Error('outerHTML usado'); }
    insertAdjacentHTML() { throw new Error('insertAdjacentHTML usado'); }
    appendChild(n) {
      if (n.esFragmento) { n.children.slice().forEach(h => this.appendChild(h)); n.children = []; return n; }
      if (n.parentNode) n.parentNode._quitar(n);
      n.parentNode = this; this.children.push(n); return n;
    }
    append(...ns) { ns.forEach(n => this.appendChild(typeof n === 'string' ? new Texto(n) : n)); }
    insertBefore(n, ref) {
      if (!ref) return this.appendChild(n);
      if (n.parentNode) n.parentNode._quitar(n);
      n.parentNode = this; this.children.splice(this.children.indexOf(ref), 0, n); return n;
    }
    _quitar(n) { const i = this.children.indexOf(n); if (i >= 0) this.children.splice(i, 1); n.parentNode = null; }
    remove() { if (this.parentNode) this.parentNode._quitar(this); }
    replaceChildren(...ns) { this.children.forEach(c => { c.parentNode = null; }); this.children = []; this._t = ''; this.append(...ns); }
    contains(n) { for (let x = n; x; x = x.parentNode) if (x === this) return true; return false; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
    emitir(t, ev) { (this.listeners[t] || []).forEach(fn => fn(ev || {})); }
    focus() { documento.activeElement = this; }
    getBoundingClientRect() { return { left: 0, top: 0, width: env.ancho - 330, height: env.alto - 50 }; }
    getContext() { return crearCtx(); }
  }
  function crearCtx() {
    const o = { font: '10px monospace', globalAlpha: 1, fillStyle: '#000' };
    return new Proxy(o, {
      get(obj, k) {
        if (k in obj) return obj[k];
        if (k === 'measureText') return s => ({ width: String(s).length * 6 });
        if (k === 'createRadialGradient') return () => ({ addColorStop() {} });
        return (...args) => {
          for (const a of args) if (typeof a === 'number' && !Number.isFinite(a)) throw new Error('Número no finito en ' + String(k));
          if (k === 'fillText') env.textos.push(String(args[0]));
          if (k === 'drawImage' && args[0] && (args[0].esImagenFalsa || (env.G && args[0] === env.G.imagenComfy.img)) && env.dibujadas.length < 1000) env.dibujadas.push({ img: args[0] });
        };
      },
      set(obj, k, v) {
        if (typeof v === 'number' && !Number.isFinite(v)) throw new Error('Valor no finito en ' + String(k));
        obj[k] = v; return true;
      }
    });
  }
  const elems = {};
  for (const id of IDS_HTML) { const e = new Elem(id === 'lienzo' ? 'canvas' : 'div'); e.id = id; elems[id] = e; }
  elems['detalle'].hidden = true;
  elems['insignia-demo'].hidden = true;
  const docListeners = {};
  const documento = {
    hidden: false, activeElement: null, body: new Elem('body'),
    getElementById: id => elems[id] || null,
    createElement: t => { const e = new Elem(t); if (t === 'canvas') { e.width = 300; e.height = 150; } return e; },
    createDocumentFragment: () => { const f = new Elem('#fragmento'); f.esFragmento = true; return f; },
    createTextNode: s => new Texto(s),
    addEventListener: (t, fn) => { (docListeners[t] = docListeners[t] || []).push(fn); }
  };
  const winListeners = {};
  const sandbox = {
    document: documento,
    location: { search: opciones.search || '' },
    console: {
      log() {}, info() {},
      warn: (...a) => env.avisos.push(a.map(String).join(' ')),
      error: (...a) => env.errores.push(a.map(x => (x && x.stack) || String(x)).join(' '))
    },
    performance: { now: () => env.ms },
    requestAnimationFrame: cb => { env.raf = cb; return 1; },
    setTimeout: (fn, ms) => { const id = env.sigId++; env.timers.set(id, { fn, t: env.ms + Math.max(0, +ms || 0), cada: 0 }); return id; },
    setInterval: (fn, ms) => { const id = env.sigId++; env.timers.set(id, { fn, t: env.ms + ms, cada: ms }); return id; },
    clearTimeout: id => { env.timers.delete(id); },
    clearInterval: id => { env.timers.delete(id); },
    AbortController, URLSearchParams,
    fetch: async () => {
      env.peticiones++;
      const s = env.servidor;
      if (s.modo === 'caido') throw new TypeError('Failed to fetch');
      if (s.modo === 'http500') return { ok: false, status: 500, headers: { get: () => 'text/plain' } };
      if (s.modo === 'nojson') return { ok: true, status: 200, headers: { get: () => 'text/html' }, json: async () => { throw new Error('x'); } };
      const cuerpo = typeof s.cuerpo === 'function' ? s.cuerpo() : s.cuerpo;
      return { ok: true, status: 200, headers: { get: () => 'application/json; charset=utf-8' }, json: async () => JSON.parse(JSON.stringify(cuerpo)) };
    },
    addEventListener: (t, fn) => { (winListeners[t] = winListeners[t] || []).push(fn); },
    devicePixelRatio: opciones.dpr || 1,
    matchMedia: q => ({ matches: q.indexOf('reduced-motion') >= 0 ? env.reducido : (q.indexOf('max-width: 1100px') >= 0 ? env.ancho <= 1100 : false), addEventListener() {} })
  };
  sandbox.window = sandbox;
  // Image() de mentira: «carga» en 20 ms virtuales (o falla si env.imagenFalla).
  class ImagenFalsa {
    constructor() { this.esImagenFalsa = true; this.naturalWidth = 0; this.naturalHeight = 0; this._src = ''; this.onload = null; this.onerror = null; env.imagenes.push(this); }
    get src() { return this._src; }
    set src(v) {
      this._src = String(v);
      sandbox.setTimeout(() => {
        if (env.imagenFalla) { if (this.onerror) this.onerror(); }
        else { this.naturalWidth = env.dimsImagen[0]; this.naturalHeight = env.dimsImagen[1]; if (this.onload) this.onload(); }
      }, 20);
    }
  }
  sandbox.Image = ImagenFalsa;
  env.sandbox = sandbox; env.doc = documento; env.elems = elems; env.docListeners = docListeners; env.winListeners = winListeners;

  env.cargar = () => { vm.createContext(sandbox); vm.runInContext(CODIGO, sandbox, { filename: 'juego.js' }); env.G = sandbox.graficaAgentes; };
  // Avanza el reloj virtual: temporizadores, promesas y fotogramas (si la pestaña está visible).
  env.avanzar = async (ms, paso) => {
    paso = paso || 50;
    const fin = env.ms + ms;
    while (env.ms < fin) {
      env.ms += paso;
      for (;;) {
        let prox = null;
        for (const [id, tm] of env.timers) if (tm.t <= env.ms && (!prox || tm.t < prox[1].t)) prox = [id, tm];
        if (!prox) break;
        const [id, tm] = prox;
        if (tm.cada) tm.t += tm.cada; else env.timers.delete(id);
        tm.fn();
        await ahoraReal();
      }
      if (!documento.hidden && env.raf) { const cb = env.raf; env.raf = null; cb(env.ms); }
      await ahoraReal();
      if (env.alPaso) env.alPaso();
    }
  };
  env.tecla = (key, repeat) => (winListeners.keydown || []).forEach(fn => fn({ key, repeat: !!repeat, target: documento.body }));
  env.ocultar = h => { documento.hidden = h; (docListeners.visibilitychange || []).forEach(fn => fn()); };
  return env;
}

/* ------------------------------------------------------------------ datos de prueba */
const REAL = {
  hora: '2026-09-30T23:18:22+02:00', gpu: { usada_mib: 1013, total_mib: 8192, uso_pct: 25 },
  agentes: [
    { id: 'openclaw-asistente', nombre: 'Asistente', tipo: 'openclaw', presente: true, estado: 'esperando', actividad: 'Esperando tu permiso para ejecutar', estacion: 'mando', progreso: null, desde: '2026-09-30T23:11:54+02:00', detalles: { encargo: 'chat web' } },
    { id: 'openclaw-autonomo', nombre: 'Autónomo', tipo: 'openclaw', presente: true, estado: 'trabajando', actividad: 'Ejecutando crear_video.py · montar', estacion: 'video', progreso: null, desde: '2026-09-30T23:15:04+02:00', detalles: {} },
    { id: 'openclaw-gateway', nombre: 'Gateway', tipo: 'gateway', presente: true, estado: 'trabajando', actividad: 'Coordinando a Asistente y Autónomo', estacion: 'mando', progreso: null, desde: '2026-09-30T23:15:04+02:00', detalles: { puerto: 18789, 'versión': '2026.9.6' } },
    { id: 'modelo-openclaw', nombre: 'Modelo de OpenClaw', tipo: 'modelo', presente: true, estado: 'cargando', actividad: 'Cargando el modelo en la GPU…', estacion: 'cerebro', progreso: 0.4, desde: '2026-09-30T23:15:04+02:00', detalles: { puerto: 8084 } },
    { id: 'rutina-pr3cise', nombre: 'Rutina Pr3cise', tipo: 'rutina', presente: false, estado: 'dormido', actividad: 'Durmiendo · próxima mañana 14:30', estacion: 'descanso', progreso: null, desde: '2026-09-30T23:15:04+02:00', detalles: {} },
    { id: 'comfyui', nombre: 'ComfyUI', tipo: 'comfyui', presente: false, estado: 'apagado', actividad: 'Apagado', estacion: 'pintura', progreso: null, desde: '2026-09-30T23:15:04+02:00', detalles: { puerto: 8188 } },
    { id: 'claude', nombre: 'Claude', tipo: 'claude', presente: true, estado: 'trabajando', actividad: 'Trabajando en 1 de 4 sesiones', estacion: 'claude', progreso: null, desde: '2026-09-30T23:18:18+02:00', detalles: { sesiones: 4 } }
  ],
  eventos: [
    { t: '2026-09-30T23:01:41+02:00', agente: 'openclaw-asistente', texto: 'Asistente recibe un mensaje del chat', nivel: 'info' },
    { t: '2026-09-30T23:02:11+02:00', agente: 'modelo-openclaw', texto: 'Modelo de OpenClaw listo en 20 s', nivel: 'ok' },
    { t: '2026-09-30T23:03:11+02:00', agente: 'openclaw-autonomo', texto: 'Falló una llamada al modelo', nivel: 'aviso' }
  ]
};

function basura(n) {
  const r = (() => { let a = 12345; return () => { a = (a * 1103515245 + 12345) & 0x7fffffff; return a / 0x7fffffff; }; })();
  const elegir = l => l[(r() * l.length) | 0];
  const ESTADOS = ['apagado', 'dormido', 'esperando', 'pensando', 'trabajando', 'cargando', 'error', 'raro', null, 5];
  const TIPOS = ['openclaw', 'gateway', 'modelo', 'comfyui', 'rutina', 'bots', 'vigilante', 'panel', 'claude', 'otro', 'alien', undefined];
  const ESTACIONES = ['mando', 'video', 'captacion', 'web', 'taller', 'cerebro', 'pintura', 'bots', 'claude', 'puerta', 'descanso', 'trading', 'fuera', 'cocina', null, 7];
  const agentes = [];
  for (let i = 0; i < n; i++) {
    agentes.push({
      id: i === 3 ? '' : 'ag-' + i + (i % 7 === 0 ? '<script>alert(1)</script>' : ''),
      nombre: i % 5 === 0 ? 'N'.repeat(200) + '\u202e\u0000\u2028' : '<img src=x onerror=alert(1)> ' + i,
      tipo: elegir(TIPOS), presente: i % 3 !== 0, estado: elegir(ESTADOS),
      actividad: 'Actividad muy larga '.repeat(i % 4 + 1) + 'supercalifragilisticoespialidosoextraordinariamente' + '\n\t<b>x</b>',
      estacion: elegir(ESTACIONES), progreso: [null, 0.5, 'NaN', 7, -1, '0.3'][i % 6],
      desde: ['2026-09-30T23:15:04+02:00', 'mal', null, 12345, '2026-09-30T23:15:04.123456'][i % 5],
      detalles: i % 4 === 0 ? 'x' : i % 4 === 1 ? [1, 2] : { PID: 123, obj: { a: 1 }, nulo: null, bool: true, ['k'.repeat(50)]: 'v'.repeat(100), n: Infinity }
    });
  }
  agentes.push(agentes[1], null, 'cadena', 42, { id: 'x-desconocida', nombre: 'Desconocida', tipo: 'otro', presente: true, estado: 'trabajando', estacion: 'cocina', actividad: 'Algo' });
  return {
    hora: 'no es fecha', gpu: null, agentes,
    eventos: [{ t: '2026-09-30T23:00:00+02:00', agente: 'ag-1', texto: 'Hola <b>mundo</b>', nivel: 'ok' }, { t: null, texto: '' }, 'basura',
      { agente: 'ag-2', texto: 'x'.repeat(500), nivel: 'raro' }, null]
  };
}

/* ------------------------------------------------------------------ escenarios */
async function escenarioPrincipal() {
  console.log('\n[1] Arranque sin API → «Conectando…», luego «Sin conexión», NUNCA demo');
  const env = crearEntorno({});
  env.cargar();
  const G = env.G;
  comprobar(G.comprobarMapa().length === 0, 'todos los puestos del mapa son alcanzables');
  comprobar(env.elems['conexion-texto'].textContent === 'Conectando…', 'empieza en «Conectando…»');
  await env.avanzar(2000);
  comprobar(!G.datos.demo && G.datos.modo === 'sinconexion', 'si /api/estado falla NO entra en demo: «Sin conexión»');
  comprobar(env.elems['conexion-texto'].textContent === 'Sin conexión · reintentando', 'indicador "Sin conexión · reintentando"');
  comprobar(env.elems['insignia-demo'].hidden === true, 'no se ve la franja DEMO');
  comprobar(G.personajes.size === 0, 'mapa vacío: no se inventa ningún agente');
  comprobar(env.textos.some(s => s === 'Sin conexión con el servidor · reintentando'), 'cartel «Sin conexión con el servidor · reintentando» sobre el mapa');
  comprobar(env.elems['lista-agentes'].textContent === 'Sin datos: esperando al servidor', 'la plantilla dice que no hay datos');
  const pIni = env.peticiones;
  await env.avanzar(30000);
  const n30 = env.peticiones - pIni;
  comprobar(n30 >= 9 && n30 <= 11, 'sin conexión se reintenta cada ~3 s (' + n30 + ' peticiones en 30 s)');
  comprobar(!G.datos.demo && G.personajes.size === 0 && env.imagenes.length === 0, 'tras 30 s sigue sin demo, sin personajes y sin pedir imágenes');

  console.log('\n[1b] Decisión pura del modo: la demo SOLO si se pide');
  const dm = G.decidirModo;
  let nuncaDemo = true;
  for (const pedida of [false, undefined, null, 0, 1, 'true', '1', {}]) {
    for (const res of [null, 'ok', 'fallo', 'raro', undefined]) if (dm(pedida, res) === 'demo') nuncaDemo = false;
  }
  comprobar(nuncaDemo, 'sin pedirla (solo true la pide) nunca sale "demo", pase lo que pase con la API');
  comprobar(dm(true, 'fallo') === 'demo' && dm(true, 'ok') === 'demo' && dm(true, null) === 'demo', 'con ?demo=1 o D: demo');
  comprobar(dm(false, null) === 'conectando' && dm(false, 'ok') === 'vivo' && dm(false, 'fallo') === 'sinconexion', 'conectando → vivo / sin conexión');
  comprobar(G.esperaSondeo('sinconexion', false) === 3000 && G.esperaSondeo('conectando', false) === 3000 &&
    G.esperaSondeo('vivo', false) === 1500 && G.esperaSondeo('vivo', true) === 5000, 'esperas: 3 s sin conexión, 1,5 s en vivo, 5 s oculta');

  console.log('\n[1c] Tecla D: demo explícita, 10 min simulados');
  env.tecla('d');
  await env.avanzar(500);
  comprobar(G.datos.demo && G.datos.modo === 'demo', 'D activa la demo');
  comprobar(env.elems['insignia-demo'].hidden === false && /id="insignia-demo"[^>]*>MODO DEMO · datos simulados, no es real/.test(HTML),
    'franja grande «MODO DEMO · datos simulados, no es real»');
  comprobar(env.elems['conexion-texto'].textContent === 'MODO DEMO', 'indicador "MODO DEMO"');
  comprobar(env.doc.body.classList.contains('modo-demo'), 'el cuerpo lleva la clase modo-demo');

  // Seguimiento: nadie se queda atascado. Se mide cuánto tarda cada uno en llegar a un MISMO destino
  // (si el destino cambia por el camino, el trayecto empieza de nuevo) y si se queda quieto con ruta.
  const andandoDesde = new Map(), quietoDesde = new Map();
  let maxAndando = 0, maxQuieto = 0, maxParticulas = 0, llegadas = 0;
  const estados = new Set(), estaciones = new Set();
  env.alPaso = () => {
    for (const c of G.personajes.values()) {
      estados.add(c.estado); if (c.estAsignada) estaciones.add(c.estAsignada);
      const clave = c.id + "@" + (c.casilla ? c.casilla.join(",") : "-");
      if (c.ruta.length) {
        const prev = andandoDesde.get(c.id);
        if (!prev || prev.clave !== clave) andandoDesde.set(c.id, { clave, t: env.ms });
        maxAndando = Math.max(maxAndando, env.ms - andandoDesde.get(c.id).t);
        const pos = c.x.toFixed(3) + "," + c.y.toFixed(3), q = quietoDesde.get(c.id);
        if (!q || q.pos !== pos) quietoDesde.set(c.id, { pos, t: env.ms });
        else maxQuieto = Math.max(maxQuieto, env.ms - q.t);
      } else {
        if (andandoDesde.has(c.id)) llegadas++;
        andandoDesde.delete(c.id); quietoDesde.delete(c.id);
      }
    }
    maxParticulas = Math.max(maxParticulas, G.particulas.filter(p => p.vivo).length);
  };
  const peticionesAntesDemo = env.peticiones;
  await env.avanzar(10 * 60 * 1000);
  env.alPaso = null;
  comprobar(env.errores.length === 0, 'sin errores en consola durante la demo' + (env.errores.length ? ': ' + env.errores[0].slice(0, 300) : ''));
  comprobar(maxAndando < 15000, 'todo trayecto a un mismo destino dura < 15 s (máx ' + (maxAndando / 1000).toFixed(1) + ' s, ' + llegadas + ' llegadas)');
  comprobar(maxQuieto < 200, 'nadie se queda clavado con ruta pendiente (máx ' + maxQuieto + ' ms)');
  comprobar(maxParticulas <= 220, 'partículas acotadas (máx ' + maxParticulas + ')');
  for (const e of ['dormido', 'pensando', 'trabajando', 'cargando', 'esperando', 'apagado']) comprobar(estados.has(e), 'la demo pasa por el estado ' + e);
  for (const e of ['mando', 'video', 'captacion', 'web', 'taller', 'cerebro', 'pintura', 'bots', 'claude', 'puerta', 'descanso', 'trading', 'fuera']) comprobar(estaciones.has(e), 'la demo usa la sala ' + e);
  comprobar(env.peticiones === peticionesAntesDemo, 'en demo no se consulta la API (' + (env.peticiones - peticionesAntesDemo) + ' peticiones)');
  comprobar(env.imagenes.length === 0 && !G.imagenComfy.img, 'en demo nunca se pide ni se pinta una imagen real de ComfyUI');

  console.log('\n[2] D otra vez con la API ya en marcha → En vivo, sin restos de la demo');
  env.servidor = { modo: 'json', cuerpo: REAL };
  env.tecla('D');
  comprobar(G.personajes.size === 0 && !G.datos.demo, 'al salir de la demo se borran los personajes inventados');
  await env.avanzar(6000);
  comprobar(!G.datos.demo && G.datos.modo === 'vivo', 'pasa a "En vivo" sin recargar');
  comprobar(env.elems['insignia-demo'].hidden === true && !env.doc.body.classList.contains('modo-demo'), 'desaparece la franja DEMO');
  await env.avanzar(8000);
  const ids = [...G.personajes.keys()].sort();
  comprobar(ids.join() === REAL.agentes.map(a => a.id).sort().join(), 'solo están los personajes de la API (' + ids.length + ')');
  comprobar(env.elems['lista-eventos'].textContent.indexOf('Gateway de OpenClaw listo') < 0, 'ni un evento de la demo en la lista');
  const asis = G.personajes.get('openclaw-asistente');
  comprobar(asis.estAsignada === 'mando' && !asis.ruta.length, 'el Asistente que pide permiso está en el centro de mando');
  const rut = G.personajes.get('rutina-pr3cise');
  comprobar(rut.estAsignada === 'descanso' && !rut.desvanecido, 'la rutina dormida (proceso ausente) duerme en descanso, no en el almacén');
  const comfy = G.personajes.get('comfyui');
  comprobar(comfy.estAsignada === 'fuera' && comfy.desvanecido, 'ComfyUI apagado va gris al almacén');
  const gw = G.personajes.get('openclaw-gateway');
  comprobar(gw.fijo && Math.abs(gw.x - 16) < 0.01, 'el gateway se queda fijo en su rack');
  const eventos = env.elems['lista-eventos'].textContent;
  comprobar(eventos.indexOf('Asistente: Asistente') < 0, 'no se repite el nombre en los eventos');
  comprobar(eventos.indexOf('Autónomo: Falló una llamada') >= 0, 'se antepone el nombre cuando el texto no lo lleva');
  comprobar(/8,0 GB/.test(env.elems['gpu-texto'].textContent), 'VRAM con coma decimal: ' + env.elems['gpu-texto'].textContent);

  console.log('\n[3] Teclado y selección');
  env.tecla('1');
  comprobar(env.elems['detalle'].hidden === false && env.elems['det-nombre'].textContent === 'Asistente', 'la tecla 1 abre la ficha del Asistente');
  const botones = env.elems['lista-agentes'].children.map(li => li.children[0]);
  comprobar(botones.every(b => b.tagName === 'BUTTON'), 'las filas de la plantilla son botones (Tab + Intro)');
  comprobar(botones[0].getAttribute('aria-pressed') === 'true', 'la fila seleccionada lleva aria-pressed');
  env.tecla('Escape');
  comprobar(env.elems['detalle'].hidden === true, 'Esc cierra la ficha');
  botones[1].emitir('click');
  comprobar(env.elems['det-nombre'].textContent === 'Autónomo', 'clic en una fila abre su ficha');

  console.log('\n[4] Datos raros: 30+ agentes, textos enormes, tipos/estados/estaciones desconocidos, gpu nula');
  env.servidor = { modo: 'json', cuerpo: basura(33) };
  env.textos.length = 0;
  await env.avanzar(15000);
  comprobar(env.errores.length === 0, 'sin errores con datos raros' + (env.errores.length ? ': ' + env.errores[0].slice(0, 300) : ''));
  comprobar(G.personajes.size === 33, 'ids vacíos, repetidos y entradas no-objeto se descartan (' + G.personajes.size + ' personajes)');
  comprobar(G.personajes.get('x-desconocida').estAsignada === 'taller', 'estación desconocida → taller');
  comprobar(env.elems['gpu-texto'].textContent === 'sin datos', 'gpu nula → "sin datos"');
  const largo = env.textos.reduce((m, s) => Math.max(m, s.length), 0);
  comprobar(largo <= 61, 'ningún texto pintado supera 61 caracteres (máx ' + largo + ')');
  comprobar(!env.textos.some(s => /[\u0000-\u001f\u202e\u2028]/.test(s)), 'no se pintan caracteres de control ni bidi');
  const nombres = [...G.personajes.values()].map(c => c.a.nombre);
  comprobar(nombres.every(n => n.length <= 30), 'nombres recortados a 30');
  comprobar(env.elems['lista-agentes'].children.length === 33, 'la plantilla tiene una fila por agente');

  console.log('\n[5] 0 agentes');
  env.servidor = { modo: 'json', cuerpo: { hora: null, gpu: null, agentes: [], eventos: [] } };
  await env.avanzar(8000);
  comprobar(G.personajes.size === 0, 'todos salen por la puerta y desaparecen');
  comprobar(env.elems['lista-agentes'].textContent === 'Ningún agente a la vista', 'la plantilla vacía lo dice');
  comprobar(env.elems['lista-eventos'].textContent === 'Sin eventos todavía', 'eventos vacíos lo dicen');

  console.log('\n[6] Caída y recuperación del servidor');
  env.servidor = { modo: 'json', cuerpo: REAL };
  await env.avanzar(4000);
  env.servidor = { modo: 'http500' };
  await env.avanzar(4000);
  comprobar(G.datos.modo === 'sinconexion' && !G.datos.demo, 'HTTP 500 tras haber conectado → "Sin conexión", sin saltar a demo');
  comprobar(G.personajes.size === REAL.agentes.length, 'se conservan los últimos datos buenos');
  comprobar(env.textos.some(s => s.indexOf('Sin conexión con el servidor') === 0), 'se pinta el cartel de sin conexión');
  env.servidor = { modo: 'nojson' };
  await env.avanzar(3000);
  comprobar(G.datos.modo === 'sinconexion', 'respuesta no JSON también cuenta como sin conexión');
  env.servidor = { modo: 'json', cuerpo: { agentes: 'no es lista' } };
  await env.avanzar(3000);
  comprobar(G.datos.modo === 'sinconexion', 'JSON con forma inesperada se rechaza');
  env.servidor = { modo: 'json', cuerpo: REAL };
  await env.avanzar(3000);
  comprobar(G.datos.modo === 'vivo', 'se recupera solo a "En vivo"');

  console.log('\n[7] Pestaña oculta y vuelta');
  env.ocultar(true);
  await env.avanzar(2000);
  const antes = env.peticiones, particulasAlOcultar = G.particulas.filter(p => p.vivo).length;
  env.servidor = { modo: 'json', cuerpo: basura(12) };
  await env.avanzar(20000);
  const ocultas = env.peticiones - antes;
  comprobar(ocultas >= 3 && ocultas <= 5, 'oculta: se consulta cada ~5 s (' + ocultas + ' peticiones en 20 s)');
  comprobar(G.particulas.filter(p => p.vivo).length <= particulasAlOcultar, 'oculta: no se emiten partículas nuevas');
  const p0 = env.peticiones;
  const viejas = new Set(G.particulas.filter(p => p.vivo).map(p => p.x + '|' + p.y + '|' + p.vida));
  env.ocultar(false);
  await env.avanzar(100);
  comprobar(env.peticiones > p0, 'al volver se pide el estado enseguida');
  comprobar(!G.particulas.some(p => p.vivo && viejas.has(p.x + '|' + p.y + '|' + p.vida)) &&
    G.particulas.filter(p => p.vivo).length < Math.max(1, viejas.size), 'al volver se descartan las partículas congeladas (' + viejas.size + ' había)');
  await env.avanzar(100);
  const andando = [...G.personajes.values()].filter(c => c.ruta.length && !c.retirar).length;
  comprobar(andando === 0, 'al volver cada personaje aparece ya en su destino');
  comprobar(env.errores.length === 0, 'sin errores en todo el escenario' + (env.errores.length ? ': ' + env.errores[0].slice(0, 300) : ''));

  console.log('\n[8] Tecla D: demo manual y vuelta');
  env.tecla('d');
  await env.avanzar(2000);
  comprobar(G.datos.demo && env.elems['conexion-texto'].textContent === 'MODO DEMO', 'D activa la demo manual');
  comprobar(env.elems['lista-eventos'].textContent.indexOf('Modelo de OpenClaw listo en 20 s') < 0, 'en demo no se mezclan eventos reales');
  env.tecla('D');
  await env.avanzar(2000);
  comprobar(!G.datos.demo && G.datos.modo === 'vivo', 'D otra vez vuelve a en vivo');
  // Revisión: mantener la D pulsada (repetición del teclado) alternaba demo/real sin parar
  env.tecla('d', true); env.tecla('d', true); env.tecla('d', true);
  await env.avanzar(500);
  comprobar(!G.datos.demo && G.datos.modo === 'vivo', 'la repetición automática de la tecla D no cambia de modo');
}

async function escenarioImagenes() {
  console.log('\n[10] ComfyUI: la última imagen real en el caballete y en la ficha; vídeo en la ficha');
  const env = crearEntorno({});
  env.cargar();
  const G = env.G;
  const conImagen = (id, extra) => {
    const r = JSON.parse(JSON.stringify(REAL));
    const c = r.agentes.find(a => a.id === 'comfyui');
    Object.assign(c, { presente: true, estado: 'trabajando', actividad: 'Pintando: «woman in a straw hat on a sunny…» · 2 en cola',
      en_cola: 2, prompt: 'woman in a straw hat on a sunny terrace, 35mm', pedido_por: 'Estudio Z-Image',
      ultima_imagen: { id, hora: '2026-09-30T23:40:12+02:00', pedido_por: 'Estudio Z-Image' } }, extra || {});
    const au = r.agentes.find(a => a.id === 'openclaw-autonomo');
    Object.assign(au, { actividad: 'Creando vídeo «Ferralla medida como se dibu…» · imágenes 2/6', progreso: 0.25,
      video: { tipo: 'video', titulo: 'Ferralla medida como se dibuja', marca: 'pr3cise', escenas: 6, idiomas: ['es', 'en', '<x>'],
        fase: 'imagenes', fase_texto: 'imágenes 2/6', hechas: 2, total: 6 },
      detalles: { job: 'video-ferralla', marca: 'pr3cise', fase: 'imágenes 2/6' } });
    return r;
  };
  env.servidor = { modo: 'json', cuerpo: conImagen('0123456789ab') };
  await env.avanzar(4000);   // el primer reintento sin conexión llega a los ~3 s
  comprobar(env.imagenes.length === 1 && env.imagenes[0].src === '/api/comfyui/ultima?v=0123456789ab', 'pide la imagen al servidor local con ?v=<id>');
  comprobar(G.imagenComfy.img && G.imagenComfy.idCargada === '0123456789ab', 'la imagen cargada queda lista para el caballete');
  env.textos.length = 0;
  await env.avanzar(3000);
  comprobar(env.imagenes.length === 1, 'misma imagen: no se vuelve a pedir');
  comprobar(env.dibujadas.some(d => d.img === G.imagenComfy.img), 'se pinta en el caballete (drawImage con la imagen real)');
  const mini = G.imagenComfy.img;
  comprobar(mini && mini.tagName === 'CANVAS' && mini.width === 450 && mini.height === 800,
    'la imagen se reduce UNA vez a una copia pequeña (' + (mini && mini.width) + '×' + (mini && mini.height) + ')');
  comprobar(env.dibujadas.filter(d => d.img === env.imagenes[0]).length === 1 && env.dibujadas.filter(d => d.img === mini).length > 20,
    'la original solo se usa para reducirla; cada fotograma pinta la copia');
  G.ui.hover = null;
  env.tecla(String(REAL.agentes.findIndex(a => a.id === 'comfyui') + 1));
  await env.avanzar(200);
  const lista = env.elems['det-lista'].textContent;
  comprobar(env.elems['det-imagen'].hidden === false && env.elems['det-lienzo'].hidden === false, 'la ficha de ComfyUI enseña la imagen en grande');
  comprobar(/Estudio Z-Image/.test(env.elems['det-imagen-pie'].textContent) && /23:40:12/.test(env.elems['det-imagen-pie'].textContent), 'pie con hora y quién la pidió');
  comprobar(/Pintandowoman in a straw hat/.test(lista) && /Pedido porEstudio Z-Image/.test(lista) && /En cola2/.test(lista), 'ficha: prompt, pedido por y en cola');
  comprobar((lista.match(/Pedido por/g) || []).length === 1, 'sin filas repetidas');
  // El caballete: al pasar el ratón se ve en grande y con un clic se abre la ficha de ComfyUI
  env.tecla('Escape');
  const E = G.CABALLETE, V = G.vista;
  const punto = { clientX: (V.ox + (E.x + E.w / 2) * V.s) / V.dpr, clientY: (V.oy + (E.y + E.h / 2) * V.s) / V.dpr };
  env.elems['lienzo'].emitir('pointermove', punto);
  env.dibujadas.length = 0;
  await env.avanzar(100);
  comprobar(G.ui.caballete === true && env.dibujadas.length >= 2, 'ratón sobre el caballete: la imagen también en grande');
  env.elems['lienzo'].emitir('click', punto);
  comprobar(G.ui.seleccion === 'comfyui', 'clic en el caballete abre la ficha de ComfyUI');
  env.elems['lienzo'].emitir('pointerleave', {});
  // Imagen nueva
  env.servidor = { modo: 'json', cuerpo: conImagen('abcdefabcdef') };
  await env.avanzar(3000);
  comprobar(env.imagenes.length === 2 && G.imagenComfy.idCargada === 'abcdefabcdef', 'imagen nueva → se pide la nueva');
  // Imagen que no carga: se sigue viendo la anterior y se reintenta pasado un rato
  env.imagenFalla = true;
  env.servidor = { modo: 'json', cuerpo: conImagen('ffffffffffff') };
  await env.avanzar(3000);
  comprobar(G.imagenComfy.idCargada === 'abcdefabcdef' && G.imagenComfy.img, 'si falla la nueva, sigue la última buena');
  const pedidasFallo = env.imagenes.length;
  await env.avanzar(5000);
  comprobar(env.imagenes.length === pedidasFallo, 'no se insiste enseguida con la que falló');
  env.imagenFalla = false;
  await env.avanzar(9000);
  comprobar(G.imagenComfy.idCargada === 'ffffffffffff', 'se reintenta pasados ~10 s');
  // Revisión: una imagen gigante (o una «bomba» que el servidor no hubiera parado) no se pinta
  env.dimsImagen = [20000, 20000];
  env.servidor = { modo: 'json', cuerpo: conImagen('0000000000aa') };
  env.dibujadas.length = 0;
  await env.avanzar(3000);
  const gigante = env.imagenes[env.imagenes.length - 1];
  comprobar(gigante.src === '/api/comfyui/ultima?v=0000000000aa' && G.imagenComfy.idCargada === 'ffffffffffff' &&
    G.imagenComfy.idFallida === '0000000000aa' && !env.dibujadas.some(d => d.img === gigante),
    'imagen de 20000×20000: ni se pinta ni se reduce; sigue la anterior y cuenta como fallo');
  env.dimsImagen = [1152, 2048];
  // Datos hostiles en los campos nuevos
  env.servidor = { modo: 'json', cuerpo: conImagen('../../etc/x', { prompt: '‮<b>x</b>\u0000' + 'p'.repeat(500), pedido_por: 'q'.repeat(300), en_cola: -5 }) };
  const antes = env.imagenes.length;
  await env.avanzar(3000);
  const co = G.personajes.get('comfyui').a;
  comprobar(env.imagenes.length === antes && !G.imagenComfy.img, 'id de imagen inválido: no se pide nada y se olvida la anterior');
  // Revisión: tras un fallo (idPedida vacío), si el servidor deja de anunciar imagen, la vieja se quedaba
  env.servidor = { modo: 'json', cuerpo: conImagen('abcdefabcdef') };
  await env.avanzar(3000);
  env.imagenFalla = true;
  env.servidor = { modo: 'json', cuerpo: conImagen('bbbbbbbbbbbb') };
  await env.avanzar(2000);
  env.imagenFalla = false;
  const sinUltima = conImagen('abcdefabcdef');
  delete sinUltima.agentes.find(a => a.id === 'comfyui').ultima_imagen;
  env.servidor = { modo: 'json', cuerpo: sinUltima };
  await env.avanzar(2000);
  comprobar(!G.imagenComfy.img, 'sin ultima_imagen en el servidor no queda ninguna imagen vieja en el caballete');
  // Revisión: recortar un texto no deja medio emoji (surrogate suelto)
  env.servidor = { modo: 'json', cuerpo: conImagen('abcdefabcdef', { prompt: 'a'.repeat(88) + '\uD83D\uDE00\uD83D\uDE00' }) };
  await env.avanzar(2000);
  const pr = G.personajes.get('comfyui').a.prompt;
  comprobar(pr.length <= 90 && !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])/.test(pr), 'recorte sin surrogates sueltos (' + JSON.stringify(pr.slice(-4)) + ')');
  comprobar(co.prompt.length <= 90 && co.pedidoPor.length <= 40 && co.enCola === null && !/[\u0000-\u001f‮]/.test(co.prompt), 'prompt, pedido_por y en_cola saneados');
  // Vídeo del Autónomo en su ficha y en el bocadillo (hasta 3 líneas)
  env.tecla(String(REAL.agentes.findIndex(a => a.id === 'openclaw-autonomo') + 1));
  await env.avanzar(200);
  const fichaAu = env.elems['det-lista'].textContent;
  comprobar(/VídeoFerralla medida como se dibuja/.test(fichaAu) && /Faseimágenes 2\/6/.test(fichaAu) && /Idiomases, en/.test(fichaAu), 'ficha del Autónomo: título, fase e idiomas (' + fichaAu.slice(0, 80) + ')');
  comprobar(env.elems['det-imagen'].hidden === true, 'la imagen solo sale en la ficha de ComfyUI');
  const au = G.personajes.get('openclaw-autonomo');
  comprobar(au.burbuja && au.burbuja.nLineas === 3 && au.burbuja.lineas.length <= 3, 'el bocadillo de un vídeo admite 3 líneas');
  // Sin conexión: nada de bocadillos con datos viejos
  env.tecla('Escape');
  env.servidor = { modo: 'caido' };
  await env.avanzar(4000);
  env.textos.length = 0;
  await env.avanzar(600);
  comprobar(G.datos.modo === 'sinconexion' && !env.textos.some(s => /Creando vídeo|Pintando/.test(s)), 'sin conexión no se pintan bocadillos con datos viejos');
  comprobar(env.textos.some(s => s.indexOf('Sin conexión con el servidor · reintentando') === 0), 'cartel de sin conexión');
  comprobar(env.errores.length === 0, 'sin errores' + (env.errores.length ? ': ' + env.errores[0].slice(0, 300) : ''));
}

async function escenarioReducido() {
  console.log('\n[9] ?demo=1 con "reducir movimiento", pantalla estrecha y DPR 2');
  const env = crearEntorno({ search: '?demo=1', reducido: true, ancho: 900, alto: 700, dpr: 2 });
  env.cargar();
  const G = env.G;
  let maxParticulas = 0;
  env.alPaso = () => { maxParticulas = Math.max(maxParticulas, G.particulas.filter(p => p.vivo && p.vy !== 0).length); };
  await env.avanzar(3 * 60 * 1000);
  comprobar(env.errores.length === 0, 'sin errores' + (env.errores.length ? ': ' + env.errores[0].slice(0, 300) : ''));
  comprobar(G.datos.demo && env.peticiones === 0, 'demo por URL: no consulta la API');
  comprobar(env.elems['insignia-demo'].hidden === false, 'demo por URL: franja DEMO visible');
  comprobar(maxParticulas === 0, 'sin partículas en movimiento con "reducir movimiento"');
  comprobar(G.vista.dpr === 2 && G.vista.s > 0, 'escala calculada con DPR 2 (s=' + G.vista.s.toFixed(2) + ')');
}

(async () => {
  try {
    await escenarioPrincipal();
    await escenarioReducido();
    await escenarioImagenes();
  } catch (e) {
    fallos++;
    console.log('EXCEPCIÓN: ' + (e && e.stack || e));
  }
  console.log(fallos ? '\n' + fallos + ' comprobaciones FALLARON' : '\nTodo correcto');
  process.exit(fallos ? 1 : 0);
})();
