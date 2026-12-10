"""
AI Investment Agent - Calendarios bursátiles (solo lectura, sin red).

Distingue días calendario de SESIONES de negociación para verificar la
continuidad de los datos sin confundir un festivo con un dato faltante.

Dependencia: exchange_calendars (calendarios de bolsas mantenidos por la
comunidad; funciona sin conexión). Si no está instalada, el programa sigue
funcionando y la continuidad queda marcada como NO verificada.

Asignación de calendarios para el universo documentado del proyecto
(49 instrumentos, símbolos con la convención de Yahoo Finance):
  - EE. UU. (acciones, ETF, ^GSPC, ^IXIC, ^DJI, ^RUT)  -> XNYS
  - Europa: .DE/^GDAXI -> XETR, .PA/^FCHI -> XPAR, .L/^FTSE -> XLON,
    .AS -> XAMS, .CO -> XCSE, ^IBEX -> XMAD
  - Asia: .T/^N225 -> XTKS, .HK/^HSI -> XHKG, .SS -> XSHG, .KS/^KS11 -> XKRX,
    .TW -> XTAI
  - Cripto (-USD) -> 24/7
  - SIN calendario verificable (se informan como NO verificados):
    divisas (=X, p. ej. CLP=X), futuros (=F), ^STOXX50E (índice STOXX/Eurex,
    calendario no confirmado), ^NSEI (la biblioteca no incluye la NSE) y
    cualquier símbolo no reconocido.
Chile (XSGO) y otras bolsas latinoamericanas quedan disponibles por sufijo
(.SN, .SA, .MX, .BA, .LM, .CL) aunque el universo actual no tenga acciones
de esas bolsas.
"""

from __future__ import annotations

import pandas as pd

LIBRARY = "exchange_calendars"

# Símbolos exactos (índices y casos especiales)
_SYMBOLS = {
    "^GSPC": "XNYS", "^IXIC": "XNYS", "^DJI": "XNYS", "^RUT": "XNYS",
    "^GDAXI": "XETR", "^FTSE": "XLON", "^FCHI": "XPAR", "^IBEX": "XMAD",
    "^N225": "XTKS", "^HSI": "XHKG", "^KS11": "XKRX",
    "^IPSA": "XSGO", "^BVSP": "BVMF", "^MXX": "XMEX",
}
# Sin calendario verificable: motivo explícito
_UNVERIFIED = {
    "^STOXX50E": "índice STOXX/Eurex: calendario no confirmado en la biblioteca",
    "^NSEI": "la biblioteca no incluye el calendario de la NSE (India)",
}
# Sufijos de Yahoo Finance
_SUFFIXES = {
    ".T": "XTKS", ".HK": "XHKG", ".SS": "XSHG", ".KS": "XKRX", ".TW": "XTAI",
    ".AS": "XAMS", ".DE": "XETR", ".PA": "XPAR", ".L": "XLON", ".CO": "XCSE",
    ".MC": "XMAD", ".MI": "XMIL", ".SW": "XSWX",
    ".SN": "XSGO", ".SA": "BVMF", ".MX": "XMEX", ".BA": "XBUE", ".LM": "XLIM", ".CL": "XBOG",
    ".TO": "XTSE", ".AX": "XASX",
}

_CACHE = {}


def calendar_code_for(symbol):
    """
    Devuelve (código_de_calendario | None, explicación).
    No inventa calendarios: si el símbolo no se reconoce, devuelve None con el motivo.
    """
    if not isinstance(symbol, str) or not symbol.strip():
        return None, "símbolo no disponible"
    s = symbol.strip().upper()
    if s in _UNVERIFIED:
        return None, _UNVERIFIED[s]
    if s in _SYMBOLS:
        return _SYMBOLS[s], f"índice asignado a {_SYMBOLS[s]}"
    if s.endswith("=X"):
        return None, "divisa: no cotiza en una bolsa con calendario de sesiones"
    if s.endswith("=F"):
        return None, "futuro: calendario del contrato no confirmado"
    if s.endswith("-USD"):
        return "24/7", "criptoactivo: cotiza todos los días"
    for suffix, code in _SUFFIXES.items():
        if s.endswith(suffix):
            return code, f"sufijo {suffix} -> {code}"
    if s.startswith("^"):
        return None, "índice sin calendario asignado"
    if s.replace("-", "").replace(".", "").isalnum() and "." not in s:
        return "XNYS", "acción/ETF de EE. UU. -> XNYS"
    return None, "símbolo no reconocido"


def library_version():
    """Versión instalada de exchange_calendars, o None si no está instalada."""
    try:
        import exchange_calendars
    except ImportError:
        return None
    return getattr(exchange_calendars, "__version__", "desconocida")


def get_calendar(code):
    """Calendario de exchange_calendars (con caché) o None si no hay biblioteca o código."""
    if not code:
        return None
    if code in _CACHE:
        return _CACHE[code]
    try:
        import exchange_calendars
        cal = exchange_calendars.get_calendar(code)
    except Exception:          # biblioteca ausente o código no soportado: se informa como no verificado
        cal = None
    _CACHE[code] = cal
    return cal


def sessions_between(cal, start, end):
    """
    Sesiones del calendario entre start y end (ambos incluidos), como DatetimeIndex normalizado
    sin zona horaria. Devuelve None si el rango queda fuera del calendario.
    """
    try:
        start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
        if start < cal.first_session or end > cal.last_session:
            return None
        sessions = cal.sessions_in_range(start, end)
    except Exception:
        return None
    index = pd.DatetimeIndex(sessions)
    return index.tz_localize(None) if index.tz is not None else index
