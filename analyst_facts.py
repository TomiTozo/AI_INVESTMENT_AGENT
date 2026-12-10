"""
AI Investment Agent - Hechos deterministas para el analista IA.

Este módulo NO usa red, NO usa IA y NO lee Supabase: recibe un historial
(DataFrame ya cargado) y calcula hechos numéricos verificables. La
interpretación corresponde al modelo de lenguaje (src/ai_analyst.py).

Entrada esperada (la entrega src/dashboard_data.load_history):
    columnas price_date, close (obligatorias) y, si existen, open, high,
    low, volume, rsi14, sma20, sma50, return_daily_pct,
    return_monthly_pct, trend.

Fuente de verdad: los indicadores (RSI14, SMA20, SMA50) y las variaciones
almacenadas por la ingesta. Este módulo NO los reemplaza: los VERIFICA contra
los cierres almacenados (src/indicators.py) e informa si coinciden.
Continuidad y frescura se miden en SESIONES con el calendario de la bolsa del
instrumento (src/market_calendar.py); sin calendario se usan días corridos y
se declara como no verificado.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from src.indicators import RSI_PERIOD, rsi_wilder, sma
from src.market_calendar import LIBRARY, calendar_code_for, get_calendar, library_version, sessions_between

FACTS_VERSION = "2.0"

STALE_DAYS = 4               # rezago (días corridos) a partir del cual el dato se considera desactualizado
MAX_GAP_DAYS = 4             # más días corridos que esto entre dos registros = posible sesión ausente
MIN_RECORDS_WARNING = 60     # historial menor a esto genera advertencia
RSI_OVERBOUGHT = 70.0        # umbral convencional de sobrecompra
RSI_OVERSOLD = 30.0          # umbral convencional de sobreventa
RSI_MIDLINE = 50.0
CONSISTENCY_TOLERANCE_PP = 0.1   # tolerancia (puntos porcentuales) entre variaciones almacenadas y recalculadas
SMA_RANGE_TOLERANCE = 0.01   # una SMA debe quedar entre el mínimo y el máximo de sus cierres (±1 %)
FUTURE_TOLERANCE_DAYS = 1    # bolsas de Asia/Oceanía van hasta ~1 día adelantadas respecto de Chile
STALE_SESSIONS = 2           # con calendario: sesiones sin dato (sin contar hoy) a partir de las cuales está desactualizado
SMA_TOLERANCE_ABS = 0.01     # verificación de SMA: diferencia admitida (redondeo a 2 decimales)
SMA_TOLERANCE_REL = 0.0005   # ... o 0,05 % del valor, lo que sea mayor
RSI_TOLERANCE_POINTS = 0.5   # verificación del RSI14 de Wilder (puntos)
RSI_MIN_CLOSES = 60          # cierres continuos mínimos para que el RSI de Wilder converja (diferencia < 0,1 punto)

_NUMERIC_COLUMNS = [
    "open", "high", "low", "close", "volume", "rsi14", "sma20", "sma50",
    "return_daily_pct", "return_monthly_pct",
]

STATIC_LIMITATIONS = [
    "No hay datos de volumen analizados, fundamentales, noticias ni contexto macroeconómico.",
    "Máximos y mínimos corresponden a precios de cierre del período disponible; "
    "no son soportes ni resistencias confirmados.",
    "El RSI14 y las SMA que se informan son los valores ALMACENADOS por la ingesta. El programa los recalcula "
    "solo para verificarlos (SMA = media simple; RSI14 = Wilder) y no los reemplaza; pueden diferir de otras "
    "plataformas. Los precios pueden no estar ajustados por dividendos o divisiones (no se informa en los datos).",
]


class FactsError(Exception):
    """Datos insuficientes o con formato inválido para calcular hechos."""


# ------------------------------------------------------------------ utilidades
def _isnum(value):
    return value is not None and not pd.isna(value)


def _num(value):
    return float(value) if _isnum(value) else None


def _fmt(value, decimals=2, suffix="", signed=False):
    if not _isnum(value):
        return "n/d"
    spec = ("+" if signed else "") + f",.{decimals}f"
    return format(float(value), spec) + suffix


def _fmt_date(value):
    return "n/d" if value is None or pd.isna(value) else pd.Timestamp(value).strftime("%Y-%m-%d")


def _days(n):
    return f"{n} {'día' if abs(n) == 1 else 'días'}"


def _sign(value):
    if value > 1e-12:
        return 1
    if value < -1e-12:
        return -1
    return 0


def _yes_no(value):
    return "n/d" if value is None else ("Sí" if value else "No")


def _field(instrument, key):
    """
    Campo descriptivo del instrumento como texto; 'n/d' si no existe, está vacío, es NaN o no es un valor
    simple (listas, diccionarios…). No supone el esquema de la tabla instruments.
    """
    try:
        value = instrument.get(key)
    except Exception:            # instrumento None, sin .get o con .get defectuoso
        return "n/d"
    if value is None or not pd.api.types.is_scalar(value):
        return "n/d"
    try:
        if pd.isna(value):
            return "n/d"
    except (TypeError, ValueError):
        return "n/d"
    text = str(value).strip()
    return text if text else "n/d"


def _to_dates(series):
    """
    Convierte price_date a fecha (sin hora ni zona horaria) conservando el día almacenado.
    Acepta fechas, Timestamps (con o sin zona) y textos ISO ('2026-12-09', '2026-12-09T00:00:00+00:00').
    Lo que no se pueda interpretar queda como NaT (y se informa como registro descartado).
    """
    if pd.api.types.is_datetime64_any_dtype(series):
        out = series
        if getattr(out.dt, "tz", None) is not None:
            out = out.dt.tz_localize(None)  # conserva la hora local almacenada, no convierte a UTC
    else:
        text = series.astype("string").str.strip().str.slice(0, 10)
        out = pd.to_datetime(text, errors="coerce", format="%Y-%m-%d")
    return out.dt.normalize()


def trend_by_rule(close, sma20, sma50):
    """Regla declarada en el contexto: Alcista si cierre>SMA20>SMA50; Bajista si cierre<SMA20<SMA50; si no, Lateral."""
    if close is None or sma20 is None or sma50 is None:
        return None
    if close > sma20 > sma50:
        return "Alcista"
    if close < sma20 < sma50:
        return "Bajista"
    return "Lateral"


def rsi_zone(rsi):
    """Zona del RSI según umbrales convencionales (30 y 70)."""
    if not _isnum(rsi):
        return None
    if rsi >= RSI_OVERBOUGHT:
        return "Sobrecompra"
    if rsi <= RSI_OVERSOLD:
        return "Sobreventa"
    return "Neutra"


# --------------------------------------------------------------------- cálculo
def compute_facts(instrument, history, today=None, stale_days=STALE_DAYS):
    """
    Calcula los hechos de un instrumento.

    instrument: dict o Series con symbol, name, region, asset_type, sector.
    history:    DataFrame (ver encabezado del módulo).
    Devuelve un diccionario serializable; no modifica `history`.
    """
    # Siempre una fecha de calendario (acepta date, datetime o Timestamp).
    today = pd.Timestamp(today if today is not None else date.today()).date()

    if history is None or not hasattr(history, "columns"):
        raise FactsError("El historial no es una tabla válida.")
    missing = [c for c in ("price_date", "close") if c not in history.columns]
    if missing:
        raise FactsError(f"Faltan columnas obligatorias: {', '.join(missing)}")

    df = history.copy()
    warnings = []
    for col in _NUMERIC_COLUMNS:
        if col not in df.columns:
            df[col] = float("nan")
            continue
        values = pd.to_numeric(df[col], errors="coerce")
        infinite = values.isin([float("inf"), float("-inf")])
        if infinite.any() and col != "close":   # los cierres no finitos se informan como registros descartados
            warnings.append(f"La columna {col} tiene {int(infinite.sum())} valores infinitos; se tratan como sin dato.")
        df[col] = values.mask(infinite)
    if "trend" not in df.columns:
        df["trend"] = None
    df["price_date"] = _to_dates(df["price_date"])

    # Registros sin fecha interpretable: no se inventa su fecha. Si el historial llegó ordenado por fecha,
    # su posición indica entre qué fechas estaban y ese tramo deja de considerarse continuo; si no llegó
    # ordenado, ninguna continuidad puede verificarse.
    raw_count = len(df)
    undated_spans = []            # (fecha anterior, fecha siguiente) que rodean a cada registro sin fecha
    continuity_unverifiable = False
    undated = df["price_date"].isna().to_numpy()
    if undated.any():
        dated = df["price_date"].dropna()
        ordered = dated.is_monotonic_increasing or dated.is_monotonic_decreasing
        positions = list(range(raw_count))
        dated_pos = [i for i in positions if not undated[i]]
        dates_in_order = df["price_date"].tolist()
        newest_edge = False
        for i in positions:
            if not undated[i]:
                continue
            before = [j for j in dated_pos if j < i]
            after = [j for j in dated_pos if j > i]
            if before and after:
                a, b = dates_in_order[before[-1]], dates_in_order[after[0]]
                undated_spans.append((min(a, b), max(a, b)))
            elif dated_pos and ((not after and dated.is_monotonic_increasing)
                                or (not before and dated.is_monotonic_decreasing)):
                newest_edge = True
        if not ordered:
            continuity_unverifiable = True
        msg = (f"Se descartaron {int(undated.sum())} registros sin fecha interpretable. ")
        if continuity_unverifiable:
            msg += ("El historial no llegó ordenado por fecha, por lo que no se puede saber dónde estaban: "
                    "ninguna secuencia de sesiones se considera verificada.")
        else:
            msg += "Los tramos donde estaban no se consideran continuos."
            if newest_edge:
                msg += " Uno podría ser posterior al último dato válido: la frescura y la última sesión podrían no reflejarlo."
        warnings.append(msg)
    df = df.dropna(subset=["price_date"])

    # Cierres inválidos: sin dato, no finitos o menores o iguales a cero.
    invalid = df["close"].isna() | (df["close"] <= 0)
    if invalid.any():
        bad = df[invalid]
        non_positive = int((bad["close"] <= 0).sum())
        missing_close = int(bad["close"].isna().sum())
        parts = []
        if missing_close:
            parts.append(f"{missing_close} sin cierre o con cierre no finito")
        if non_positive:
            parts.append(f"{non_positive} con cierres menores o iguales a cero")
        fechas = ", ".join(_fmt_date(d) for d in bad["price_date"].sort_values().head(5))
        warnings.append(
            f"Se descartaron {len(bad)} registros ({'; '.join(parts)}; p. ej. {fechas}). "
            "Las variaciones que cruzan esas fechas no se presentan como sesiones consecutivas."
        )
    valid_dates = set(df.loc[~invalid, "price_date"])
    # Fechas cuyo único registro era inválido: rompen la continuidad de la secuencia.
    removed_dates = pd.DatetimeIndex(sorted(set(df.loc[invalid, "price_date"]) - valid_dates))
    df = df[~invalid]

    # Orden estable: ante fechas duplicadas se conserva el último registro recibido.
    df = df.sort_values("price_date", kind="stable")
    duplicated = df["price_date"].duplicated(keep=False)
    if duplicated.any():
        dups = df[duplicated]
        conflicting = dups.groupby("price_date")["close"].nunique()
        conflicting = conflicting[conflicting > 1]
        msg = f"Hay {dups['price_date'].nunique()} fechas duplicadas; se usó el último registro de cada una."
        if not conflicting.empty:
            msg += (f" En {len(conflicting)} de ellas los cierres difieren "
                    f"(p. ej. {_fmt_date(conflicting.index[0])}).")
        warnings.append(msg)
    df = df.drop_duplicates("price_date", keep="last").reset_index(drop=True)
    if df.empty:
        raise FactsError("No hay precios de cierre válidos.")

    # ---- indicadores fuera de rango: se descartan (quedan como sin dato) y se informa
    rsi_out = df["rsi14"].notna() & ~df["rsi14"].between(0, 100)
    if rsi_out.any():
        warnings.append(
            f"Se descartaron {int(rsi_out.sum())} valores de RSI14 fuera del rango 0-100 "
            f"(p. ej. {_fmt(df.loc[rsi_out, 'rsi14'].iloc[-1], 1)} el {_fmt_date(df.loc[rsi_out, 'price_date'].iloc[-1])})."
        )
        df["rsi14"] = df["rsi14"].mask(rsi_out)
    for col in ("sma20", "sma50"):
        sma_bad = df[col].notna() & (df[col] <= 0)
        if sma_bad.any():
            warnings.append(f"Se descartaron {int(sma_bad.sum())} valores de {col.upper()} menores o iguales a cero.")
            df[col] = df[col].mask(sma_bad)

    close = df["close"]
    n = len(df)

    pct = (close.pct_change() * 100).replace([float("inf"), float("-inf")], float("nan"))
    dates = df["price_date"]

    # ---- calendario de sesiones de la bolsa del instrumento
    symbol = _field(instrument, "symbol")
    cal_code, cal_reason = calendar_code_for(None if symbol == "n/d" else symbol)
    cal = get_calendar(cal_code)
    sessions = sessions_between(cal, dates.iloc[0], dates.iloc[-1]) if cal is not None else None
    if cal_code and cal is None:
        cal_reason = (f"la biblioteca {LIBRARY} no está instalada" if library_version() is None
                      else f"calendario {cal_code} no disponible en {LIBRARY}")
    elif cal is not None and sessions is None:
        cal_reason = f"las fechas quedan fuera del rango del calendario {cal_code}"
    calendar = {
        "code": cal_code if sessions is not None else None,
        "verified": sessions is not None,
        "reason": cal_reason,
        "library": LIBRARY,
        "library_version": library_version(),
    }
    if sessions is None:
        warnings.append(
            f"Continuidad y frescura NO verificadas con calendario bursátil ({cal_reason}); se usan días "
            f"corridos (huecos de más de {MAX_GAP_DAYS} días)."
        )
    else:
        off_calendar = dates[~dates.isin(sessions)]
        if not off_calendar.empty:
            warnings.append(
                f"{len(off_calendar)} registros tienen fecha sin sesión según el calendario {cal_code} "
                f"(p. ej. {_fmt_date(off_calendar.iloc[0])}); se conservan, pero conviene revisar la ingesta."
            )

    # ---- continuidad entre registros consecutivos
    gap_days = [None] + [int((dates.iloc[i] - dates.iloc[i - 1]).days) for i in range(1, n)]
    breaks = [None]
    for i in range(1, n):
        prev, cur = dates.iloc[i - 1], dates.iloc[i]
        removed_between = removed_dates.searchsorted(cur, "left") - removed_dates.searchsorted(prev, "right")
        missing_sessions = (int(sessions.searchsorted(cur, "left") - sessions.searchsorted(prev, "right"))
                            if sessions is not None else None)
        if continuity_unverifiable:
            breaks.append("hay registros sin fecha que no pueden ubicarse")
        elif removed_between > 0:
            breaks.append("registro inválido descartado")
        elif any(prev <= a and cur >= b for a, b in undated_spans):
            breaks.append("registro sin fecha interpretable en este tramo")
        elif missing_sessions:
            first_missing = sessions[sessions.searchsorted(prev, "right")]
            breaks.append(f"{'falta 1 sesión' if missing_sessions == 1 else f'faltan {missing_sessions} sesiones'} según el "
                          f"calendario {cal_code} (p. ej. {_fmt_date(first_missing)})")
        elif sessions is None and gap_days[i] > MAX_GAP_DAYS:
            breaks.append(f"{gap_days[i]} días corridos sin registros (sin calendario bursátil no se sabe si "
                          "fue feriado)")
        else:
            breaks.append("")
    continuous = [None] + [breaks[i] == "" for i in range(1, n)]
    n_breaks = sum(1 for c in continuous[1:] if c is False)
    if n_breaks:
        last_break = max(i for i in range(1, n) if continuous[i] is False)
        warnings.append(
            f"Hay {n_breaks} intervalos no continuos entre registros; no se cuentan como sesiones consecutivas. "
            f"Último: hasta el {_fmt_date(dates.iloc[last_break])} ({breaks[last_break]})."
        )

    last = df.iloc[-1]
    last_date = last["price_date"].normalize()
    age_days = (pd.Timestamp(today) - last_date).days
    # Un dato fechado 1 día después de la fecha local puede deberse a la zona horaria de la bolsa (p. ej. Tokio
    # respecto de Chile): no es «futuro». Más de 1 día sí lo es.
    future = age_days < -FUTURE_TOLERANCE_DAYS
    if -FUTURE_TOLERANCE_DAYS <= age_days < 0:
        warnings.append("El último dato tiene fecha posterior a la fecha local de consulta, dentro de la diferencia "
                        "horaria admitida (1 día); se considera al día.")
    # Sesiones sin dato: sesiones posteriores al último dato y ANTERIORES a hoy (la de hoy puede no haber cerrado)
    sessions_missed = None
    if sessions is not None and not future and age_days >= 0:
        upto_today = sessions_between(cal, last_date, pd.Timestamp(today))
        if upto_today is not None:
            sessions_missed = int(((upto_today > last_date) & (upto_today < pd.Timestamp(today))).sum())
    if age_days < 0 and not future:
        sessions_missed = 0 if sessions is not None else None
    stale = (sessions_missed >= STALE_SESSIONS) if sessions_missed is not None else age_days > stale_days
    if future:
        warnings.append("La fecha del último dato es posterior a la fecha de consulta "
                        "(revisar los datos o la fecha del equipo).")
    if stale:
        if sessions_missed is not None:
            warnings.append(
                f"Datos desactualizados: faltan {sessions_missed} sesiones de {cal_code} desde el último dato "
                f"(umbral: {STALE_SESSIONS})."
            )
        else:
            warnings.append(
                f"Datos desactualizados: el último precio tiene {_days(age_days)} de antigüedad "
                f"(umbral: {stale_days})."
            )
    if n < MIN_RECORDS_WARNING:
        warnings.append(f"Historial corto: solo {n} registros disponibles.")

    # ---- variaciones por ventana (entre registros; se indica si la ventana es continua)
    def window_return(periods):
        if n <= periods:
            return None
        base = df.iloc[-1 - periods]
        return {
            "periods": periods,
            "value": (last["close"] / base["close"] - 1) * 100,
            "base_date": base["price_date"],
            "base_close": float(base["close"]),
            "last_close": float(last["close"]),
            "continuous": all(continuous[n - periods:]),
        }

    ret_5 = window_return(5)
    ret_21 = window_return(21)

    # ---- secuencia reciente: solo variaciones continuas, desde el final hacia atrás
    tail_signs = []
    for i in range(n - 1, 0, -1):
        if not continuous[i] or pd.isna(pct.iloc[i]):
            break
        tail_signs.append(_sign(pct.iloc[i]))
    tail_signs.reverse()
    streak = None
    if tail_signs:
        direction = tail_signs[-1]
        length = 0
        for s in reversed(tail_signs):
            if s != direction:
                break
            length += 1
        streak = {
            "direction": {1: "al alza", -1: "a la baja", 0: "sin cambio"}[direction],
            "length": length,
        }

    def count_window(size):
        sub = tail_signs[-size:]
        return {"sessions": len(sub), "up": sub.count(1), "down": sub.count(-1), "flat": sub.count(0)}

    recent_rows = [
        {
            "date": row["price_date"],
            "close": float(row["close"]),
            "change_pct": _num(pct.iloc[i]),
            "continuous": continuous[i],
            "gap_days": gap_days[i],
            "break_reason": breaks[i] or None,
        }
        for i, row in df.tail(10).iterrows()
    ]

    # ---- medias móviles y tendencia
    sma20, sma50 = _num(last["sma20"]), _num(last["sma50"])
    price = float(last["close"])
    dist20 = (price / sma20 - 1) * 100 if sma20 else None
    dist50 = (price / sma50 - 1) * 100 if sma50 else None
    sma_gap = (sma20 / sma50 - 1) * 100 if sma20 and sma50 else None
    # ---- verificación de indicadores almacenados contra los cierres almacenados
    tail_continuous = 0               # cambios continuos consecutivos al final de la serie
    for i in range(n - 1, 0, -1):
        if not continuous[i]:
            break
        tail_continuous += 1
    indicator_checks = {}
    for label, value, period in (("SMA20", sma20, 20), ("SMA50", sma50, 50)):
        check = {"stored": value, "recalculated": None, "status": "SIN DATO", "reason": "no hay valor almacenado"}
        if value is not None:
            if n >= period and tail_continuous >= period - 1:
                recalculated = sma(close.tail(period).tolist(), period)
                tolerance = max(SMA_TOLERANCE_ABS, SMA_TOLERANCE_REL * abs(recalculated))
                ok = abs(value - recalculated) <= tolerance
                check.update(recalculated=recalculated, status="VERIFICADO" if ok else "DIFIERE",
                             reason=f"media simple de los últimos {period} cierres almacenados")
                if not ok:
                    warnings.append(
                        f"La {label} almacenada ({_fmt(value)}) difiere de la media de sus últimos {period} cierres "
                        f"almacenados ({_fmt(recalculated)}); pudo calcularse con otros datos (p. ej. precios "
                        "ajustados). Se informa el valor almacenado, sin corregir."
                    )
            else:
                check.update(status="NO VERIFICABLE",
                             reason=f"se necesitan {period} cierres continuos al final de la serie")
                # Respaldo: una media de N cierres está entre su mínimo y su máximo
                if n >= period:
                    lo, hi = float(close.tail(period).min()), float(close.tail(period).max())
                    if not lo * (1 - SMA_RANGE_TOLERANCE) <= value <= hi * (1 + SMA_RANGE_TOLERANCE):
                        warnings.append(
                            f"La {label} almacenada ({_fmt(value)}) está fuera del rango de los últimos {period} "
                            f"cierres almacenados ({_fmt(lo)} a {_fmt(hi)}); puede haberse calculado con otros "
                            "datos. Se muestra sin corregir."
                        )
        indicator_checks[label] = check
    trend = last["trend"] if isinstance(last["trend"], str) else None
    trend_rule = trend_by_rule(price, sma20, sma50)
    trend_known = trend.strip().capitalize() if trend and trend.strip().capitalize() in ("Alcista", "Bajista", "Lateral") else None
    trend_conflict = bool(trend_known and trend_rule and trend_known != trend_rule)
    if trend_conflict:
        trend_status = "CONFLICTO"
    elif trend_known and trend_rule:
        trend_status = "COHERENTE"
    elif trend_known:
        trend_status = "SOLO_ALMACENADA"       # sin SMA para comprobarla con la regla
    elif trend_rule:
        trend_status = "SOLO_CALCULADA"
    else:
        trend_status = "NO_DISPONIBLE"
    if trend and trend_rule:
        stored = trend.strip().capitalize()
        if stored in ("Alcista", "Bajista", "Lateral") and stored != trend_rule:
            warnings.append(
                f"La tendencia almacenada ({trend}) no coincide con la regla declarada aplicada al último "
                f"cierre y a las SMA almacenadas ({trend_rule})."
            )

    # ---- RSI
    rsi = _num(last["rsi14"])
    rsi_valid = df.loc[df["rsi14"].notna(), ["price_date", "rsi14"]]
    rsi_info = None
    if not rsi_valid.empty:
        recent = rsi_valid.tail(5)
        i_min, i_max = rsi_valid["rsi14"].idxmin(), rsi_valid["rsi14"].idxmax()
        rsi_info = {
            "valid_values": len(rsi_valid),
            "recent": [(r["price_date"], float(r["rsi14"])) for _, r in recent.iterrows()],
            "change_points": (
                float(recent["rsi14"].iloc[-1] - recent["rsi14"].iloc[0]) if len(recent) >= 2 else None
            ),
            "change_from": recent["price_date"].iloc[0] if len(recent) >= 2 else None,
            "change_to": recent["price_date"].iloc[-1] if len(recent) >= 2 else None,
            "min": float(rsi_valid.loc[i_min, "rsi14"]),
            "min_date": rsi_valid.loc[i_min, "price_date"],
            "max": float(rsi_valid.loc[i_max, "rsi14"]),
            "max_date": rsi_valid.loc[i_max, "price_date"],
            "sessions_oversold": int((rsi_valid["rsi14"] <= RSI_OVERSOLD).sum()),
            "sessions_overbought": int((rsi_valid["rsi14"] >= RSI_OVERBOUGHT).sum()),
        }
    rsi_check = {"stored": rsi, "recalculated": None, "status": "SIN DATO", "reason": "no hay valor almacenado"}
    if rsi is not None:
        if tail_continuous + 1 >= RSI_MIN_CLOSES:
            recalculated = rsi_wilder(close.tail(tail_continuous + 1).tolist(), RSI_PERIOD)
            ok = abs(rsi - recalculated) <= RSI_TOLERANCE_POINTS
            rsi_check.update(recalculated=recalculated, status="VERIFICADO" if ok else "DIFIERE",
                             reason=f"RSI de Wilder con los últimos {tail_continuous + 1} cierres continuos")
            if not ok:
                warnings.append(
                    f"El RSI14 almacenado ({_fmt(rsi, 1)}) difiere del RSI14 de Wilder recalculado con los cierres "
                    f"almacenados ({_fmt(recalculated, 1)}); la fórmula de la ingesta no está confirmada. Se informa "
                    "el valor almacenado, sin corregir."
                )
        else:
            rsi_check.update(status="NO VERIFICABLE",
                             reason=f"se necesitan {RSI_MIN_CLOSES} cierres continuos al final de la serie")
    indicator_checks["RSI14"] = rsi_check
    zone = rsi_zone(rsi)
    rsi_vs_mid = None
    if rsi is not None:
        rsi_vs_mid = "Sobre 50" if rsi > RSI_MIDLINE else ("Bajo 50" if rsi < RSI_MIDLINE else "En 50")

    if rsi is None or sma20 is None or sma50 is None:
        warnings.append("Faltan indicadores (RSI14, SMA20 o SMA50) en la última fecha de precio.")
    if rsi is None and rsi_info is not None:
        warnings.append(
            "El RSI14 no está disponible en la última fecha de precio; "
            f"último valor disponible: {_fmt_date(rsi_info['recent'][-1][0])}."
        )

    # ---- rango del historial disponible (solo cierres)
    i_max, i_min = close.idxmax(), close.idxmin()
    max_close, min_close = float(close.loc[i_max]), float(close.loc[i_min])
    span_days = int((last_date - df["price_date"].iloc[0].normalize()).days)
    window = {
        "records": n,
        "first_date": df["price_date"].iloc[0],
        "last_date": last_date,
        "span_days": span_days,
        "span_months": round(span_days / 30.44),
        "breaks": n_breaks,
        "change_total_pct": (
            (price / float(close.iloc[0]) - 1) * 100 if close.iloc[0] > 0 and n > 1 else None
        ),
        "max_close": max_close,
        "max_date": df["price_date"].loc[i_max],
        "max_days_ago": (last_date - df["price_date"].loc[i_max].normalize()).days,
        "dist_from_max_pct": (price / max_close - 1) * 100 if max_close > 0 else None,
        "min_close": min_close,
        "min_date": df["price_date"].loc[i_min],
        "min_days_ago": (last_date - df["price_date"].loc[i_min].normalize()).days,
        "dist_from_min_pct": (price / min_close - 1) * 100 if min_close > 0 else None,
    }

    # ---- retornos de MES CALENDARIO (solo con calendario: hay que confirmar el último día hábil del mes)
    def month_end_record(year, month):
        """Último registro del mes y si coincide con la última sesión del mes según el calendario."""
        in_month = df[(dates.dt.year == year) & (dates.dt.month == month)]
        if in_month.empty:
            return None, "no hay registros de ese mes"
        record = in_month.iloc[-1]
        if sessions is None:
            return record, "sin calendario bursátil no se puede confirmar el último día hábil del mes"
        month_sessions = sessions[(sessions.year == year) & (sessions.month == month)]
        if month_sessions.empty or record["price_date"] != month_sessions[-1]:
            return record, (f"el último registro del mes ({_fmt_date(record['price_date'])}) no es la última "
                            "sesión del mes según el calendario")
        return record, None

    def span_continuous(start_date, end_date):
        idx = [i for i in range(1, n) if start_date < dates.iloc[i] <= end_date]
        return all(continuous[i] for i in idx)

    def prev_month(year, month):
        return (year - 1, 12) if month == 1 else (year, month - 1)

    def month_return(base_ym, end_record, end_label, label):
        base, reason = month_end_record(*base_ym)
        out = {"label": label, "value": None, "verifiable": False, "reason": reason,
               "base_date": None if base is None else base["price_date"], "end_date": end_label}
        if base is None or reason or end_record is None:
            out["reason"] = reason or "no hay registro final"
            return out
        if not span_continuous(base["price_date"], end_record["price_date"]):
            out["reason"] = "hay intervalos no continuos entre ambas fechas"
            return out
        out.update(value=(float(end_record["close"]) / float(base["close"]) - 1) * 100, verifiable=True, reason=None)
        return out

    ym = (last_date.year, last_date.month)
    p_ym = prev_month(*ym)
    current = (today.year, today.month) == ym
    mtd = month_return(p_ym, last, last_date,
                       f"{'mes en curso' if current else 'mes del último dato'} ({ym[0]}-{ym[1]:02d}, hasta {_fmt_date(last_date)})")
    p_end, p_reason = month_end_record(*p_ym)
    last_month = month_return(prev_month(*p_ym), None if p_reason else p_end,
                              None if p_end is None else p_end["price_date"],
                              f"último mes completo ({p_ym[0]}-{p_ym[1]:02d})")
    if p_reason and last_month["verifiable"] is False and last_month["reason"] == "no hay registro final":
        last_month["reason"] = p_reason
    month_returns = {"mtd": mtd, "last_month": last_month}

    # ---- coherencia entre variaciones almacenadas y recalculadas
    stored_daily, stored_monthly = _num(last["return_daily_pct"]), _num(last["return_monthly_pct"])
    last_continuous = n > 1 and continuous[-1] is True
    consistency = []
    unverifiable = []   # comparaciones omitidas porque no hay un recálculo verificable
    if stored_daily is not None and n > 1:
        if last_continuous:
            computed = _num(pct.iloc[-1])
            ok = bool(abs(stored_daily - computed) <= CONSISTENCY_TOLERANCE_PP)
            consistency.append({"label": "diaria", "stored": stored_daily, "computed": computed, "ok": ok,
                                "matches": ["variación de la última sesión"] if ok else []})
            if not ok:
                warnings.append(f"La variación diaria almacenada ({stored_daily:+.2f}%) difiere de la recalculada "
                                f"con los cierres almacenados ({computed:+.2f}%).")
        else:
            unverifiable.append({"label": "diaria", "stored": stored_daily, "reason": "el último cambio no es continuo"})
            warnings.append(f"La variación diaria almacenada ({stored_daily:+.2f}%) no se puede verificar: "
                            "el último cambio no es continuo.")
    # return_monthly_pct: su definición en la ingesta no se supone; se identifica comparándolo con los retornos
    # verificables (21 sesiones, mes en curso, último mes completo).
    monthly_matches = []
    if stored_monthly is not None:
        candidates = []
        if ret_21 and ret_21["continuous"]:
            candidates.append(("retorno de 21 sesiones", ret_21["value"]))
        for key, name in (("mtd", "retorno del mes en curso"), ("last_month", "retorno del último mes completo")):
            if month_returns[key]["verifiable"]:
                candidates.append((name, month_returns[key]["value"]))
        if not candidates:
            unverifiable.append({"label": "mensual (return_monthly_pct)", "stored": stored_monthly,
                                 "reason": "no hay ningún retorno verificable con el que compararla"})
            warnings.append(f"La variación almacenada como mensual ({stored_monthly:+.2f}%) no se puede verificar: "
                            "no hay ningún retorno verificable con el que compararla.")
        else:
            monthly_matches = [name for name, v in candidates if abs(stored_monthly - v) <= CONSISTENCY_TOLERANCE_PP]
            consistency.append({"label": "mensual (return_monthly_pct)", "stored": stored_monthly,
                                "computed": candidates[0][1], "ok": bool(monthly_matches), "matches": monthly_matches})
            if not monthly_matches:
                detail = "; ".join(f"{name} {v:+.2f}%" for name, v in candidates)
                warnings.append(f"La variación almacenada como mensual ({stored_monthly:+.2f}%) no coincide con "
                                f"ningún retorno verificable ({detail}); su definición no está confirmada.")

    # ---- condiciones objetivas
    def cond(key, label, value, kind):
        return {"key": key, "label": label, "value": value, "kind": kind}

    def gt(a, b):
        return None if a is None or b is None else bool(a > b)

    conditions = [
        cond("close_gt_sma20", "Cierre sobre SMA20", gt(price, sma20), "direccional"),
        cond("close_gt_sma50", "Cierre sobre SMA50", gt(price, sma50), "direccional"),
        cond("sma20_gt_sma50", "SMA20 sobre SMA50", gt(sma20, sma50), "direccional"),
        cond("rsi_gt_50", "RSI14 sobre 50", gt(rsi, RSI_MIDLINE), "direccional"),
        # Solo con ventanas continuas: una variación entre registros no continuos no son N sesiones verificadas.
        cond("ret5_pos", "Variación de 5 sesiones positiva",
             None if ret_5 is None or not ret_5["continuous"] else bool(ret_5["value"] > 0), "direccional"),
        cond("ret21_pos", "Variación de 21 sesiones positiva",
             None if ret_21 is None or not ret_21["continuous"] else bool(ret_21["value"] > 0), "direccional"),
        cond("last_up", "Última sesión al alza",
             None if not last_continuous or pd.isna(pct.iloc[-1]) else bool(pct.iloc[-1] > 1e-12),
             "direccional"),
        cond("rsi_overbought", f"RSI14 en sobrecompra (≥{RSI_OVERBOUGHT:.0f})",
             None if rsi is None else bool(rsi >= RSI_OVERBOUGHT), "contexto"),
        cond("rsi_oversold", f"RSI14 en sobreventa (≤{RSI_OVERSOLD:.0f})",
             None if rsi is None else bool(rsi <= RSI_OVERSOLD), "contexto"),
    ]

    return {
        "facts_version": FACTS_VERSION,
        "symbol": _field(instrument, "symbol"),
        "name": _field(instrument, "name"),
        "region": _field(instrument, "region"),
        "asset_type": _field(instrument, "asset_type"),
        "sector": _field(instrument, "sector"),
        "today": today,
        "last_date": last_date,
        "age_days": age_days,
        "stale_days": stale_days,
        "freshness": "Fecha futura" if future else ("Desactualizado" if stale else "Al día"),
        "close": price,
        "rsi14": rsi,
        "sma20": sma20,
        "sma50": sma50,
        "return_daily_pct": stored_daily,
        "return_monthly_pct": stored_monthly,
        "trend": trend,
        "trend_rule": trend_rule,
        "trend_conflict": trend_conflict,
        "trend_status": trend_status,
        "calendar": calendar,
        "sessions_missed": sessions_missed,
        "month_returns": month_returns,
        "indicator_checks": indicator_checks,
        "ret_5": ret_5,
        "ret_21": ret_21,
        "dist_sma20_pct": dist20,
        "dist_sma50_pct": dist50,
        "sma_gap_pct": sma_gap,
        "recent_rows": recent_rows,
        "streak": streak,
        "counts_5": count_window(5),
        "counts_10": count_window(10),
        "rsi_zone": zone,
        "rsi_vs_50": rsi_vs_mid,
        "rsi_info": rsi_info,
        "window": window,
        "consistency": consistency,
        "consistency_unverifiable": unverifiable,
        # ¿Los valores almacenados pueden confirmarse como variación de sesiones continuas?
        "stored_returns": {
            "daily": {"verifiable": last_continuous,
                      "reason": None if last_continuous else (
                          "el último cambio no es continuo" if n > 1 else "no hay cierre anterior")},
            # «verifiable»: coincide con al menos un retorno verificable; «matches» dice con cuál
            "monthly": {"verifiable": bool(monthly_matches), "matches": monthly_matches,
                        "reason": None if monthly_matches else (
                            "no coincide con ningún retorno verificable" if any(
                                c["label"].startswith("mensual") for c in consistency)
                            else "no hay ningún retorno verificable con el que compararla")},
        },
        "conditions": conditions,
        # Gancho para el futuro: cuando existan cálculos de soportes/resistencias
        # (con criterios explícitos), se cargan aquí como lista de dicts
        # {"type": "soporte"|"resistencia", "level": float, "method": str, "touches": int}.
        "levels": None,
        "warnings": warnings,
        "limitations": [_history_span_text(window), _calendar_limitation(calendar)] + list(STATIC_LIMITATIONS),
    }


# ------------------------------------------------------------------- formato
def _span_label(window):
    if window["span_days"] < 60:
        return f"{_days(window['span_days'])} de calendario"
    return f"unos {window['span_months']} meses de calendario"


def _calendar_limitation(calendar):
    if calendar.get("verified"):
        return (f"La continuidad se verifica con el calendario de sesiones {calendar['code']} "
                f"({calendar['library']} {calendar['library_version']}); un cierre extraordinario de la bolsa que la "
                "biblioteca no registre podría verse como sesión faltante.")
    return (f"La continuidad NO se verifica con un calendario bursátil ({calendar.get('reason')}): solo por registros "
            f"descartados y por huecos de más de {MAX_GAP_DAYS} días corridos; una sesión faltante dentro de ese "
            "margen no se detecta.")


def _history_span_text(window):
    return (f"El historial disponible tiene {window['records']} registros entre {_fmt_date(window['first_date'])} "
            f"y {_fmt_date(window['last_date'])} ({_span_label(window)}); no permite evaluar ciclos más largos.")


def render_context(facts):
    """Convierte los hechos en el texto que recibe el modelo."""
    f = facts
    w = f["window"]
    L = []
    add = L.append

    add(f"INSTRUMENTO: {f['symbol']} - {f['name']}")
    add(f"Región: {f['region']} | Tipo: {f['asset_type']} | Sector: {f['sector']}")
    add(f"Fecha de consulta: {f['today'].isoformat()}")
    add(f"Fecha del último dato almacenado: {_fmt_date(f['last_date'])} (antigüedad: {_days(f['age_days'])})")
    cal = f.get("calendar") or {}
    if cal.get("verified"):
        add(f"Calendario de sesiones: {cal['code']} ({cal['library']} {cal['library_version']}); continuidad y "
            "frescura medidas en SESIONES de esa bolsa (los festivos no son datos faltantes).")
    else:
        add(f"Calendario de sesiones: NO VERIFICADO ({cal.get('reason', 'n/d')}); continuidad y frescura medidas "
            f"en días corridos (más de {MAX_GAP_DAYS} días sin registros = hueco).")
    missed = f.get("sessions_missed")
    if f["freshness"] == "Al día":
        if missed is not None:
            add(f"Estado de frescura: AL DÍA (sesiones sin dato desde el último registro, sin contar hoy: {missed}; "
                f"umbral de desactualización: {STALE_SESSIONS}).")
        else:
            add(f"Estado de frescura: AL DÍA (umbral de desactualización: más de {_days(f['stale_days'])}). "
                "Un rezago de 1 a 3 días es normal por fines de semana y feriados.")
    elif f["freshness"] == "Fecha futura":
        add("Estado de frescura: FECHA FUTURA (el último dato es posterior a la fecha de consulta; "
            "los datos o la fecha del equipo deben revisarse).")
    elif missed is not None:
        add(f"Estado de frescura: DESACTUALIZADO (faltan {missed} sesiones sin dato; umbral: {STALE_SESSIONS}).")
    else:
        add(f"Estado de frescura: DESACTUALIZADO (supera el umbral de {_days(f['stale_days'])}).")
    add("Los precios están en la moneda o unidad propia del instrumento (no especificada en los datos).")
    add("")

    add("ÚLTIMOS VALORES ALMACENADOS:")
    add(f"- Cierre: {_fmt(f['close'])}")
    stored = f.get("stored_returns") or {}
    daily, monthly = stored.get("daily", {}), stored.get("monthly", {})
    if f["return_daily_pct"] is None or daily.get("verifiable", True):
        add(f"- Variación diaria (almacenada): {_fmt(f['return_daily_pct'], 2, '%')}")
    else:
        add(f"- Variación diaria almacenada, NO verificable ({daily['reason']}): {_fmt(f['return_daily_pct'], 2, '%')}")
    if f["return_monthly_pct"] is None:
        add("- Variación almacenada como mensual (return_monthly_pct): n/d")
    elif monthly.get("verifiable"):
        add(f"- Variación almacenada como mensual (return_monthly_pct): {_fmt(f['return_monthly_pct'], 2, '%')}; "
            f"coincide con: {', '.join(monthly.get('matches', []))}. Nómbrala con ese período exacto.")
    else:
        add(f"- Variación almacenada como mensual (return_monthly_pct), NO verificable ({monthly['reason']}): "
            f"{_fmt(f['return_monthly_pct'], 2, '%')}. No la presentes como retorno de un período confirmado.")
    add(f"- RSI14: {_fmt(f['rsi14'], 1)}")
    add(f"- SMA20: {_fmt(f['sma20'])}")
    add(f"- SMA50: {_fmt(f['sma50'])}")
    add(f"- Estado de la tendencia: {f.get('trend_status', 'n/d')} (almacenada: {f['trend'] or 'n/d'}; "
        f"regla aplicada a los valores actuales: {f['trend_rule'] or 'n/d'})")
    if f.get("trend_conflict"):
        add(f"- Tendencia almacenada: {f['trend']}. EN CONFLICTO con la regla del sistema aplicada a los valores "
            f"actuales ({f['trend_rule']}): no presentes ninguna de las dos como hecho; indica el conflicto.")
    else:
        add("- Tendencia (regla del sistema: Alcista si cierre>SMA20>SMA50; Bajista si cierre<SMA20<SMA50; "
            f"si no, Lateral): {f['trend'] or 'n/d'}")
    add("")

    checks = f.get("indicator_checks") or {}
    if checks:
        add("VERIFICACIÓN DE INDICADORES ALMACENADOS (recalculados por programa SOLO para comprobarlos; "
            "los valores informados son los almacenados):")
        for label in ("SMA20", "SMA50", "RSI14"):
            c = checks.get(label)
            if not c:
                continue
            decimals = 1 if label == "RSI14" else 2
            recalculated = "" if c["recalculated"] is None else f"; recalculado {_fmt(c['recalculated'], decimals)}"
            add(f"- {label}: {c['status']} (almacenado {_fmt(c['stored'], decimals)}{recalculated}; {c['reason']})")
        add("")

    add("CÁLCULOS DERIVADOS (calculados por programa a partir de los cierres y de las SMA almacenadas):")
    for label, r in (("5 sesiones", f["ret_5"]), ("21 sesiones", f["ret_21"])):
        if r is None:
            add(f"- Variación de {label}: n/d (historial insuficiente)")
        else:
            if r.get("continuous", True):
                name = f"Variación de {label}"
                note = ""
            else:
                name = f"Variación de los últimos {r['periods']} registros (NO continua; no equivale a {label} verificadas)"
                note = "; la ventana incluye intervalos no continuos"
            add(f"- {name}: {_fmt(r['value'], 2, '%')} "
                f"(del cierre {_fmt(r['base_close'])} del {_fmt_date(r['base_date'])} "
                f"al cierre {_fmt(r['last_close'])} del {_fmt_date(f['last_date'])}{note})")
    for key in ("mtd", "last_month"):
        r = (f.get("month_returns") or {}).get(key)
        if not r:
            continue
        name = "Retorno del " + r["label"]
        if r["verifiable"]:
            add(f"- {name}: {_fmt(r['value'], 2, '%')} (desde el cierre del {_fmt_date(r['base_date'])}, última "
                f"sesión del mes anterior, hasta el {_fmt_date(r['end_date'])})")
        else:
            add(f"- {name}: NO verificable ({r['reason']})")
    add("- Un retorno de 21 sesiones NO es un retorno mensual: usa siempre la etiqueta exacta de cada línea.")
    add(f"- Distancia del cierre a SMA20: {_fmt(f['dist_sma20_pct'], 2, '%')}")
    add(f"- Distancia del cierre a SMA50: {_fmt(f['dist_sma50_pct'], 2, '%')}")
    add(f"- SMA20 respecto a SMA50: {_fmt(f['sma_gap_pct'], 2, '%')}")
    if f["trend_rule"]:
        agrees = (f["trend"] or "").strip().capitalize() == f["trend_rule"]
        note = "coincide con la almacenada" if agrees else (
            "NO coincide con la almacenada" if f["trend"] else "no hay tendencia almacenada")
        add(f"- Tendencia según la regla aplicada al último cierre y SMA: {f['trend_rule']} ({note})")
    if f["consistency"]:
        if all(c["ok"] for c in f["consistency"]):
            add("- Verificación cruzada de variaciones almacenadas y recalculadas: COHERENTE")
        else:
            add("- Verificación cruzada de variaciones almacenadas y recalculadas: HAY DIFERENCIAS (ver advertencias)")
    for u in f.get("consistency_unverifiable", []):
        add(f"- Verificación cruzada de la variación {u['label']}: NO VERIFICABLE ({u['reason']}); "
            f"el valor almacenado {_fmt(u['stored'], 2, '%', signed=True)} se muestra sin confirmar")
    add("")

    add("SECUENCIA RECIENTE DE CIERRES (calculada por programa; NO describas patrones por tu cuenta, "
        "cita solo estas líneas):")
    for row in f["recent_rows"]:
        if row.get("continuous") is False:
            add(f"- {_fmt_date(row['date'])}: {_fmt(row['close'])} (cambio NO continuo "
                f"{_fmt(row['change_pct'], 2, '%', signed=True)} respecto al registro anterior: "
                f"{row['break_reason']}; no cuenta como sesión)")
        else:
            add(f"- {_fmt_date(row['date'])}: {_fmt(row['close'])} "
                f"(cambio diario {_fmt(row['change_pct'], 2, '%', signed=True)})")
    for label, c in (("5", f["counts_5"]), ("10", f["counts_10"])):
        if c["sessions"]:
            add(f"- Últimas {c['sessions']} variaciones diarias: {c['up']} al alza, {c['down']} a la baja, "
                f"{c['flat']} sin cambio" + ("" if c["sessions"] == int(label) else
                                             f" (se pidieron {label}; solo hay {c['sessions']} continuas verificables)"))
    if not f["streak"] and len(f["recent_rows"]) > 1:
        add("- Racha actual: no verificable (el último cambio no es continuo)")
    if f["streak"]:
        k = f["streak"]["length"]
        add(f"- Racha actual: {k} {'sesión consecutiva' if k == 1 else 'sesiones consecutivas'} {f['streak']['direction']}")
    add("")

    add("RSI14 (valor ALMACENADO por la ingesta; el programa lo recalcula solo para verificarlo —ver VERIFICACIÓN "
        "DE INDICADORES— y calcula zona, posición frente a 50, cambio e historial con los valores almacenados):")
    ri = f["rsi_info"]
    add(f"- Valor actual: {_fmt(f['rsi14'], 1)}")
    add(f"- Zona según umbrales convencionales (sobrecompra ≥{RSI_OVERBOUGHT:.0f}, sobreventa ≤{RSI_OVERSOLD:.0f}): "
        f"{f['rsi_zone'] or 'n/d'}")
    add(f"- Posición frente a 50: {f['rsi_vs_50'] or 'n/d'}")
    if ri:
        add("- Últimos 5 valores: " + ", ".join(f"{_fmt_date(d)}: {_fmt(v, 1)}" for d, v in ri["recent"]))
        if ri["change_points"] is not None:
            add(f"- Cambio entre {_fmt_date(ri['change_from'])} y {_fmt_date(ri['change_to'])}: "
                f"{_fmt(ri['change_points'], 1, ' puntos', signed=True)}")
        add(f"- En el historial disponible ({ri['valid_values']} valores): mínimo {_fmt(ri['min'], 1)} "
            f"({_fmt_date(ri['min_date'])}), máximo {_fmt(ri['max'], 1)} ({_fmt_date(ri['max_date'])})")
        add(f"- Sesiones con RSI14 en sobreventa: {ri['sessions_oversold']}; en sobrecompra: {ri['sessions_overbought']}")
    add("")

    add("RANGO DEL HISTORIAL DISPONIBLE (basado solo en precios de cierre; los extremos NO son soportes "
        "ni resistencias confirmados, ni máximos o mínimos históricos):")
    add(f"- Registros: {w['records']} desde {_fmt_date(w['first_date'])} hasta {_fmt_date(w['last_date'])} "
        f"({_span_label(w)}); intervalos no continuos: {w['breaks']}")
    add(f"- Cambio total en el período: {_fmt(w['change_total_pct'], 2, '%')}")
    add(f"- Máximo de cierre del período: {_fmt(w['max_close'])} ({_fmt_date(w['max_date'])}, hace "
        f"{_days(w['max_days_ago'])}); cierre actual {_fmt(w['dist_from_max_pct'], 2, '%')} respecto a ese máximo")
    add(f"- Mínimo de cierre del período: {_fmt(w['min_close'])} ({_fmt_date(w['min_date'])}, hace "
        f"{_days(w['min_days_ago'])}); cierre actual {_fmt(w['dist_from_min_pct'], 2, '%')} respecto a ese mínimo")
    add("")

    add("CONDICIONES OBJETIVAS (calculadas por programa con los cierres y los indicadores almacenados; las señales favorables y desfavorables "
        "deben salir de esta lista):")
    directional = [c for c in f["conditions"] if c["kind"] == "direccional"]
    context_only = [c for c in f["conditions"] if c["kind"] == "contexto"]
    for c in directional:
        add(f"- {c['label']}: {_yes_no(c['value'])}")
    fav = [c["label"] for c in directional if c["value"] is True]
    unfav = [c["label"] for c in directional if c["value"] is False]
    nodata = [c["label"] for c in directional if c["value"] is None]
    add(f"- Resumen: {len(fav)} favorables (Sí), {len(unfav)} desfavorables (No), {len(nodata)} sin datos "
        f"de {len(directional)} condiciones direccionales")
    add("- Favorables: " + ("; ".join(fav) if fav else "ninguna"))
    add("- Desfavorables: " + ("; ".join(unfav) if unfav else "ninguna"))
    if nodata:
        add("- Sin datos suficientes: " + "; ".join(nodata))
    for key, r in (("5", f["ret_5"]), ("21", f["ret_21"])):
        if r is not None and not r.get("continuous", True):
            add(f"- Variación de {key} sesiones: no se evalúa porque la ventana incluye intervalos no continuos")
    add("- Contexto RSI (no se clasifica como favorable ni desfavorable): "
        + "; ".join(f"{c['label']}: {_yes_no(c['value'])}" for c in context_only))
    add("")

    add("NIVELES CALCULADOS (soportes y resistencias):")
    if f["levels"]:
        for lv in f["levels"]:
            add(f"- {lv['type'].capitalize()} en {_fmt(lv['level'])} (método: {lv['method']}; "
                f"toques: {lv.get('touches', 'n/d')})")
    else:
        add("- No calculados en esta versión. No afirmes que existan soportes ni resistencias.")
    add("")

    add("ADVERTENCIAS Y LIMITACIONES DE LOS DATOS:")
    for text in f["warnings"] + f["limitations"]:
        add(f"- {text}")

    return "\n".join(L)
