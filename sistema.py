"""Fuentes del sistema para la Gráfica de agentes: solo la biblioteca estándar (ctypes y la API de
Windows) y SOLO LECTURA.

- listar_procesos(): una instantánea de los procesos (PID, PID del padre y nombre del ejecutable).
- linea_comandos(pid): la línea de comandos de un proceso, o None si no se puede leer (protegido, de
  otro usuario, ya ha salido...). Usa NtQueryInformationProcess (Windows 8.1 o posterior) y abre el
  proceso solo con PROCESS_QUERY_LIMITED_INFORMATION: nunca lee su memoria ni lo toca.
- system32() y env_limpio(): para lanzar herramientas del sistema (nvidia-smi) sin heredar el PATH ni
  el resto del entorno del usuario.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DISPONIBLE = os.name == "nt"
MAX_PROCESOS = 20_000
MAX_LINEA_BYTES = 70_000   # una línea de comandos de Windows cabe en 32 767 caracteres UTF-16


@dataclass
class Proceso:
    pid: int
    ppid: int
    nombre: str
    linea: str | None = None


if DISPONIBLE:
    import ctypes
    import ctypes.wintypes as wt

    class _Entrada(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
                    ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    class _CadenaUnicode(ctypes.Structure):  # UNICODE_STRING
        _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT), ("Buffer", ctypes.c_void_p)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")
    _k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    _k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_Entrada)]
    _k32.Process32FirstW.restype = wt.BOOL
    _k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_Entrada)]
    _k32.Process32NextW.restype = wt.BOOL
    _k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _k32.OpenProcess.restype = wt.HANDLE
    _k32.CloseHandle.argtypes = [wt.HANDLE]
    _k32.CloseHandle.restype = wt.BOOL
    _ntdll.NtQueryInformationProcess.argtypes = [wt.HANDLE, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                                 ctypes.POINTER(ctypes.c_ulong)]
    _ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    _INVALIDO = ctypes.c_void_p(-1).value
    # STATUS_INFO_LENGTH_MISMATCH, STATUS_BUFFER_OVERFLOW y STATUS_BUFFER_TOO_SMALL: el búfer se queda corto.
    _CORTO = (0xC0000004, 0x80000005, 0xC0000023)


def listar_procesos() -> list[Proceso]:
    """Todos los procesos, sin líneas de comandos (rápido): una sola instantánea del sistema."""
    if not DISPONIBLE:
        raise OSError("la lista de procesos solo está disponible en Windows")
    instantanea = _k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if not instantanea or instantanea == _INVALIDO:
        raise ctypes.WinError(ctypes.get_last_error())
    res: list[Proceso] = []
    try:
        e = _Entrada()
        e.dwSize = ctypes.sizeof(_Entrada)
        ok = _k32.Process32FirstW(instantanea, ctypes.byref(e))
        while ok and len(res) < MAX_PROCESOS:
            res.append(Proceso(int(e.th32ProcessID), int(e.th32ParentProcessID), e.szExeFile))
            ok = _k32.Process32NextW(instantanea, ctypes.byref(e))
    finally:
        _k32.CloseHandle(instantanea)
    return res


def linea_comandos(pid: int) -> str | None:
    """Línea de comandos del proceso `pid`, o None si no se puede leer."""
    if not DISPONIBLE or not isinstance(pid, int) or isinstance(pid, bool) or not 4 < pid <= 0xFFFFFFFF:
        return None  # 0 y 4: proceso inactivo y System
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        tam = ctypes.c_ulong(0)
        buf = ctypes.create_string_buffer(2048)
        for _ in range(3):
            estado = _ntdll.NtQueryInformationProcess(h, 60, buf, len(buf), ctypes.byref(tam))  # 60: línea de comandos
            if estado == 0:
                break
            if (estado & 0xFFFFFFFF) in _CORTO and len(buf) < tam.value <= MAX_LINEA_BYTES:
                buf = ctypes.create_string_buffer(tam.value)
                continue
            return None
        else:
            return None
        cadena = _CadenaUnicode.from_buffer(buf)
        if not cadena.Buffer or not cadena.Length:
            return ""
        base = ctypes.addressof(buf)
        if not base <= cadena.Buffer <= cadena.Buffer + cadena.Length <= base + len(buf):
            return None  # el texto siempre va dentro del propio búfer
        return ctypes.wstring_at(cadena.Buffer, cadena.Length // 2)
    finally:
        _k32.CloseHandle(h)


def system32() -> Path:
    """Carpeta System32 de Windows (según %SystemRoot%)."""
    raiz = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    return Path(raiz) / "System32"


def env_limpio() -> dict[str, str]:
    """Entorno mínimo para lanzar herramientas del sistema: sin el PATH del usuario ni otras variables."""
    env = {"PATH": str(system32())}
    for clave in ("SystemRoot", "SystemDrive", "windir", "TEMP", "TMP", "ProgramData", "ProgramFiles"):
        valor = os.environ.get(clave)
        if valor:
            env[clave] = valor
    return env
