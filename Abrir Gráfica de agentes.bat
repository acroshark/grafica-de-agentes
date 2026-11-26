@echo off
rem Grafica de agentes: abre http://127.0.0.1:8300/ (servidor local de solo lectura).
rem Si el servidor no esta en marcha, lo arranca oculto con pythonw (sin ventana de consola).
rem Usa el pythonw del PATH (o el lanzador pyw); para usar otro, define GRAFICA_PYTHONW con su ruta.
setlocal
set "PYW=pythonw"
where pythonw >nul 2>nul || set "PYW=pyw"
if defined GRAFICA_PYTHONW set "PYW=%GRAFICA_PYTHONW%"
start "" "%PYW%" -I -B "%~dp0servidor.py" --abrir
