"""
Pruebas OFFLINE de src/analyst_facts.py y src/ai_analyst.py, en dos grupos.

GRUPO 1 - AISLADO (se ejecuta siempre)
    Usa solo los dos módulos del analista y sus dependencias reales (pandas, requests).
    NO importa src/dashboard_data.py ni src/supabase_client.py (lo comprueba).
    Para el cliente de Ollama levanta un servidor HTTP local de prueba en 127.0.0.1
    (no reemplaza ningún módulo del proyecto). Limitación: no reproduce el
    comportamiento real de Qwen ni de Ollama; solo respuestas HTTP controladas.

GRUPO 2 - INTEGRACIÓN (solo con --integracion)
    Usa el src/dashboard_data.py REAL del proyecto con un src.supabase_client
    SIMULADO (datos sintéticos, solo lectura). Necesita que dashboard_data.py
    lea mediante select_rows con filtros PostgREST ("eq.", "gte.", order, limit,
    offset); si lo hace de otra forma, estas pruebas fallarán por diseño de la
    prueba y no necesariamente por un error del analista. No toca tu Supabase,
    tu .env ni tu Ollama reales.

Ninguno de los dos grupos demuestra que la conexión real con Supabase u Ollama funcione.

Ejecutar desde C:\\AI_INVESTMENT_AGENT:
    .\\.venv\\Scripts\\python.exe tests\\test_analyst_offline.py
    .\\.venv\\Scripts\\python.exe tests\\test_analyst_offline.py --integracion
"""

import ast
import contextlib
import io
import json
import os
import re
import sys
import threading
import time
import types
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd
import requests

try:
    sys.stdout.reconfigure(encoding="utf-8")  # evita errores de codificación si la salida se redirige
except Exception:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
RUN_INTEGRATION = "--integracion" in sys.argv[1:]

try:
    import exchange_calendars as XC
except ImportError:
    print("FALTA la biblioteca exchange_calendars. Instálala con (README_ANALYST_TESTS.md, paso 3):\n"
          "    .\\.venv\\Scripts\\python.exe -m pip install exchange_calendars==4.13.4\n"
          "Las pruebas no se ejecutaron (0 aprobadas, 0 fallidas, todas omitidas).")
    sys.exit(3)

# Importación REAL de los módulos del analista (sin paquetes ni módulos sustitutos).
import src.analyst_facts as F  # noqa: E402
import src.ai_analyst as A  # noqa: E402

# Se prueban los archivos de ESTA carpeta (p. ej. revision_v3_0\src), no otra copia que esté en sys.path.
_foreign = [m.__name__ for m in (F, A) if ROOT not in Path(m.__file__).resolve().parents]
if _foreign:
    print(f"Los módulos {_foreign} se importaron desde fuera de {ROOT} ({A.__file__}).\n"
          "Las pruebas no se ejecutaron (0 aprobadas, 0 fallidas, todas omitidas): revisa PYTHONPATH.")
    sys.exit(3)

IMPORTED_EXTERNAL = [m for m in ("src.dashboard_data", "src.supabase_client", "supabase_client") if m in sys.modules]

# ------------------------------------------------------------------ utilidades de prueba
RESULTS = []


def check(condition, name):
    RESULTS.append((bool(condition), name))
    print(("PASS  " if condition else "FAIL  ") + name)


def codes(warnings):
    return [w["code"] for w in warnings]


def raises(exc, func, *args, **kwargs):
    try:
        func(*args, **kwargs)
    except exc as error:
        return str(error)
    except Exception as error:  # excepción de otro tipo: NO cuenta como acierto
        print(f"      (se esperaba {exc.__name__} y se obtuvo {type(error).__name__}: {error})")
        return None
    return None


LAST10 = [
    ("2026-11-25", 716.70), ("2026-11-27", 728.32), ("2026-11-30", 732.92), ("2026-12-01", 739.05),
    ("2026-12-02", 738.86), ("2026-12-03", 739.18), ("2026-12-04", 728.08), ("2026-12-07", 721.14),
    ("2026-12-08", 724.36), ("2026-12-09", 724.75),
]
RSI5 = [49.7, 44.8, 42.0, 43.7, 44.0]


def spy_history():
    """
    Historial sintético de 128 registros con los valores del caso SPY observado, COHERENTE con sus indicadores:
      - fechas = sesiones reales de NYSE (exchange_calendars XNYS), sin feriados;
      - se conservan los 10 últimos cierres, el máximo 779.09 (2026-10-06), el mínimo 689.81 (2026-11-20)
        y la base de la variación de 21 sesiones (-3.71 %);
      - los cierres libres se ajustan para que la SMA20 almacenada (730.70) y la SMA50 (751.28) sean exactamente
        la media de sus cierres, y el RSI14 de Wilder ≈ 44.0 (el valor almacenado).
    """
    sessions = XC.get_calendar("XNYS").sessions_in_range("2026-01-01", "2026-11-24")
    dates = list(pd.DatetimeIndex(sessions[-118:]).tz_localize(None)) + [pd.Timestamp(d) for d, _ in LAST10]
    n = len(dates)
    fixed = {0: 733.33, dates.index(pd.Timestamp("2026-10-06")): 779.09, dates.index(pd.Timestamp("2026-11-20")): 689.81,
             n - 22: round(724.75 / (1 - 0.0371), 2), n - 11: 735.0}
    fixed.update({n - 10 + i: c for i, (_, c) in enumerate(LAST10)})
    closes = [None] * n
    for i, v in fixed.items():
        closes[i] = v
    early_free = [i for i in range(0, n - 50) if i not in fixed]
    for k, i in enumerate(early_free):                      # oscilación suave (ajusta el RSI de Wilder)
        closes[i] = 745 + 7.0 * ((k % 6) - 2.5)
    w20 = [i for i in range(n - 20, n) if i not in fixed]
    v20 = (730.70 * 20 - sum(closes[i] for i in range(n - 20, n) if i in fixed)) / len(w20)
    for i in w20:
        closes[i] = v20
    w50 = [i for i in range(n - 50, n - 20) if i not in fixed]
    pattern = [1 if k % 2 == 0 else -1 for k in range(len(w50))]
    if len(w50) % 2:
        pattern[-1] = 0
    v50 = (751.28 * 50 - sum(closes[i] for i in range(n - 50, n) if closes[i] is not None)) / len(w50)
    for k, i in enumerate(w50):
        closes[i] = v50 + 2.5 * pattern[k]
    df = pd.DataFrame({"price_date": dates, "close": closes})
    df["open"] = df["high"] = df["low"] = df["close"]
    df["volume"] = 1000
    df["rsi14"] = float("nan")
    df.loc[14:, "rsi14"] = 50.0
    df.loc[len(df) - 5:, "rsi14"] = RSI5
    df["sma20"] = df["close"] * 1.0
    df["sma50"] = df["close"] * 1.0
    df.loc[:18, "sma20"] = float("nan")
    df.loc[:48, "sma50"] = float("nan")
    df.loc[len(df) - 1, "sma20"] = 730.70
    df.loc[len(df) - 1, "sma50"] = 751.28
    df["return_daily_pct"] = float("nan")
    df["return_monthly_pct"] = float("nan")
    df.loc[len(df) - 1, "return_daily_pct"] = 0.05
    df.loc[len(df) - 1, "return_monthly_pct"] = -3.71
    df["trend"] = "Lateral"
    df.loc[len(df) - 1, "trend"] = "Bajista"
    return df


INSTR = {"symbol": "SPY", "name": "SPDR S&P 500", "region": "Global", "asset_type": "ETF", "sector": "Mercado amplio"}
TODAY = date(2026, 12, 10)

# ------------------------------------------------------------------ textos de prueba
REAL_SPY_TEXT = """## 1. Resumen ejecutivo
El ETF SPY muestra una tendencia bajista según la regla del sistema, con el cierre actual por debajo de las medias móviles de 20 y 50 días. La variación mensual es negativa (-3.71%) y el RSI se mantiene en zona neutra-bajista (44.0). El precio ha retrocedido significativamente desde su máximo histórico reciente pero aún conserva un margen sobre su mínimo del periodo.

## 2. Hechos observados en los datos
[HECHO] Cierre actual: 724.75 con una variación diaria de +0.05%.
[HECHO] Variación mensual (21 sesiones): -3.71%.
[HECHO] RSI14: 44.0.
[HECHO] SMA20: 730.70 y SMA50: 751.28.
[HECHO] Tendencia calculada: Bajista (Cierre < SMA20 < SMA50).
[HECHO] Distancia del cierre a SMA20: -0.81%.
[HECHO] Máximo de cierre en el historial: 779.09 (2026-10-06), actual -6.97% respecto al máximo.
[HECHO] Mínimo de cierre en el historial: 689.81 (2026-11-20), actual +5.07% respecto al mínimo.
[HECHO] Últimos 5 cierres muestran una secuencia descendente generalizada desde 739.18 hasta 724.75.

## 3. Interpretación técnica
[INFERENCIA] La alineación de medias móviles (SMA20 por debajo de SMA50) y el cierre del precio por debajo de ambas confirman una estructura de tendencia bajista a corto plazo.
[INFERENCIA] El RSI de 44.0 indica que el instrumento no está en condiciones de sobreventa extrema ni de sobrecompra, situándose en un rango neutral con ligera inclinación bajista.
[INFERENCIA] La distancia negativa del -0.81% respecto a la SMA20 sugiere una presión de venta moderada que mantiene al precio por debajo de la media móvil de corto plazo.
[INFERENCIA] El historial limitado de 6 meses impide determinar si esta corrección es parte de un ciclo largo o una fluctuación transitoria.

## 4. Señales favorables
[HECHO] El precio actual (724.75) se encuentra por encima del mínimo registrado en el periodo (689.81), lo que indica que aún existe espacio para movimientos bajistas sin romper niveles de soporte recientes.
[INFERENCIA] La variación diaria positiva (+0.05%) frente a una tendencia mensual negativa podría interpretarse como un intento de estabilización o rebote técnico menor.

## 5. Señales desfavorables
[HECHO] El cierre está por debajo de la SMA20 (730.70) y de la SMA50 (751.28), lo cual es consistente con una tendencia bajista según la lógica del sistema.
[INFERENCIA] La caída acumulada de -6.97% desde el máximo de octubre sugiere una pérdida de valor significativa en un periodo relativamente corto.
[HECHO] Los últimos 5 cierres muestran una trayectoria descendente, reforzando la idea de presión vendedora sostenida en los últimos días.

## 6. Riesgos y limitaciones
[RIESGO] La ausencia de datos de volumen impide confirmar si las caídas recientes están respaldadas por un interés vendedor fuerte o son movimientos con poco volumen.
[RIESGO] No hay información sobre fundamentales, noticias corporativas o contexto macroeconómico que puedan estar impulsando la tendencia bajista observada.
[LIMITACIÓN] El historial de solo 128 registros (aproximadamente 6 meses) no permite evaluar ciclos de mercado largos ni comportamientos estacionales.
[ADVERTENCIA] Los datos están desactualizados en 1 día respecto a la fecha de consulta, por lo que no reflejan eventos ocurridos el mismo día de análisis.

## 7. Escenarios posibles
[HIPÓTESIS] Si ocurre una ruptura del precio por debajo de 689.81 (mínimo reciente), entonces se podría observar un aumento en la volatilidad y una confirmación de tendencia bajista más profunda.
[HIPÓTESIS] Si el precio recupera y cierra consistentemente por encima de 730.70 (SMA20), entonces la estructura técnica podría comenzar a mostrar señales de debilitamiento de la tendencia bajista.
[HIPÓTESIS] Si persisten los cierres por debajo de las medias móviles sin eventos externos catalizadores, entonces el instrumento podría mantenerse en un rango lateral-bajista hasta que se rompa una de las medias o el mínimo reciente.

## 8. Información adicional necesaria
[FALTA DATOS] Datos de volumen (volumen de negociación) para validar la fuerza de los movimientos de precio.
[FALTA DATOS] Indicadores fundamentales del S&P 500 (ganancias, ratios P/E, deuda) para evaluar el valor intrínseco.
[FALTA DATOS] Noticias recientes o calendario económico que puedan explicar las variaciones de precio.
[FALTA DATOS] Contexto macroeconómico actual (tasas de interés, inflación, geopolítica).
[FALTA DATOS] Horizonte temporal y perfil de riesgo del usuario para contextualizar la interpretación técnica.
"""

CLEAN_TEXT = """## 1. Resumen ejecutivo
SPY cierra en 724.75 con tendencia Bajista según la regla del sistema, bajo la SMA20 (730.70) y la SMA50 (751.28). El RSI14 es 44.0, en zona neutra y bajo 50. Los datos están al día y el historial cubre unos 6 meses.

## 2. Hechos observados en los datos
[HECHO] Cierre del 2026-12-09: 724.75; variación diaria almacenada +0.05%.
[HECHO] Variación de 5 sesiones: -1.91%; de 21 sesiones: -3.71%.
[HECHO] RSI14: 44.0, zona Neutra y posición Bajo 50.
[HECHO] SMA20: 730.70; SMA50: 751.28; tendencia del sistema: Bajista.
[HECHO] Máximo de cierre del período: 779.09 (2026-10-06); mínimo: 689.81 (2026-11-20).

## 3. Interpretación técnica
[INFERENCIA] El cierre está bajo la SMA20 y la SMA50, coherente con la tendencia Bajista del sistema (base: cierre 724.75; SMA20 730.70; SMA50 751.28).
[INFERENCIA] El RSI14 no está en zona extrema, por lo que no aporta una señal por sí solo (base: RSI14 44.0, zona Neutra).

## 4. Señales favorables
[INFERENCIA] La última sesión fue al alza, única condición favorable de las evaluadas (base: Última sesión al alza: Sí).

## 5. Señales desfavorables
[INFERENCIA] El cierre está bajo la SMA20 y bajo la SMA50 (base: 724.75 frente a 730.70 y 751.28).
[INFERENCIA] Las variaciones de 5 y 21 sesiones son negativas (base: -1.91% y -3.71%).

## 6. Riesgos y limitaciones
[LIMITACIÓN] El historial disponible cubre unos 6 meses y no incluye volumen, fundamentales ni noticias.
[RIESGO] Los indicadores técnicos describen el pasado y pueden cambiar de señal con pocas sesiones.

## 7. Escenarios posibles
[HIPÓTESIS] Escenario alcista: si el cierre se ubicara sobre la SMA20 (730.70 hoy), la condición Cierre sobre SMA20 pasaría a Sí; ese valor cambia cada día.
[HIPÓTESIS] Escenario lateral: si el cierre oscilara entre la SMA20 y la SMA50 (730.70 y 751.28 hoy), la regla del sistema lo clasificaría como Lateral.
[HIPÓTESIS] Escenario bajista: si el cierre se mantuviera bajo ambas medias, la regla seguiría clasificándolo como Bajista.

## 8. Información adicional necesaria
[DATO FALTANTE] Volumen de negociación, fundamentales, noticias y contexto macroeconómico.
[DATO FALTANTE] Horizonte temporal y perfil de riesgo del usuario.
"""


def insert_line(text, after_heading, line):
    out, done = [], False
    for ln in text.splitlines():
        out.append(ln)
        if ln.startswith(after_heading) and not done:
            out.append(line)
            done = True
    return "\n".join(out) + "\n"



# ------------------------------------------------------------------ servidor HTTP local de prueba (Ollama)
MODE = {"m": "clean"}
SEEN = {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _raw(self, code, body, ctype="application/json", extra=None):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _send(self, code, obj):
        self._raw(code, json.dumps(obj))

    def do_GET(self):
        m = MODE["m"]
        if m == "tags_html":
            return self._raw(200, "<html>otro servicio</html>", "text/html")
        if m == "tags_list":
            return self._raw(200, "[]")
        if m == "tags_nokey":
            return self._send(200, {"modelos": []})
        if m == "redirect":
            return self._raw(302, "", extra={"Location": "http://example.com/api/tags"})
        models = [{"name": "otro:1b"}] if m == "nomodel" else [{"name": "qwen3.5:9b"}]
        self._send(200, {"models": models})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN["post"] = (self.path, body)
        m = MODE["m"]
        if m == "slow":
            time.sleep(3)
        if m == "delay":
            time.sleep(0.4)
        if m == "404":
            return self._send(404, {"error": "model not found"})
        if m == "500":
            return self._send(500, {"error": "boom"})
        if m == "redirect":
            return self._raw(302, "", extra={"Location": "http://example.com/api/chat"})
        if m == "badjson":
            return self._send(200, {"unexpected": True})
        if m == "notjson":
            return self._raw(200, "<html>no es json</html>", "text/html")
        if m == "truncjson":
            return self._raw(200, '{"message": {"content": "## 1. Res')
        if m == "content_null":
            return self._send(200, {"message": {"content": None}})
        if m == "error_200":
            return self._send(200, {"error": "model requires more system memory"})
        if m == "truncated":
            return self._send(200, {"message": {"content": CLEAN_TEXT[:400]}, "done": True, "done_reason": "length"})
        if m == "empty":
            return self._send(200, {"message": {"content": "<think>x</think>   "}})
        text = REAL_SPY_TEXT if m == "real" else CLEAN_TEXT
        self._send(200, {"message": {"role": "assistant", "content": "<think>razonando</think>" + text}})


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # El cliente cerró la conexión (p. ej. prueba de timeout): no es un error de la prueba.
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


server = QuietServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{server.server_address[1]}"


def has(text, code, fcts=None, context=None):
    return code in codes(A.validate_analysis(text, fcts or facts, context or ctx))


def line_codes(line, fcts, context, heading="## 3."):
    """Códigos de las advertencias de ESA línea solamente (el resto del texto es de otro instrumento)."""
    target = " ".join(line.split())
    return [w["code"] for w in A.validate_analysis(insert_line(CLEAN_TEXT, heading, line), fcts, context)
            if w["excerpt"] == target]


def sec2(line):
    """Texto limpio con una línea añadida en la sección 2."""
    return insert_line(CLEAN_TEXT, "## 2.", line)


# #################################################################### GRUPO 1: AISLADO
print("\n" + "#" * 60 + "\nGRUPO 1 - PRUEBAS AISLADAS DEL ANALISTA (sin dashboard_data ni Supabase)\n" + "#" * 60)
check(IMPORTED_EXTERNAL == [], f"importar el analista no carga módulos de Supabase/datos (cargados: {IMPORTED_EXTERNAL})")

print("\n=== A. analyst_facts: cálculos deterministas ===")
hist = spy_history()
snapshot_before = hist.copy()
facts = F.compute_facts(INSTR, hist, today=TODAY)
ctx = F.render_context(facts)

check(hist.equals(snapshot_before), "compute_facts no modifica el historial recibido")
check(abs(facts["ret_5"]["value"] - (-1.91)) < 0.005 and facts["ret_5"]["base_close"] == 738.86
      and facts["ret_5"]["base_date"] == pd.Timestamp("2026-12-02"), "variación 5 sesiones = -1.91% con base 738.86 (2026-12-02)")
check(abs(facts["ret_21"]["value"] - (-3.71)) < 0.005, "variación 21 sesiones = -3.71%")
check(facts["streak"] == {"direction": "al alza", "length": 2}, "racha actual: 2 sesiones al alza")
check((facts["counts_5"]["up"], facts["counts_5"]["down"]) == (3, 2), "últimas 5 variaciones: 3 al alza, 2 a la baja")
exp_changes = [1.62, 0.63, 0.84, -0.03, 0.04, -1.50, -0.95, 0.45, 0.05]
got = [round(r["change_pct"], 2) for r in facts["recent_rows"][1:]]
check(got == exp_changes, f"cambios diarios de las últimas sesiones correctos {got}")
check(facts["rsi_zone"] == "Neutra" and facts["rsi_vs_50"] == "Bajo 50", "RSI 44.0: zona Neutra y Bajo 50")
check(abs(facts["rsi_info"]["change_points"] - (-5.7)) < 1e-9, "cambio de RSI entre los últimos 5 valores = -5.7 puntos")
check(facts["rsi_info"]["sessions_oversold"] == 0 and facts["rsi_info"]["sessions_overbought"] == 0,
      "sesiones con RSI en extremos del historial = 0")
cond = {c["key"]: c["value"] for c in facts["conditions"]}
check(cond["close_gt_sma20"] is False and cond["close_gt_sma50"] is False and cond["sma20_gt_sma50"] is False
      and cond["rsi_gt_50"] is False and cond["last_up"] is True, "condiciones objetivas del caso SPY")
check(facts["freshness"] == "Al día" and facts["age_days"] == 1, "frescura: Al día con 1 día de rezago")
check(all(c["ok"] for c in facts["consistency"]) and len(facts["consistency"]) == 2,
      "verificación cruzada: variaciones almacenadas y recalculadas coherentes")
check(abs(facts["window"]["dist_from_max_pct"] - (-6.97)) < 0.006 and abs(facts["window"]["dist_from_min_pct"] - 5.07) < 0.006,
      "distancias a máximo (-6.97%) y mínimo (+5.07%) del período")
check("no son soportes" in ctx.lower() or "NO son soportes" in ctx, "contexto declara que los extremos no son soportes/resistencias")
check("No calculados en esta versión" in ctx and facts["levels"] is None, "niveles de soporte/resistencia: no calculados (gancho presente)")
check("Racha actual: 2 sesiones consecutivas al alza" in ctx and "AL DÍA" in ctx, "contexto incluye racha y estado de frescura")
check(facts["trend_rule"] == "Bajista" and "Bajista (coincide con la almacenada)" in ctx and facts["warnings"] == [],
      "tendencia almacenada coherente con la regla; sin advertencias de datos")
check(facts["window"]["breaks"] == 0 and all(r["continuous"] for r in facts["recent_rows"][1:]),
      "SPY: huecos de 2-3 días (fin de semana, feriado) se consideran continuos")
check("unos 6 meses de calendario" in ctx and any("128 registros" in l for l in facts["limitations"]),
      "duración del historial calculada a partir de los datos (128 registros, unos 6 meses)")

print("\n=== B. analyst_facts: casos límite y calidad de datos ===")
one = pd.DataFrame({"price_date": ["2026-12-09"], "close": [100.0]})
f1 = F.compute_facts(INSTR, one, today=TODAY)
check(f1["ret_5"] is None and f1["streak"] is None and F.render_context(f1), "un solo registro: sin variaciones ni racha, sin errores")
short = pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=5), "close": [1, 2, 3, 2, 4.0]})
f2 = F.compute_facts(INSTR, short, today=TODAY)
check(f2["ret_21"] is None and any("Historial corto" in w for w in f2["warnings"]), "historial corto: sin variación de 21 sesiones y con advertencia")
check(all(c["value"] is None for c in f2["conditions"] if c["key"] in ("close_gt_sma20", "rsi_gt_50")),
      "sin columnas de indicadores: condiciones = n/d")
zero = pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=4), "close": [0.0, 5.0, 6.0, 7.0]})
f3 = F.compute_facts(INSTR, zero, today=TODAY)
check(any("menores o iguales a cero" in w for w in f3["warnings"]) and not re.search(r"\binf\b", F.render_context(f3).lower())
      and f3["window"]["records"] == 3, "cierre en cero: registro descartado, advertencia y sin infinitos")
d8 = pd.bdate_range(end="2026-12-09", periods=8)
last0 = F.compute_facts(INSTR, pd.DataFrame({"price_date": d8, "close": [5, 6, 7, 8, 9, 10, 11, 0.0]}), today=TODAY)
check(last0["close"] == 11.0 and last0["last_date"] == pd.Timestamp("2026-12-08")
      and all(r["change_pct"] is None or r["change_pct"] > -100 for r in last0["recent_rows"]),
      "último cierre = 0: no se presenta una caída de -100% (se usa el último cierre válido)")
neg = F.compute_facts(INSTR, pd.DataFrame({"price_date": d8, "close": [5, 6, 7, 8, -1, 10, 11, 12.0]}), today=TODAY)
check(all(r["change_pct"] is None or r["change_pct"] > -100 for r in neg["recent_rows"])
      and any("menores o iguales a cero" in w for w in neg["warnings"]), "cierre negativo: descartado, sin variaciones imposibles")
nan_dup = pd.DataFrame({"price_date": ["2026-12-08", "2026-12-07", "2026-12-08", "2026-12-09"],
                        "close": [10.0, 9.0, 11.0, float("nan")]})
f4 = F.compute_facts(INSTR, nan_dup, today=TODAY)
check(f4["close"] == 11.0 and f4["window"]["records"] == 2, "NaN descartados, duplicados resueltos y orden corregido")
check(any("Se descartaron 1 registros" in w for w in f4["warnings"]) and any("duplicadas" in w for w in f4["warnings"]),
      "registros descartados y fechas duplicadas se informan")
n_big = 3000
dd = list(pd.bdate_range(end="2026-12-09", periods=n_big))
big = pd.DataFrame({"price_date": dd + dd, "close": [1.0] * n_big + [2.0] * n_big})
fbig = F.compute_facts(INSTR, big, today=TODAY)
check({r["close"] for r in fbig["recent_rows"]} == {2.0} and any("difieren" in w for w in fbig["warnings"]),
      "duplicados con orden estable: siempre gana el último registro recibido (3000 fechas)")
tz = pd.DataFrame({"price_date": [x.strftime("%Y-%m-%dT00:00:00+00:00") for x in d8], "close": range(1, 9)})
check(F.compute_facts(INSTR, tz, today=TODAY)["age_days"] == 1, "fechas con zona horaria (texto): sin error de resta tz")
tz_dt = pd.DataFrame({"price_date": pd.DatetimeIndex(d8).tz_localize("Asia/Tokyo"), "close": range(1, 9)})
check(F.compute_facts(INSTR, tz_dt, today=TODAY)["last_date"] == pd.Timestamp("2026-12-09"),
      "Timestamps con zona: se conserva el día almacenado (no se desplaza a UTC)")
mixed = pd.DataFrame({"price_date": ["2026-12-07", "2026-12-08 00:00:00", "2026-12-09T00:00:00"], "close": [1.0, 2.0, 3.0]})
check(F.compute_facts(INSTR, mixed, today=TODAY)["window"]["records"] == 3, "formatos de fecha ISO mixtos: no se pierden registros")
bad_fmt = pd.DataFrame({"price_date": ["08/12/2026", "2026-12-09"], "close": [1.0, 2.0]})
fbf = F.compute_facts(INSTR, bad_fmt, today=TODAY)
check(fbf["window"]["records"] == 1 and any("sin fecha interpretable" in w for w in fbf["warnings"]),
      "fecha no interpretable: descartada y advertida")
pyd = pd.DataFrame({"price_date": [date(2026, 12, 8), date(2026, 12, 9)], "close": [1.0, 2.0]})
check(F.compute_facts(INSTR, pyd, today=TODAY)["window"]["records"] == 2, "fechas como objetos date de Python")
no_sector = {k: v for k, v in INSTR.items() if k != "sector"}
check(F.compute_facts(no_sector, short, today=TODAY)["sector"] == "n/d", "instrumento sin 'sector': n/d en lugar de error")
check("Fecha de consulta: 2026-12-10\n" in F.render_context(F.compute_facts(INSTR, short, today=pd.Timestamp("2026-12-10 15:30"))),
      "today como Timestamp: fecha de consulta sin hora")
check(F.compute_facts(INSTR, short, today=datetime(2026, 12, 10, 1, 0, tzinfo=timezone.utc))["age_days"] == 1,
      "today como datetime con zona: sin error")
check(F.compute_facts(INSTR, hist, today=date(2026, 12, 30))["freshness"] == "Desactualizado", "rezago de 21 días: Desactualizado")
f_fri = F.compute_facts(INSTR, hist, today=date(2026, 12, 11))
f_sun = F.compute_facts(INSTR, hist, today=date(2026, 12, 13))
check(f_fri["freshness"] == "Al día" and f_fri["sessions_missed"] == 1 and f_sun["freshness"] == "Desactualizado"
      and f_sun["sessions_missed"] == 2 and any("faltan 2 sesiones de XNYS" in w for w in f_sun["warnings"]),
      "frescura en SESIONES (XNYS): 1 sesión sin dato = Al día; 2 sesiones (jue y vie) = Desactualizado")
clp = {**INSTR, "symbol": "CLP=X"}
check(F.compute_facts(clp, hist, today=date(2026, 12, 13))["freshness"] == "Al día"
      and F.compute_facts(clp, hist, today=date(2026, 12, 14))["freshness"] == "Desactualizado",
      "sin calendario (CLP=X): se mantiene el umbral en días corridos (4 Al día, 5 Desactualizado)")
fut = F.compute_facts(INSTR, hist, today=date(2026, 12, 1))
check(fut["freshness"] == "Fecha futura" and any("posterior" in w for w in fut["warnings"])
      and "FECHA FUTURA" in F.render_context(fut), "último dato en el futuro: estado Fecha futura y advertencia")
bad = hist.copy()
bad.loc[len(bad) - 1, "return_daily_pct"] = 3.0
fb = F.compute_facts(INSTR, bad, today=TODAY)
check(any("difiere" in w for w in fb["warnings"]) and "HAY DIFERENCIAS" in F.render_context(fb), "variación almacenada incoherente: advertencia")
bad_trend = hist.copy()
bad_trend.loc[len(bad_trend) - 1, "trend"] = "Alcista"
fbt = F.compute_facts(INSTR, bad_trend, today=TODAY)
check(any("no coincide con la regla" in w for w in fbt["warnings"]) and "NO coincide con la almacenada" in F.render_context(fbt),
      "tendencia almacenada incoherente con cierre/SMA: advertencia")
check(str(raises(F.FactsError, F.compute_facts, INSTR, pd.DataFrame(columns=["price_date", "close"]))).startswith("No hay precios"), "historial vacío: FactsError")
check(str(raises(F.FactsError, F.compute_facts, INSTR, pd.DataFrame({"price_date": d8[:2], "close": [0.0, -1.0]}))).startswith("No hay precios"),
      "solo cierres no positivos: FactsError")
check(raises(F.FactsError, F.compute_facts, INSTR, pd.DataFrame({"x": [1]})) is not None, "faltan columnas: FactsError")
check(raises(F.FactsError, F.compute_facts, INSTR, None) is not None, "historial None: FactsError")
print("\n=== B2. analyst_facts: continuidad, valores no finitos e indicadores inválidos ===")
d10 = pd.bdate_range(end="2026-12-09", periods=10)
gapped = pd.DataFrame({"price_date": d10, "close": [10, 11, 12, 13, 14, 0.0, 15, 16, 17, 18.0]})
fg = F.compute_facts(INSTR, gapped, today=TODAY)
rows = {str(r["date"])[:10]: r for r in fg["recent_rows"]}
check(fg["streak"] == {"direction": "al alza", "length": 3}, f"registro inválido entre dos válidos: la racha no lo cruza ({fg['streak']})")
check(rows["2026-12-04"]["continuous"] is False and rows["2026-12-04"]["break_reason"] == "registro inválido descartado",
      "el cambio que cruza el registro descartado se marca como NO continuo")
ctx_g = F.render_context(fg)
check("cambio NO continuo" in ctx_g and "no cuenta como sesión" in ctx_g, "el contexto no presenta ese cambio como sesión diaria")
check(fg["counts_5"]["sessions"] == 3 and "solo hay 3 continuas verificables" in ctx_g,
      "conteo de últimas 5 variaciones: solo las 3 continuas verificables")
check(fg["ret_5"]["continuous"] is False and "intervalos no continuos" in ctx_g,
      "variación de 5 registros que cruza el hueco: se advierte que no son sesiones verificadas")
check(any("intervalos no continuos" in w for w in fg["warnings"]), "advertencia de intervalos no continuos")
hole = pd.DataFrame({"price_date": list(pd.bdate_range(end="2026-11-20", periods=4)) + list(pd.bdate_range(end="2026-12-09", periods=4)),
                     "close": [1, 2, 3, 4, 5, 6, 7, 8.0]})
fh = F.compute_facts(INSTR, hole, today=TODAY)
check(fh["streak"]["length"] == 3 and fh["window"]["breaks"] == 1 and any("sesiones según el calendario XNYS" in w for w in fh["warnings"]),
      "sesiones ausentes (14 días sin datos): la racha no cruza el hueco y se advierte con el calendario")
tail_break = pd.DataFrame({"price_date": list(pd.bdate_range(end="2026-11-27", periods=6)) + [pd.Timestamp("2026-12-09")],
                           "close": [1, 2, 3, 4, 5, 6, 7.0], "return_daily_pct": [None] * 6 + [50.0]})
ftb = F.compute_facts(INSTR, tail_break, today=TODAY)
cond_tb = {c["key"]: c["value"] for c in ftb["conditions"]}
check(ftb["streak"] is None and cond_tb["last_up"] is None and "Racha actual: no verificable" in F.render_context(ftb),
      "último cambio no continuo: sin racha ni 'última sesión al alza'")
check(ftb["consistency"] == [] or all(c["label"] != "diaria" for c in ftb["consistency"]),
      "último cambio no continuo: no se compara con la variación diaria almacenada")
check(A._recent_signs(fg) == [1, 1, 1], "el validador solo usa los cambios continuos más recientes")
check("CONTRADICE_DATOS" not in line_codes("[INFERENCIA] Las últimas 5 sesiones fueron alcistas (base: secuencia).", fg, ctx_g), "afirmación sobre más sesiones que las verificables: no se evalúa (no hay falsa contradicción)")

base_cols = lambda: pd.DataFrame({"price_date": d10, "close": [10.0 + i for i in range(10)], "rsi14": 55.0,  # noqa: E731
                                  "sma20": 15.0, "sma50": 14.0})
for col, val in (("close", float("inf")), ("close", float("-inf")), ("close", float("nan"))):
    h = base_cols()
    h.loc[9, col] = val
    fx = F.compute_facts(INSTR, h, today=TODAY)
    ok = fx["close"] == 18.0 and fx["window"]["max_close"] == 18.0 and not re.search(r"\binf\b", F.render_context(fx).lower())
    check(ok and any("Se descartaron 1 registros" in w for w in fx["warnings"]), f"cierre {val}: registro descartado, sin infinitos")
for col, val in (("rsi14", float("inf")), ("sma20", float("-inf")), ("return_daily_pct", float("inf"))):
    h = base_cols()
    h.loc[9, col] = val
    fx = F.compute_facts(INSTR, h, today=TODAY)
    ok = (fx["rsi14"] if col == "rsi14" else fx["sma20"] if col == "sma20" else fx["return_daily_pct"]) is None
    check(ok and any(f"columna {col} tiene 1 valores infinitos" in w for w in fx["warnings"])
          and not re.search(r"\binf\b", F.render_context(fx).lower()), f"{col} = {val}: tratado como sin dato y advertido")
h = base_cols()
h["rsi14"] = [55.0] * 8 + [150.0, -3.0]
fx = F.compute_facts(INSTR, h, today=TODAY)
check(fx["rsi14"] is None and fx["rsi_zone"] is None and fx["rsi_info"]["max"] == 55.0
      and any("fuera del rango 0-100" in w for w in fx["warnings"]), "RSI fuera de 0-100: descartado (no se clasifica como sobrecompra)")
h = base_cols()
h["sma20"] = -5.0
fx = F.compute_facts(INSTR, h, today=TODAY)
check(fx["sma20"] is None and fx["dist_sma20_pct"] is None and any("SMA20 menores o iguales a cero" in w for w in fx["warnings"]),
      "SMA20 <= 0: descartada, sin distancias imposibles")
far = pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=25), "close": [100.0 + i for i in range(25)],
                    "sma20": 250.0, "sma50": 90.0})
ff = F.compute_facts(INSTR, far, today=TODAY)
check(ff["sma20"] == 250.0 and ff["indicator_checks"]["SMA20"]["status"] == "DIFIERE"
      and any("SMA20 almacenada (250.00) difiere de la media de sus últimos 20 cierres" in w for w in ff["warnings"]),
      "SMA20 que no es la media de sus 20 cierres: DIFIERE, se muestra sin corregir y se advierte")
check(not any("SMA50" in w and "fuera del rango" in w for w in ff["warnings"]), "SMA50 con menos de 50 registros: no se evalúa su rango")
long_h = F.compute_facts(INSTR, pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=520), "close": 100.0}), today=TODAY)
check("unos 24 meses" in F.render_context(long_h) and not any("6 meses" in l for l in long_h["limitations"]),
      "historial de 2 años: la duración informada es dinámica (unos 24 meses)")
check("30 días de calendario" in F.render_context(F.compute_facts(INSTR, pd.DataFrame(
    {"price_date": pd.date_range(end="2026-12-09", periods=31), "close": 1.0}), today=TODAY)), "historial corto: duración en días")
check("unos 6 meses" not in A.SYSTEM_PROMPT and A.PROMPT_VERSION == "2.3", "el prompt ya no fija una duración de 6 meses (versión 2.3)")

print("\n=== B3. Continuidad: efecto en condiciones y contexto, fechas no interpretables, huecos ===")
# A: una variación de 5/21 registros NO continua no puede presentarse como 5/21 sesiones verificadas
cond_g = {c["key"]: c for c in fg["conditions"]}
fav_line = next(l for l in ctx_g.splitlines() if l.startswith("- Favorables:"))
unfav_line = next(l for l in ctx_g.splitlines() if l.startswith("- Desfavorables:"))
check(fg["ret_5"]["value"] > 0 and cond_g["ret5_pos"]["value"] is None,
      "ventana de 5 no continua: el valor numérico existe, pero la condición 'positiva' queda n/d")
check("Variación de 5 sesiones positiva: n/d" in ctx_g and "Variación de 5 sesiones positiva" not in fav_line
      and "Variación de 5 sesiones positiva" not in unfav_line,
      "la condición no continua no aparece como señal favorable ni desfavorable")
check("Variación de los últimos 5 registros (NO continua; no equivale a 5 sesiones verificadas)" in ctx_g
      and "- Variación de 5 sesiones:" in ctx_g and "no se evalúa" in ctx_g,
      "el contexto nombra la cifra como registros no continuos y explica por qué no se evalúa")
long_gap = pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=30), "close": [100.0 + i for i in range(30)]})
long_gap.loc[15, "close"] = 0.0          # registro inválido dentro de la ventana de 21
flg = F.compute_facts(INSTR, long_gap, today=TODAY)
cond_lg = {c["key"]: c["value"] for c in flg["conditions"]}
check(flg["ret_21"]["continuous"] is False and cond_lg["ret21_pos"] is None and flg["ret_5"]["continuous"] is True
      and cond_lg["ret5_pos"] is True, "ventana de 21 no continua: n/d; ventana de 5 continua: se evalúa (Sí)")
cond_spy = {c["key"]: c["value"] for c in facts["conditions"]}
check(cond_spy["ret5_pos"] is False and cond_spy["ret21_pos"] is False and "Variación de 5 sesiones positiva" in
      next(l for l in ctx.splitlines() if l.startswith("- Desfavorables:")),
      "SPY (ventanas continuas): las variaciones de 5 y 21 sesiones se evalúan normalmente")
w_nc = [w for w in A.validate_analysis(sec2("[HECHO] Variación de 5 sesiones: +38.46%."), fg, ctx_g)
        if w["excerpt"] == "[HECHO] Variación de 5 sesiones: +38.46%."]
check("VARIACION_NO_CONTINUA" in codes(w_nc) and A.validation_status(w_nc) != "SIN_OBSERVACIONES",
      "el validador advierte si el texto presenta la variación no continua como sesiones")
check(not {"VARIACION_NO_CONTINUA", "CIFRA_METRICA_DISTINTA", "NUMERO_NO_RESPALDADO"}
      & set(line_codes("[HECHO] Variación de los últimos 5 registros: +38.46%.", fg, ctx_g, "## 2.")),
      "citarla como registros (como dice el contexto): sin advertencia")

# B: registros sin fecha interpretable
d10s = [x.strftime("%Y-%m-%d") for x in d10]
und = list(d10s)
und[6] = "fecha-rota"                    # entre 2026-12-03 y 2026-12-07 (4 días: parecería continuo)
fu = F.compute_facts(INSTR, pd.DataFrame({"price_date": und, "close": [10.0 + i for i in range(10)]}), today=TODAY)
rows_u = {str(r["date"])[:10]: r for r in fu["recent_rows"]}
check(rows_u["2026-12-07"]["continuous"] is False and "sin fecha" in rows_u["2026-12-07"]["break_reason"]
      and fu["streak"]["length"] == 2, "fecha no interpretable entre dos válidas: ese tramo no es continuo (no se unen períodos)")
check(any("Los tramos donde estaban no se consideran continuos" in w for w in fu["warnings"]),
      "advertencia de registro sin fecha ubicado por el orden de llegada")
desc = list(reversed(und))
fud = F.compute_facts(INSTR, pd.DataFrame({"price_date": desc, "close": list(reversed([10.0 + i for i in range(10)]))}), today=TODAY)
check({str(r["date"])[:10]: r for r in fud["recent_rows"]}["2026-12-07"]["continuous"] is False,
      "historial en orden descendente: el registro sin fecha también se ubica")
shuffled = [d10s[3], "fecha-rota", d10s[0], d10s[9], d10s[1], d10s[2], d10s[4], d10s[5], d10s[6], d10s[8]]
fus = F.compute_facts(INSTR, pd.DataFrame({"price_date": shuffled, "close": [10.0 + i for i in range(10)]}), today=TODAY)
cond_us = {c["key"]: c["value"] for c in fus["conditions"]}
check(fus["streak"] is None and fus["counts_5"]["sessions"] == 0 and cond_us["last_up"] is None and cond_us["ret5_pos"] is None
      and any("no llegó ordenado" in w for w in fus["warnings"]),
      "historial desordenado con fecha no interpretable: ninguna continuidad se declara verificada")
newest = d10s[:9] + ["fecha-rota"]
fun = F.compute_facts(INSTR, pd.DataFrame({"price_date": newest, "close": [10.0 + i for i in range(10)]}), today=TODAY)
check(any("posterior al último dato válido" in w for w in fun["warnings"]) and fun["streak"]["length"] == 8,
      "registro sin fecha al final: se advierte que podría ser el más reciente")
oldest = ["fecha-rota"] + d10s[1:]
fuo = F.compute_facts(INSTR, pd.DataFrame({"price_date": oldest, "close": [10.0 + i for i in range(10)]}), today=TODAY)
check(fuo["window"]["breaks"] == 0 and fuo["streak"]["length"] == 8, "registro sin fecha al inicio: no rompe la secuencia posterior")

# C: continuidad por SESIONES de la bolsa de cada instrumento
easter = pd.DataFrame({"price_date": ["2026-04-01", "2026-04-02", "2026-04-07", "2026-04-08"], "close": [1.0, 2.0, 3.0, 4.0]})
sap = F.compute_facts({**INSTR, "symbol": "SAP.DE"}, easter, today=date(2026, 4, 9))
check(sap["calendar"]["code"] == "XETR" and sap["window"]["breaks"] == 0 and sap["streak"]["length"] == 3,
      "SAP.DE (XETR): Viernes Santo y Lunes de Pascua son festivos, no datos faltantes")
nyse_easter = F.compute_facts(INSTR, easter, today=date(2026, 4, 9))
rows_e = {str(r["date"])[:10]: r for r in nyse_easter["recent_rows"]}
check(rows_e["2026-04-07"]["continuous"] is False and "falta 1 sesión según el calendario XNYS (p. ej. 2026-04-06)"
      in rows_e["2026-04-07"]["break_reason"], "SPY (XNYS): el Lunes de Pascua sí es sesión: falta 1 sesión")
clp_easter = F.compute_facts(clp, easter, today=date(2026, 4, 9))
check(clp_easter["calendar"]["verified"] is False and "sin calendario bursátil" in
      {str(r["date"])[:10]: r for r in clp_easter["recent_rows"]}["2026-04-07"]["break_reason"],
      "CLP=X (sin calendario): hueco de 5 días no continuo y declarado como no verificado")
mlk = F.compute_facts(INSTR, pd.DataFrame({"price_date": ["2026-01-15", "2026-01-16", "2026-01-20", "2026-01-21"],
                                           "close": [1.0, 2.0, 3.0, 4.0]}), today=date(2026, 1, 22))
check(mlk["window"]["breaks"] == 0 and mlk["streak"]["length"] == 3, "viernes -> martes con lunes festivo (MLK, XNYS): continuo")
check(any("calendario de sesiones XNYS" in l for l in facts["limitations"])
      and any("NO se verifica con un calendario bursátil" in l for l in clp_easter["limitations"]),
      "la limitación de calendario se documenta en el contexto (verificado / no verificado)")

print("\n=== B4. Verificación cruzada mensual con ventana no continua ===")
lgm = long_gap.copy()
lgm["return_monthly_pct"] = float("nan")
lgm.loc[len(lgm) - 1, "return_monthly_pct"] = 99.0
flm = F.compute_facts(INSTR, lgm, today=TODAY)
ctx_lm = F.render_context(flm)
mc = [c for c in flm["consistency"] if c["label"].startswith("mensual")]
check(flm["ret_21"]["continuous"] is False and mc and mc[0]["ok"] is False and "retorno de 21 sesiones" not in str(flm["warnings"]),
      "ventana de 21 no continua: return_monthly_pct NO se compara con ella (solo con retornos verificables)")
check(any("almacenada como mensual (+99.00%) no coincide con ningún retorno verificable" in w for w in flm["warnings"])
      and not any("difiere" in w for w in flm["warnings"]),
      "return_monthly_pct que no coincide con ningún retorno verificable: se advierte (sin falso 'difiere')")
check("return_monthly_pct), NO verificable (no coincide con ningún retorno verificable)" in ctx_lm,
      "el contexto presenta return_monthly_pct como NO verificable")
flm_nc = F.compute_facts(clp, lgm, today=TODAY)
check(any(u["label"].startswith("mensual") for u in flm_nc["consistency_unverifiable"])
      and any("no se puede verificar: no hay ningún retorno verificable" in w for w in flm_nc["warnings"]),
      "sin calendario y con ventana de 21 no continua: return_monthly_pct no verificable (se deja constancia)")
cont_m = pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=30), "close": [100.0 + i for i in range(30)],
                       "return_monthly_pct": 99.0})
fcm = F.compute_facts(clp, cont_m, today=TODAY)
check(any(c["label"].startswith("mensual") and c["ok"] is False for c in fcm["consistency"])
      and any("no coincide con ningún retorno verificable" in w for w in fcm["warnings"]),
      "ventana continua: la comparación se mantiene y detecta la diferencia")

lv = F.compute_facts(INSTR, hist, today=TODAY)
lv["levels"] = [{"type": "soporte", "level": 700.0, "method": "prueba", "touches": 3}]
check("Soporte en 700.00" in F.render_context(lv), "gancho de niveles: se renderizan cuando existen")

print("\n=== B5. Calendarios bursátiles, retornos de mes calendario y verificación de indicadores ===")
import src.market_calendar as MC  # noqa: E402  (módulo real del proyecto)

UNIVERSE = {  # universo documentado del proyecto (49 instrumentos) -> calendario esperado (None = no verificado)
    **{s: "XNYS" for s in ["SPY", "QQQ", "VT", "EFA", "EEM", "EWJ", "EWU", "EWZ", "TLT", "GLD", "^GSPC", "^IXIC", "^DJI",
                           "^RUT", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "JPM", "BRK-B", "XOM"]},
    "BTC-USD": "24/7", "ETH-USD": "24/7", "CLP=X": None,
    "^GDAXI": "XETR", "^FTSE": "XLON", "^FCHI": "XPAR", "^STOXX50E": None, "^IBEX": "XMAD",
    "^N225": "XTKS", "^HSI": "XHKG", "000001.SS": "XSHG", "^KS11": "XKRX", "^NSEI": None,
    "ASML.AS": "XAMS", "SAP.DE": "XETR", "MC.PA": "XPAR", "SIE.DE": "XETR", "AZN.L": "XLON", "NOVO-B.CO": "XCSE",
    "7203.T": "XTKS", "6758.T": "XTKS", "9984.T": "XTKS", "2330.TW": "XTAI", "0700.HK": "XHKG", "9988.HK": "XHKG",
    "005930.KS": "XKRX",
}
check(len(UNIVERSE) == 49, "universo de prueba = 49 instrumentos documentados")
wrong = {sym: MC.calendar_code_for(sym)[0] for sym, code in UNIVERSE.items() if MC.calendar_code_for(sym)[0] != code}
check(not wrong, f"calendario asignado a cada instrumento del universo {wrong or ''}")
check(all(MC.get_calendar(code) is not None for code in set(UNIVERSE.values()) if code),
      "todos los calendarios asignados existen en exchange_calendars")
check(MC.calendar_code_for("^STOXX50E")[0] is None and "no confirmado" in MC.calendar_code_for("^STOXX50E")[1]
      and MC.calendar_code_for(None)[0] is None and MC.calendar_code_for("XYZ.ZZ")[0] is None,
      "mercados sin calendario confirmado o símbolos desconocidos: NO verificados (no se inventa calendario)")
check(facts["calendar"]["verified"] is True and facts["calendar"]["code"] == "XNYS"
      and "Calendario de sesiones: XNYS" in ctx, "SPY: continuidad verificada con XNYS y declarada en el contexto")
# 24/7 (cripto): un día sin dato SÍ es una sesión faltante, incluso en fin de semana
btc = pd.DataFrame({"price_date": ["2026-12-04", "2026-12-05", "2026-12-06", "2026-12-08", "2026-12-09"],
                    "close": [1.0, 2.0, 3.0, 4.0, 5.0]})
f_btc = F.compute_facts({**INSTR, "symbol": "BTC-USD"}, btc, today=TODAY)
check(f_btc["calendar"]["code"] == "24/7" and f_btc["window"]["breaks"] == 1 and f_btc["streak"]["length"] == 1,
      "BTC-USD (24/7): fin de semana continuo; el 2026-12-07 faltante rompe la racha")
# Registro en fecha sin sesión (p. ej. Thanksgiving)
holiday = pd.DataFrame({"price_date": ["2026-11-25", "2026-11-26", "2026-11-27"], "close": [1.0, 2.0, 3.0]})
check(any("fecha sin sesión según el calendario XNYS (p. ej. 2026-11-26)" in w
          for w in F.compute_facts(INSTR, holiday, today=TODAY)["warnings"]), "registro en un feriado: se advierte")
# Sin la biblioteca de calendarios: el analista sigue funcionando y lo declara (comportamiento simulado)
saved_get, saved_version, saved_cache = MC.get_calendar, MC.library_version, dict(MC._CACHE)
try:
    F.get_calendar = lambda code: None
    F.library_version = lambda: None
    f_nolib = F.compute_facts(INSTR, hist, today=TODAY)
finally:
    F.get_calendar, F.library_version = saved_get, saved_version
    MC._CACHE.clear()
    MC._CACHE.update(saved_cache)
check(f_nolib["calendar"]["verified"] is False and "no está instalada" in f_nolib["calendar"]["reason"]
      and any("NO verificadas con calendario" in w for w in f_nolib["warnings"]) and f_nolib["sessions_missed"] is None
      and f_nolib["month_returns"]["mtd"]["verifiable"] is False,
      "sin exchange_calendars: continuidad en días corridos, declarada como NO verificada; retornos de mes no verificables")

# Zona horaria: un dato de Tokio fechado 1 día después de la fecha local de Chile no es «futuro»
toyota = pd.DataFrame({"price_date": ["2026-12-08", "2026-12-09", "2026-12-10"], "close": [1.0, 2.0, 3.0]})
f_toy = F.compute_facts({**INSTR, "symbol": "7203.T"}, toyota, today=date(2026, 12, 9))
check(f_toy["freshness"] == "Al día" and f_toy["sessions_missed"] == 0 and any("diferencia horaria" in w for w in f_toy["warnings"]),
      "7203.T con dato del día siguiente (hora de Tokio): Al día, con aviso de diferencia horaria")
check(F.compute_facts({**INSTR, "symbol": "7203.T"}, toyota, today=date(2026, 12, 8))["freshness"] == "Fecha futura",
      "dato 2 días posterior a la fecha local: sigue siendo FECHA FUTURA")
f_dec2 = F.compute_facts(INSTR, hist[hist["price_date"] <= pd.Timestamp("2026-11-30")], today=date(2026, 12, 2))
check(f_dec2["month_returns"]["mtd"]["label"].startswith("mes del último dato (2026-11"),
      "datos hasta noviembre consultados en diciembre: se rotula 'mes del último dato', no 'mes en curso'")

# Retornos de mes calendario (SPY: mes en curso desde el 2026-11-30, último mes desde el 2026-10-30)
mtd, lmo = facts["month_returns"]["mtd"], facts["month_returns"]["last_month"]
close_by_day = dict(zip(hist["price_date"].dt.strftime("%Y-%m-%d"), hist["close"]))
check(mtd["verifiable"] and abs(mtd["value"] - (724.75 / 732.92 - 1) * 100) < 1e-9 and str(mtd["base_date"])[:10] == "2026-11-30",
      f"retorno del mes en curso = cierre 2026-12-09 / cierre 2026-11-30 - 1 ({mtd['value']:+.2f}%)")
check(lmo["verifiable"] and abs(lmo["value"] - (732.92 / close_by_day["2026-10-30"] - 1) * 100) < 1e-9,
      f"retorno del último mes completo = 2026-11-30 / 2026-10-30 - 1 ({lmo['value']:+.2f}%)")
check("Retorno del mes en curso (2026-12, hasta 2026-12-09): -1.11%" in ctx
      and "Un retorno de 21 sesiones NO es un retorno mensual" in ctx, "el contexto etiqueta cada período por separado")
no_nov_end = hist[hist["price_date"] != pd.Timestamp("2026-11-30")]
f_nne = F.compute_facts(INSTR, no_nov_end, today=TODAY)
check(f_nne["month_returns"]["mtd"]["verifiable"] is False and "no es la última sesión del mes" in f_nne["month_returns"]["mtd"]["reason"],
      "sin el cierre del último día hábil del mes anterior: retorno del mes en curso NO verificable")
mtd_val = round(mtd["value"], 2)
h_mtd = hist.copy()
h_mtd.loc[len(h_mtd) - 1, "return_monthly_pct"] = mtd_val
f_mtd = F.compute_facts(INSTR, h_mtd, today=TODAY)
check(f_mtd["stored_returns"]["monthly"]["matches"] == ["retorno del mes en curso"],
      "return_monthly_pct igual al retorno del mes en curso: se identifica como tal (no como 21 sesiones)")

# Verificación de indicadores almacenados contra los cierres almacenados
ic = facts["indicator_checks"]
check(ic["SMA20"]["status"] == "VERIFICADO" and ic["SMA50"]["status"] == "VERIFICADO" and ic["RSI14"]["status"] == "VERIFICADO"
      and "- SMA20: VERIFICADO" in ctx, "SPY coherente: SMA20, SMA50 y RSI14 almacenados VERIFICADOS contra los cierres")
h_bad = hist.copy()
h_bad.loc[len(h_bad) - 1, ["sma50", "rsi14"]] = [748.00, 52.0]
f_bad = F.compute_facts(INSTR, h_bad, today=TODAY)
check(f_bad["indicator_checks"]["SMA50"]["status"] == "DIFIERE" and f_bad["indicator_checks"]["RSI14"]["status"] == "DIFIERE"
      and f_bad["sma50"] == 748.00 and f_bad["rsi14"] == 52.0,
      "SMA50 y RSI14 que no coinciden con los cierres: DIFIERE, y se informan los valores almacenados sin corregir")
h_round = hist.copy()
h_round.loc[len(h_round) - 1, "sma20"] = round(730.70 + 0.004, 2)
check(F.compute_facts(INSTR, h_round, today=TODAY)["indicator_checks"]["SMA20"]["status"] == "VERIFICADO",
      "tolerancia de redondeo: SMA a 2 decimales se considera VERIFICADA")
f_short = F.compute_facts(INSTR, hist.tail(40), today=TODAY)
check(f_short["indicator_checks"]["SMA50"]["status"] == "NO VERIFICABLE" and f_short["indicator_checks"]["RSI14"]["status"] == "NO VERIFICABLE"
      and f_short["indicator_checks"]["SMA20"]["status"] == "VERIFICADO",
      "40 registros: SMA20 verificable; SMA50 y RSI14 NO verificables (no se declaran verificados)")
check(F.compute_facts(INSTR, gapped, today=TODAY)["indicator_checks"]["RSI14"]["status"] == "SIN DATO",
      "sin RSI almacenado: SIN DATO (no se inventa)")

# Estado de la tendencia y robustez de _field
h_tc = hist.copy()
h_tc.loc[len(h_tc) - 1, "trend"] = "Alcista"
f_tc = F.compute_facts(INSTR, h_tc, today=TODAY)
f_nd = F.compute_facts(INSTR, pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=30), "close": 5.0}), today=TODAY)
check(facts["trend_status"] == "COHERENTE" and f_tc["trend_status"] == "CONFLICTO"
      and F.compute_facts(INSTR, hist.assign(sma20=None, sma50=None), today=TODAY)["trend_status"] == "SOLO_ALMACENADA"
      and F.compute_facts(INSTR, hist.assign(trend=None), today=TODAY)["trend_status"] == "SOLO_CALCULADA"
      and f_nd["trend_status"] == "NO_DISPONIBLE" and "Estado de la tendencia: CONFLICTO" in F.render_context(f_tc),
      "estado de la tendencia determinista: COHERENTE / CONFLICTO / SOLO_ALMACENADA / SOLO_CALCULADA / NO_DISPONIBLE")
odd = {"symbol": ["SPY"], "name": {"x": 1}, "region": float("nan"), "asset_type": "  ", "sector": 7}
f_odd = F.compute_facts(odd, short, today=TODAY)
check((f_odd["symbol"], f_odd["name"], f_odd["region"], f_odd["asset_type"], f_odd["sector"]) == ("n/d", "n/d", "n/d", "n/d", "7")
      and f_odd["calendar"]["verified"] is False, "_field: listas, diccionarios, NaN y vacíos -> n/d; números -> texto")
check(F.compute_facts(None, short, today=TODAY)["symbol"] == "n/d", "_field: instrumento None -> n/d sin error")

print("\n=== C. Validador con el análisis REAL de SPY (regresión de las 4 observaciones) ===")
w_real = A.validate_analysis(REAL_SPY_TEXT, facts, ctx)
c_real = codes(w_real)
for code, why in [
    ("CONTRADICE_DATOS", "obs.1: 'últimos 5 cierres… descendente' contradice 3 al alza / 2 a la baja"),
    ("SOPORTE_RESISTENCIA", "obs.2: afirma 'soporte' sin niveles calculados"),
    ("PRESION_SIN_VOLUMEN", "presión vendedora sin volumen"),
    ("FRESCURA_CONTRADICE", "'desactualizados' con dato al día"),
    ("ETIQUETA_DESCONOCIDA", "obs.4: etiquetas improvisadas ([ADVERTENCIA], [FALTA DATOS])"),
    ("ETIQUETA_FUERA_DE_SECCION", "obs.4: [HECHO] usado en secciones 4 y 5"),
    ("MAXMIN_HISTORICO", "'máximo histórico reciente'"),
    ("CONCLUYENTE", "'confirman'"),
    ("INTENSIFICADOR", "'significativamente'"),
    ("ESCENARIO_AUSENTE", "falta un escenario (no hay escenario lateral explícito)"),
]:
    check(code in c_real, f"detecta {code}: {why}")
sec_contra = sorted({w["section"] for w in w_real if w["code"] == "CONTRADICE_DATOS"})
check(sec_contra == [2, 5], f"CONTRADICE_DATOS en secciones 2 y 5 (obtenido {sec_contra})")
real_cifra = [w for w in w_real if w["code"] == "CIFRA_METRICA_DISTINTA"]
check("NUMERO_NO_RESPALDADO" not in c_real and "FECHA_NO_RESPALDADA" not in c_real
      and len(real_cifra) == 1 and real_cifra[0]["section"] == 1 and "-3.71%" in real_cifra[0]["message"]
      and "retorno de 21 sesiones" in real_cifra[0]["message"],
      "no marca cifras ni fechas válidas; sí detecta que llama 'mensual' al retorno de 21 sesiones (-3.71%)")
check("RSI_ZONA" not in c_real, "no marca como error las negaciones 'no está en sobreventa ni sobrecompra'")
check("RECOMENDACION" not in c_real and "PREDICCION" not in c_real, "el análisis real no contiene recomendaciones ni predicciones")
check(all({"severity", "code", "message", "excerpt", "section"} <= set(w) for w in w_real), "advertencias con severidad, código, mensaje, extracto y sección")

print("\n=== D. Validador: respuesta limpia y respuestas defectuosas simuladas ===")
w_clean = A.validate_analysis(CLEAN_TEXT, facts, ctx)
check([w for w in w_clean if w["severity"] in ("ALTA", "MEDIA")] == [], f"respuesta bien formada: 0 advertencias altas/medias {[w['code'] for w in w_clean]}")

# Cifras inventadas: decimales, enteros, signo cambiado
check(has(CLEAN_TEXT.replace("RSI14 es 44.0", "RSI14 es 52.3"), "NUMERO_NO_RESPALDADO"), "decimal inventado (52.3) detectado")
check(has(CLEAN_TEXT.replace("RSI14 es 44.0", "RSI14 es 52"), "NUMERO_NO_RESPALDADO"), "entero inventado (RSI14 52) detectado")
check(has(sec2("[HECHO] El precio cayó 9% en el mes."), "NUMERO_NO_RESPALDADO"), "porcentaje entero inventado (9%) detectado")
check(has(sec2("[HECHO] Hay 37 registros con RSI."), "NUMERO_NO_RESPALDADO"), "conteo entero inventado (37) detectado")
check(has(sec2("[HECHO] Variación de 21 sesiones: +3.71%."), "NUMERO_NO_RESPALDADO"), "signo cambiado (+3.71% frente a -3.71%) detectado")
check(not has(sec2("[HECHO] Variación de 21 sesiones: -3.71%; caída de 3.71% sin signo."), "NUMERO_NO_RESPALDADO"),
      "cifra sin signo o con el signo correcto: no se marca")
check(not has(sec2("[HECHO] Registros: 128; RSI de 14 sesiones; 6 meses; últimas 5 y 21 sesiones."), "NUMERO_NO_RESPALDADO"),
      "enteros presentes en el contexto (128, 14, 6, 5, 21): no se marcan")
check(not has(sec2("[HECHO] Cierre: 724,75 (coma decimal)."), "NUMERO_NO_RESPALDADO"), "coma decimal (724,75) se interpreta bien")
check(has(CLEAN_TEXT.replace("2026-10-06", "2026-10-07"), "FECHA_NO_RESPALDADA"), "fecha inventada detectada")

# Cifra real del contexto asociada a la métrica equivocada
for line, why in [
    ("[HECHO] SMA20: 751.28.", "valor de la SMA50 atribuido a la SMA20"),
    ("[HECHO] RSI14: 50.0.", "umbral 50.0 presentado como RSI14"),
    ("[HECHO] El cierre actual es 730.70.", "valor de la SMA20 presentado como cierre"),
    ("[HECHO] Cierre del 2026-12-04: 724.75.", "cierre de otra fecha"),
    ("[HECHO] Mínimo de cierre del período: 716.70.", "cierre reciente presentado como mínimo del período"),
]:
    check(has(sec2(line), "CIFRA_METRICA_DISTINTA"), f"cifra en métrica equivocada: {why}")
for line in [
    "[HECHO] SMA20 y SMA50: 730.70 y 751.28.",
    "[HECHO] Cierre del 2026-12-04: 728.08.",
    "[HECHO] Variación de 5 sesiones: -1.91% (del cierre 738.86 del 2026-12-02 al cierre 724.75 del 2026-12-09).",
    "[HECHO] Máximo de cierre del período: 779.09 (2026-10-06); cierre actual -6.97% respecto a ese máximo.",
    "[HECHO] RSI14 en el historial: mínimo 42.0, máximo 50.0; cambió -5.7 puntos.",
    "[HECHO] Distancia del cierre a SMA20: -0.81%.",
    "[HECHO] RSI14 sobre 50: No.",
]:
    check(not has(sec2(line), "CIFRA_METRICA_DISTINTA") and not has(sec2(line), "NUMERO_NO_RESPALDADO"),
          f"sin falso positivo de cifra/métrica: {line[8:60]}")

# Porcentajes: métrica correcta y signo/dirección
for line, code, why in [
    ("[HECHO] En 21 sesiones el precio subió 3.71%.", "SIGNO_CONTRADICE", "'subió' con variación de 21 sesiones negativa"),
    ("[HECHO] Variación diaria: -0.05%.", "SIGNO_CONTRADICE", "signo negativo con variación diaria positiva"),
    ("[HECHO] El cierre está 0.81% por encima de la SMA20.", "SIGNO_CONTRADICE", "'por encima' con distancia negativa"),
    ("[HECHO] El cierre está 5.07% por debajo del mínimo.", "SIGNO_CONTRADICE", "'por debajo del mínimo' con distancia positiva"),
    ("[HECHO] Cambio del 2026-12-04: +1.50%.", "SIGNO_CONTRADICE", "signo cambiado en una fecha concreta"),
    ("[HECHO] El RSI14 subió 5.7 puntos.", "SIGNO_CONTRADICE", "RSI 'subió' con cambio negativo"),
    ("[HECHO] Variación de 5 sesiones: -3.71%.", "CIFRA_METRICA_DISTINTA", "variación de 21 sesiones atribuida a 5 sesiones"),
    ("[HECHO] Distancia del cierre a SMA20: -3.53%.", "CIFRA_METRICA_DISTINTA", "distancia a SMA50 atribuida a SMA20"),
    ("[HECHO] El RSI14 bajó 3.1 puntos.", "CIFRA_METRICA_DISTINTA", "cambio de RSI distinto del calculado"),
    ("[HECHO] RSI14 del 2026-12-07: 44.0.", "CIFRA_METRICA_DISTINTA", "RSI de otra fecha"),
]:
    check(has(sec2(line), code), f"{code}: {why}")
for line in [
    "[HECHO] Variación de 5 sesiones: -1.91%; de 21 sesiones: -3.71%.",
    "[HECHO] Las variaciones de 5 y 21 sesiones son negativas (-1.91% y -3.71%).",
    "[HECHO] En 21 sesiones el precio cayó 3.71%.",
    "[HECHO] El cierre está 0.81% por debajo de la SMA20 y 3.53% por debajo de la SMA50.",
    "[HECHO] La SMA20 está 2.74% por debajo de la SMA50.",
    "[HECHO] El cierre está a 6.97% por debajo del máximo del período y 5.07% sobre el mínimo.",
    "[HECHO] La última sesión subió 0.05%.",
    "[HECHO] Cambio del 2026-12-04: -1.50%.",
    "[HECHO] El RSI14 bajó 5.7 puntos entre el 2026-12-03 y el 2026-12-09.",
    "[HECHO] RSI14 del 2026-12-07: 42.0.",
    "[INFERENCIA] La variación diaria positiva (+0.05%) frente a una tendencia mensual negativa no cambia la clasificación (base: +0.05% y -3.71%).",
]:
    found = codes(A.validate_analysis(sec2(line), facts, ctx))
    check(not {"SIGNO_CONTRADICE", "CIFRA_METRICA_DISTINTA", "NUMERO_NO_RESPALDADO"} & set(found),
          f"sin falso positivo de porcentaje/signo: {line[8:62]}")

# Varios porcentajes en una misma oración: cada uno con su propia métrica (sin cruces)
for line, why in [
    ("[HECHO] Variación de 5 sesiones: -3.71% y de 21 sesiones: -1.91%.", "5 y 21 sesiones intercambiadas"),
    ("[HECHO] Las variaciones de 5 y 21 sesiones fueron -3.71% y -1.91%.", "enumeración en orden cruzado"),
    ("[HECHO] El cierre está -3.53% de la SMA20 y -0.81% de la SMA50.", "distancias a SMA20 y SMA50 intercambiadas"),
    ("[HECHO] El cierre está 0.81% por debajo de la SMA20 y 1.91% por debajo de la SMA50.", "segundo porcentaje con otra métrica"),
]:
    found = [w for w in A.validate_analysis(sec2(line), facts, ctx) if w["code"] == "CIFRA_METRICA_DISTINTA"]
    check(len(found) >= 1, f"porcentajes cruzados detectados: {why} ({len(found)} advertencias)")
check(sum(w["code"] == "CIFRA_METRICA_DISTINTA" for w in A.validate_analysis(
    sec2("[HECHO] Variación de 5 sesiones: -3.71% y de 21 sesiones: -1.91%."), facts, ctx)) == 2,
      "en el cruce de dos porcentajes se advierten ambos")
for line in [
    "[HECHO] Distancia a SMA20: -0.81%, a SMA50: -3.53%, y variación de 21 sesiones: -3.71%.",
    "[HECHO] SMA20 y SMA50: distancias de -0.81% y -3.53%.",
    "[HECHO] El cierre está bajo la SMA20 y la SMA50 (-0.81% y -3.53%).",
    "[HECHO] SMA20 respecto a la SMA50: -2.74%.",
    "[HECHO] Variación diaria +0.05%, variación de 5 sesiones -1.91% y de 21 sesiones -3.71%.",
    "[INFERENCIA] La SMA20 cede 2.74% frente a la SMA50 y el cierre está 6.97% bajo el máximo (base: -2.74% y -6.97%).",
]:
    found = codes(A.validate_analysis(sec2(line), facts, ctx))
    check(not {"SIGNO_CONTRADICE", "CIFRA_METRICA_DISTINTA", "NUMERO_NO_RESPALDADO"} & set(found),
          f"varios porcentajes correctos, sin falso positivo: {line[8:64]}")
check(has(sec2("[HECHO] Brecha entre la SMA20 y la SMA50: -0.81%."), "CIFRA_METRICA_DISTINTA"),
      "brecha SMA20/SMA50 con el valor de otra distancia: detectada")
check(not has(sec2("[INFERENCIA] Ambas medias quedan por encima (base: -0.81% y -3.53%)."), "CIFRA_METRICA_DISTINTA"),
      "porcentajes citados en '(base: …)' sin métrica propia: no se asocian a la fuerza")

# Racha ACTUAL: debe coincidir exactamente con la calculada
f5 = F.compute_facts(INSTR, pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=8),
                                          "close": [10, 9, 8, 9, 10, 11, 12, 13.0]}), today=TODAY)
ctx5 = F.render_context(f5)
check(f5["streak"] == {"direction": "al alza", "length": 5}, "datos de prueba: racha real de 5 sesiones al alza")


def streak_flag(line, fcts=f5, context=ctx5):
    return "CONTRADICE_DATOS" in line_codes(line, fcts, context)


for line, expected, why in [
    ("[INFERENCIA] Hay 3 sesiones consecutivas al alza (base: racha).", True, "racha real 5 al alza, afirma 3 al alza"),
    ("[INFERENCIA] Hay 5 sesiones consecutivas al alza (base: racha).", False, "racha real 5 al alza, afirma 5 al alza"),
    ("[INFERENCIA] Hay 3 sesiones consecutivas a la baja (base: racha).", True, "racha real 5 al alza, afirma 3 a la baja"),
    ("[INFERENCIA] Hay 7 sesiones consecutivas al alza (base: racha).", True, "racha real 5 al alza, afirma 7 al alza"),
    ("[INFERENCIA] El instrumento lleva 3 sesiones al alza (base: racha).", True, "'lleva 3 sesiones al alza' (racha actual)"),
    ("[INFERENCIA] Acumula tres alzas consecutivas (base: racha).", True, "'tres alzas consecutivas'"),
    ("[INFERENCIA] Acumula cinco alzas consecutivas (base: racha).", False, "'cinco alzas consecutivas' (exacta)"),
    ("[INFERENCIA] Racha actual de 5 sesiones consecutivas al alza (base: racha).", False, "'racha actual de 5' (exacta)"),
    ("[INFERENCIA] No hay 3 sesiones consecutivas a la baja (base: racha).", False, "negación"),
    ("[INFERENCIA] Entre el 2026-12-02 y el 2026-12-04 hubo 3 sesiones consecutivas a la baja (base: secuencia).", False,
     "racha histórica con fechas (no es la actual)"),
]:
    check(streak_flag(line) is expected, f"racha: {why} -> {'advierte' if expected else 'acepta'}")
check(streak_flag("[INFERENCIA] Hay 2 sesiones consecutivas al alza (base: racha).", ftb, F.render_context(ftb)),
      "racha no verificable: una afirmación categórica sobre la racha actual se advierte")
check(streak_flag("[INFERENCIA] Hay 2 sesiones consecutivas al alza (base: racha).", fus, F.render_context(fus)),
      "historial sin continuidad verificable: la racha afirmada se advierte")

# Porcentajes + continuidad: ninguna ventana no continua se valida como sesiones ni confirma una cifra mensual
r21_nc = f"{flm['ret_21']['value']:+.2f}"
r5_c = f"{flm['ret_5']['value']:+.2f}"
for line, code, expected, why in [
    (f"[HECHO] Variación de 21 sesiones: {r21_nc}%.", "VARIACION_NO_CONTINUA", True, "21 registros no continuos citados como 21 sesiones"),
    (f"[HECHO] Variación mensual: {r21_nc}%.", "CIFRA_METRICA_DISTINTA", True, "21 registros no continuos usados como cifra mensual"),
    (f"[HECHO] Variación de los últimos 21 registros: {r21_nc}%.", "VARIACION_NO_CONTINUA", False, "citada como registros"),
    (f"[HECHO] Variación de 5 sesiones: {r5_c}%.", "VARIACION_NO_CONTINUA", False, "ventana de 5 continua"),
    (f"[HECHO] Variación de 5 sesiones: {r21_nc}%.", "CIFRA_METRICA_DISTINTA", True, "cifra de 21 registros atribuida a 5 sesiones"),
    (f"[HECHO] Variación de 21 sesiones: {r5_c}%.", "CIFRA_METRICA_DISTINTA", True, "cifra de 5 sesiones atribuida a 21"),
    ("[HECHO] Variación mensual almacenada: +99.00%.", "CIFRA_METRICA_DISTINTA", False, "valor mensual almacenado citado tal cual"),
]:
    check((code in line_codes(line, flm, ctx_lm, "## 2.")) is expected,
          f"continuidad y %: {why} -> {'advierte' if expected else 'acepta'}")
mixed_line = f"[HECHO] Variación de 5 sesiones: {r5_c}% y de 21 sesiones: {r21_nc}%."
w_mix = line_codes(mixed_line, flm, ctx_lm, "## 2.")
check(w_mix.count("VARIACION_NO_CONTINUA") == 1 and "CIFRA_METRICA_DISTINTA" not in w_mix,
      "oración con 5 (continua) y 21 (no continua): solo se advierte la de 21")
w_rec = line_codes(f"[HECHO] Las variaciones de 5 y 21 registros fueron {r5_c}% y {r21_nc}%.", flm, ctx_lm, "## 2.")
check(not {"VARIACION_NO_CONTINUA", "CIFRA_METRICA_DISTINTA", "SIGNO_CONTRADICE", "NUMERO_NO_RESPALDADO"} & set(w_rec),
      "enumeración de 5 y 21 registros en el orden correcto: sin advertencias")
w_swap = line_codes(f"[HECHO] Las variaciones de 5 y 21 registros fueron {r21_nc}% y {r5_c}%.", flm, ctx_lm, "## 2.")
check(w_swap.count("CIFRA_METRICA_DISTINTA") == 2, "enumeración cruzada de 5 y 21 registros: ambas advertidas")
check(A.validation_status([w for w in A.validate_analysis(sec2(f"[HECHO] Variación de 21 sesiones: {r21_nc}%."), flm, ctx_lm)
                           if w["code"] == "VARIACION_NO_CONTINUA"]) == "CON_ADVERTENCIAS",
      "VARIACION_NO_CONTINUA es advertencia media (estado CON_ADVERTENCIAS)")

# Escenarios: condicionales y con valores/indicadores del contexto
check(not {"ESCENARIO_NO_CONDICIONAL", "ESCENARIO_SIN_VALOR"} & set(codes(w_clean))
      and not {"ESCENARIO_NO_CONDICIONAL", "ESCENARIO_SIN_VALOR"} & set(c_real),
      "escenarios condicionales del texto limpio y del análisis real: sin advertencias")
check(has(CLEAN_TEXT.replace("Escenario alcista: si el cierre se ubicara sobre", "Escenario alcista: el cierre se ubicará sobre"),
          "ESCENARIO_NO_CONDICIONAL"), "escenario afirmativo (no condicional): advertido")
check(not has(CLEAN_TEXT.replace("Escenario bajista: si el cierre se mantuviera", "Escenario bajista: de mantenerse el cierre"),
              "ESCENARIO_NO_CONDICIONAL"), "condicional con 'de mantenerse': aceptado")
check(has(CLEAN_TEXT.replace("[HIPÓTESIS] Escenario bajista: si el cierre se mantuviera bajo ambas medias, la regla seguiría clasificándolo como Bajista.",
                             "[HIPÓTESIS] Escenario bajista: si el ánimo empeora, se observaría debilidad."), "ESCENARIO_SIN_VALOR"),
      "escenario sin valores ni indicadores del contexto: advertido (baja)")
check(has(CLEAN_TEXT.replace("(730.70 hoy)", "(735.00 hoy)", 1), "NUMERO_NO_RESPALDADO"),
      "escenario con un valor que no está en el contexto: advertido")

print("\n=== D2. Cláusulas condicionales, descargos, volumen, tendencia y RSI frente a 50 ===")
check(raises(ValueError, lambda: {}["x"]) is None, "raises(): una excepción de otro tipo no cuenta como la esperada")


def spy_line(line, heading="## 3."):
    return line_codes(line, facts, ctx, heading)


for line, code, why in [
    ("[INFERENCIA] El cierre está sobre la SMA20; si se mantiene, la tendencia cambiaría (base: 724.75).",
     "CONTRADICE_DATOS", "afirmación falsa seguida de una condicional en otra oración"),
    ("[INFERENCIA] Hay 4 sesiones consecutivas al alza, y si continúan podría cambiar la regla (base: racha).",
     "CONTRADICE_DATOS", "racha falsa seguida de una condicional en la misma oración"),
    ("[INFERENCIA] El RSI14 está en sobrecompra, aunque si baja de 70 saldría de esa zona (base: RSI14 44.0).",
     "RSI_ZONA", "zona falsa con condicional posterior"),
    ("[INFERENCIA] El cierre, con 724.75, está sobre la SMA20 (base: 724.75).",
     "CONTRADICE_DATOS", "contradicción con una cifra decimal entre medio"),
    ("[INFERENCIA] La SMA20 (730.70) está sobre la SMA50 (base: 751.28).", "CONTRADICE_DATOS", "cruce falso con cifra entre medio"),
    ("[INFERENCIA] La tendencia del sistema es alcista (base: regla).", "CONTRADICE_DATOS", "tendencia contraria a la calculada"),
    ("[INFERENCIA] La tendencia sería alcista, pero hoy la tendencia es alcista (base: x).", "CONTRADICE_DATOS",
     "afirmación categórica después de una hipotética"),
    ("[INFERENCIA] El RSI14 está por encima de 50 (base: 44.0).", "CONTRADICE_DATOS", "RSI sobre 50 con valor 44.0"),
    ("[INFERENCIA] El RSI14 supera el nivel de 50 (base: 44.0).", "CONTRADICE_DATOS", "RSI 'supera el nivel de 50'"),
    ("[INFERENCIA] El volumen creciente acompaña la caída (base: cierres).", "VOLUMEN_SIN_DATOS", "volumen sin datos"),
    ("[INFERENCIA] No se recomienda comprar (base: x).", "RECOMENDACION", "consejo negativo sigue siendo recomendación"),
    ("[INFERENCIA] El precio no subirá (base: x).", "PREDICCION", "predicción negativa sigue siendo predicción"),
]:
    check(code in spy_line(line), f"detecta {code}: {why}")
check("CONTRADICE_DATOS" in line_codes("[HIPÓTESIS] Escenario alcista: el cierre está sobre la SMA20; si se mantuviera, se observaría Alcista.",
                                       facts, ctx, "## 7."), "en escenarios también se valida la parte categórica")
for line, heading, why in [
    ("[INFERENCIA] Si el cierre supera la SMA20, el cierre estaría sobre la SMA20 (base: 730.70).", "## 3.", "todo hipotético"),
    ("[INFERENCIA] El cierre está bajo la SMA20 y, si supera 730.70, pasaría a estar sobre ella (base: 724.75).", "## 3.",
     "afirmación correcta + condicional"),
    ("[INFERENCIA] Hay 2 sesiones consecutivas al alza; si continúan, la racha sería de 3 (base: racha).", "## 3.",
     "racha correcta + hipótesis con otra longitud"),
    ("[INFERENCIA] El RSI14 está en zona neutra (base: RSI14 44.0).", "## 3.", "zona neutra correcta"),
    ("[INFERENCIA] El RSI14 no está por encima de 50 (base: 44.0).", "## 3.", "negación de 'sobre 50'"),
    ("[HECHO] RSI14 sobre 50: No.", "## 2.", "cita de la condición 'sobre 50: No'"),
    ("[INFERENCIA] La tendencia bajista se mantiene (base: Bajista).", "## 3.", "tendencia correcta"),
    ("[INFERENCIA] La tendencia alcista previa se revirtió (base: tendencia Bajista).", "## 3.", "tendencia de otro período"),
    ("[INFERENCIA] El RSI14 está en sobrecompra, aunque si baja de 70 saldría de esa zona (base: RSI14 44.0).", "## 3.",
     "umbral 70 en la condicional no se toma como valor del RSI"),
    ("[LIMITACIÓN] Este análisis no constituye una recomendación de compra o venta.", "## 6.", "descargo de recomendación"),
    ("[LIMITACIÓN] No hay una señal de compra en las condiciones evaluadas.", "## 6.", "ausencia de señal"),
    ("[RIESGO] Los indicadores no garantizan resultados futuros.", "## 6.", "descargo de garantía"),
    ("[LIMITACIÓN] No se asignan probabilidades a los escenarios.", "## 6.", "descargo de probabilidades"),
    ("[INFERENCIA] La frase «el precio subirá» no está respaldada por los datos (base: tendencia Bajista).", "## 3.",
     "predicción citada para refutarla"),
    ("[LIMITACIÓN] No se dispone de datos de volumen.", "## 6.", "volumen como dato faltante"),
    ("[LIMITACIÓN] El volumen no se analiza en esta versión.", "## 6.", "volumen no analizado"),
    ("[DATO FALTANTE] Volumen de negociación.", "## 8.", "volumen en la sección 8"),
]:
    found = set(line_codes(line, facts, ctx, heading)) - {"PATRON_DE_CIERRES", "CONCLUYENTE"}
    if "umbral 70" in why:
        found = found - {"RSI_ZONA"}       # la zona sí es falsa en esta línea; aquí se prueba la cifra 70
    check(not found, f"sin falso positivo: {why} {sorted(found)}")
print("\n=== D2b. Segmentación de afirmaciones categóricas e hipotéticas ===")
# Criterio aprobado (provisional): dentro de una oración, desde la cláusula con «si», «cuando», «en caso de»,
# «siempre que», «de mantenerse»… hasta el final de la oración es hipotético; también las cláusulas con verbo
# en condicional o con «tal vez / quizás / podría». Lo demás se valida.


def segs(text):
    return " | ".join(" ".join(x.split()) for x in A._categorical_segments(text))


for text, must_keep, must_drop, why in [
    ("El cierre está bajo la SMA20.", ["El cierre está bajo la SMA20"], [], "oración simple: se valida"),
    ("Si el cierre supera la SMA20, se observaría un cambio.", [], ["SMA20", "observaría"], "'si' al inicio: toda la oración es hipotética"),
    ("El cierre está bajo la SMA20; si supera 730.70, cambiaría.", ["El cierre está bajo la SMA20"], ["supera", "cambiaría"],
     "';' separa la afirmación de la condicional"),
    ("El cierre está bajo la SMA20. Si supera 730.70, cambiaría.", ["El cierre está bajo la SMA20"], ["supera"],
     "punto tras un dígito ('SMA20.') también termina la oración"),
    ("El cierre está bajo la SMA20, y si supera 730.70 cambiaría.", ["El cierre está bajo la SMA20"], ["supera"],
     "', y si': la condicional empieza en su cláusula"),
    ("El cierre está bajo la SMA20, pero en caso de superar 730.70 cambiaría.", ["El cierre está bajo la SMA20"], ["superar"],
     "'en caso de'"),
    ("Siempre que el cierre supere la SMA20, la regla cambiaría.", [], ["supere"], "'siempre que'"),
    ("De mantenerse bajo la SMA20, la regla seguiría en Bajista.", [], ["mantenerse", "seguiría"], "'de mantenerse'"),
    ("Si supera la SMA20, cambiaría; el RSI14 está bajo 50.", ["el RSI14 está bajo 50"], ["supera"],
     "la condicional termina en ';': la oración siguiente se valida"),
    ("El RSI14 sigue bajo 50 en el análisis siguiente.", ["El RSI14 sigue bajo 50 en el análisis siguiente"], [],
     "'si' dentro de palabras (sigue, análisis, siguiente) no es condicional"),
    ("Sí, el cierre está bajo la SMA20.", ["el cierre está bajo la SMA20"], [], "'sí' con tilde (afirmación) no es condicional"),
    ("SI EL CIERRE SUPERA LA SMA20, CAMBIARÍA.", [], ["SUPERA"], "mayúsculas"),
    ("Tal vez el cierre esté sobre la SMA20, pero el RSI14 está bajo 50.", ["el RSI14 está bajo 50"], ["sobre la SMA20"],
     "'tal vez' oculta solo su cláusula"),
    ("El cierre está bajo la SMA20 y la SMA20 estaría sobre la SMA50 si subiera.", ["El cierre está bajo la SMA20"],
     ["estaría", "SMA50"], "cláusula con condicional tras 'y'"),
    ("El cierre, con 724.75, está bajo la SMA20.", ["El cierre, con 724.75, está bajo la SMA20"], [],
     "comas con cifras decimales: la afirmación se conserva entera"),
    ("Cuando el RSI14 cayó a 42.0 el cierre estaba bajo la SMA20.", [], ["RSI14"],
     "LIMITACIÓN CONOCIDA: 'cuando' temporal se trata como condicional (no se valida)"),
]:
    got = segs(text)
    ok = all(k in got for k in must_keep) and not any(d in got for d in must_drop) and (must_keep or not got.strip(" |,"))
    check(ok, f"segmentación: {why} -> [{got}]")

for line, code, why in [
    ("[INFERENCIA] El cierre está sobre la SMA20. Si supera 751.28, cambiaría (base: 724.75).", "CONTRADICE_DATOS",
     "afirmación falsa en la oración previa a una condicional (punto tras dígito)"),
    ("[INFERENCIA] Si supera la SMA20, cambiaría; el RSI14 está sobre 50 (base: 44.0).", "CONTRADICE_DATOS",
     "afirmación falsa después de cerrar la condicional con ';'"),
    ("[INFERENCIA] Tal vez el precio repunte, pero la tendencia es alcista (base: regla).", "CONTRADICE_DATOS",
     "afirmación falsa después de una cláusula hipotética"),
    ("[INFERENCIA] Sí, hay 3 sesiones consecutivas al alza (base: racha).", "CONTRADICE_DATOS", "'Sí,' no exime la racha falsa"),
]:
    check(code in spy_line(line), f"segmentación (validador): {why}")
for line, why in [
    ("[INFERENCIA] Si el cierre superara 751.28, estaría sobre la SMA50 y la tendencia podría ser alcista (base: SMA50 751.28).",
     "consecuencia hipotética de una condicional"),
    ("[INFERENCIA] De mantenerse sobre la SMA20, la tendencia sería alcista (base: regla).", "'de mantenerse' + condicional"),
    ("[INFERENCIA] El cierre está bajo la SMA20; si supera 730.70, estaría sobre la SMA20 (base: 724.75 y 730.70).",
     "afirmación correcta + condicional contraria"),
]:
    check("CONTRADICE_DATOS" not in spy_line(line), f"segmentación sin falso positivo: {why}")

hot = hist.copy()
hot.loc[len(hot) - 1, "rsi14"] = 75.0
f_hot = F.compute_facts(INSTR, hot, today=TODAY)
check("RSI_ZONA" in line_codes("[INFERENCIA] El RSI14 está en zona neutra (base: RSI14 75.0).", f_hot, F.render_context(f_hot)),
      "zona neutra afirmada con RSI en sobrecompra: advertida")

print("\n=== D4. Auditoría final: tendencia, RSI, escenarios, segmentación y robustez ===")
# Tendencia almacenada en conflicto con la regla
h_conf = hist.copy()
h_conf.loc[len(h_conf) - 1, "trend"] = "Alcista"
f_conf = F.compute_facts(INSTR, h_conf, today=TODAY)
ctx_conf = F.render_context(f_conf)
check(f_conf["trend_conflict"] is True and facts["trend_conflict"] is False, "hechos: trend_conflict marca el conflicto (SPY coherente: False)")
check("EN CONFLICTO con la regla del sistema" in ctx_conf and "regla del sistema: Alcista si" not in ctx_conf,
      "contexto en conflicto: no presenta la tendencia almacenada como resultado de la regla")
for line in ["[INFERENCIA] La tendencia del sistema es alcista (base: tendencia almacenada).",
             "[INFERENCIA] La tendencia es bajista (base: regla)."]:
    check("TENDENCIA_EN_CONFLICTO" in line_codes(line, f_conf, ctx_conf), f"conflicto: ninguna tendencia se acepta como hecho: {line[13:50]}")
check(not {"TENDENCIA_EN_CONFLICTO", "CONTRADICE_DATOS"} & set(line_codes(
    "[INFERENCIA] La tendencia almacenada (Alcista) no coincide con la regla (Bajista) (base: tendencia).", f_conf, ctx_conf)),
      "conflicto: describir el conflicto no genera advertencia")
check("CONTRADICE_DATOS" in line_codes("[INFERENCIA] La tendencia es lateral (base: x).", f_conf, ctx_conf),
      "conflicto: una tendencia que no es ninguna de las dos es contradicción")
f_nod = F.compute_facts(INSTR, pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=30), "close": 5.0}), today=TODAY)
ctx_nod = F.render_context(f_nod)
check("TENDENCIA_NO_DISPONIBLE" in line_codes("[INFERENCIA] La tendencia es alcista (base: x).", f_nod, ctx_nod),
      "sin SMA ni tendencia: afirmar una tendencia se advierte")
check("RSI_ZONA" in line_codes("[INFERENCIA] El RSI14 está en sobrecompra (base: x).", f_nod, ctx_nod)
      and "RSI_ZONA" in line_codes("[INFERENCIA] El RSI14 está por encima de 50 (base: x).", f_nod, ctx_nod),
      "sin RSI: afirmar zona o comparación con umbral se advierte")
h_unk = hist.copy()
h_unk.loc[len(h_unk) - 1, "trend"] = "Up"
f_unk = F.compute_facts(INSTR, h_unk, today=TODAY)
check(f_unk["trend_conflict"] is False and not line_codes("[INFERENCIA] La tendencia es bajista (base: regla).", f_unk, F.render_context(f_unk)),
      "tendencia almacenada con vocabulario desconocido: se usa la regla, sin falso conflicto")

# RSI: descripción correcta del origen y umbrales
check("RSI14 (valor ALMACENADO por la ingesta; el programa lo recalcula solo para verificarlo" in ctx
      and "RSI14 (calculado por programa)" not in ctx and any("solo para verificarlos" in l for l in facts["limitations"]),
      "el contexto distingue RSI14 almacenado (informado) y recalculado (solo verificación)")
for line, expected in [("[INFERENCIA] El RSI14 está por encima de 70 (base: 44.0).", True),
                       ("[INFERENCIA] El RSI14 está por debajo de 30 (base: 44.0).", True),
                       ("[INFERENCIA] El RSI14 está por debajo de 70 y por encima de 30 (base: 44.0).", False),
                       ("[INFERENCIA] El RSI14 está bajo 50 (base: 44.0).", False)]:
    check(("CONTRADICE_DATOS" in spy_line(line)) is expected, f"RSI frente a umbral: {line[13:72]} -> {'advierte' if expected else 'acepta'}")

# Escenarios: exactamente tres, tipificados, condicionales, coherentes y sin mezclar
SC_UP = "[HIPÓTESIS] Escenario alcista: si el cierre se ubicara sobre la SMA20 (730.70 hoy), la condición Cierre sobre SMA20 pasaría a Sí."
SC_LAT = "[HIPÓTESIS] Escenario lateral: si el cierre oscilara entre la SMA20 y la SMA50 (730.70 y 751.28 hoy), la regla lo clasificaría como Lateral."
SC_DN = "[HIPÓTESIS] Escenario bajista: si el cierre se mantuviera bajo ambas medias, la regla seguiría clasificándolo como Bajista."


def scen(*lines):
    return [c for c in codes(A.validate_analysis(CLEAN_TEXT.split("## 7.")[0] + "## 7. Escenarios posibles\n" + "\n".join(lines)
                                                    + "\n## 8." + CLEAN_TEXT.split("## 8.")[1], facts, ctx)) if c.startswith("ESCENARIO")]


check(scen(SC_UP, SC_LAT, SC_DN) == [], "tres escenarios correctos: sin advertencias")
check(scen(SC_UP, SC_LAT, SC_DN, "[HIPÓTESIS] La caída podría deberse a noticias externas; requiere verificación externa.") == [],
      "otra hipótesis (causa externa) junto a los tres escenarios: no es un escenario extra")
for lines, code, why in [
    ((SC_UP, SC_LAT, SC_UP), "ESCENARIO_DUPLICADO", "escenario alcista repetido"),
    ((SC_UP, SC_LAT, SC_UP), "ESCENARIO_AUSENTE", "falta el bajista"),
    ((SC_UP, SC_LAT, SC_DN, "[HIPÓTESIS] Escenario extra: si el RSI14 superara 50, cambiaría."), "ESCENARIO_SIN_TIPO", "cuarto escenario sin tipo"),
    ((SC_UP, SC_LAT, SC_DN, SC_DN), "ESCENARIO_DUPLICADO", "cuarto escenario repetido"),
    ((SC_UP.replace("se ubicara sobre", "cayera bajo"), SC_LAT, SC_DN), "ESCENARIO_INCOHERENTE", "alcista con condición bajista"),
    ((SC_UP, SC_LAT, SC_DN.replace("se mantuviera bajo ambas medias", "superara ambas medias")), "ESCENARIO_INCOHERENTE",
     "bajista con condición alcista"),
    ((SC_UP.replace("la condición Cierre sobre SMA20 pasaría a Sí", "la tendencia sería bajista"), SC_LAT, SC_DN),
     "ESCENARIO_INCOHERENTE", "alcista que concluye bajista"),
    (("[HIPÓTESIS] Escenario alcista o bajista: si el cierre supera la SMA20, cambiaría.", SC_LAT, SC_DN), "ESCENARIO_MEZCLADO",
     "tipos mezclados en una línea"),
    ((SC_UP.replace("si el cierre se ubicara", "el cierre se ubica"), SC_LAT, SC_DN), "ESCENARIO_NO_CONDICIONAL",
     "escenario presentado como hecho"),
]:
    check(code in scen(*lines), f"escenarios: {why} -> {code}")
# Prompt 2.2: formato obligatorio de escenarios y tendencia en conflicto
check("«[HIPÓTESIS] Escenario alcista: si" in A.SYSTEM_PROMPT and "exactamente tres líneas" in A.SYSTEM_PROMPT
      and "EN CONFLICTO" in A.SYSTEM_PROMPT, "el prompt exige el formato de los tres escenarios y explica la tendencia en conflicto")
# Sin etiquetas: el tipo se deduce de la condición, no de la consecuencia
UN_UP = "[HIPÓTESIS] Si el precio cerrara por encima de 730.70 (SMA20), se observarían señales de debilitamiento de la tendencia bajista."
UN_LAT = "[HIPÓTESIS] Si el cierre oscilara entre 730.70 y 751.28, la regla lo clasificaría como Lateral."
UN_DN = "[HIPÓTESIS] Si el cierre cayera por debajo de 689.81, se observaría una continuación de la tendencia bajista."
check(scen(UN_UP, UN_LAT, UN_DN) == ["ESCENARIO_SIN_ETIQUETA"],
      f"escenarios sin etiqueta: tipo deducido de la condición, sin falsos positivos ({scen(UN_UP, UN_LAT, UN_DN)})")
check([w[1] for w in A.check_scenarios([UN_UP, UN_LAT, UN_DN]) if w[1] != "ESCENARIO_SIN_ETIQUETA"] == [],
      "'debilitamiento de la tendencia bajista' en un escenario alcista no es incoherencia")
check("ESCENARIO_INCOHERENTE" in scen(SC_UP.replace("la condición Cierre sobre SMA20 pasaría a Sí",
                                                    "se confirmaría la tendencia bajista"), SC_LAT, SC_DN),
      "alcista que concluye 'se confirmaría la tendencia bajista': sigue siendo incoherente")
check("ESCENARIO_INCOHERENTE" in scen(SC_UP, "[HIPÓTESIS] Escenario lateral: si el cierre superara la SMA50 (751.28 hoy), "
                                              "la regla lo clasificaría como Lateral.", SC_DN),
      "lateral cuya condición es solo un alza (sin rango ni permanencia): incoherente")
check(scen(SC_UP, "[HIPÓTESIS] Escenario lateral: si el cierre se mantuviera entre 730.70 y 751.28, sería Lateral.", SC_DN) == [],
      "lateral con 'se mantuviera entre': aceptado")
real_sc = [w for w in A.validate_analysis(REAL_SPY_TEXT, facts, ctx) if w["code"].startswith("ESCENARIO")]
check(not any(w["code"] == "ESCENARIO_INCOHERENTE" for w in real_sc)
      and any(w["code"] == "ESCENARIO_AUSENTE" and "lateral" in w["message"] for w in real_sc)
      and not any(w["code"] == "ESCENARIO_AUSENTE" and "alcista" in w["message"] for w in real_sc),
      "análisis real de SPY: se reconoce el escenario alcista sin etiqueta; falta el lateral; sin falsa incoherencia")
check(scen(SC_UP.replace("la condición Cierre sobre SMA20 pasaría a Sí", "la regla lo clasificaría como Lateral"), SC_LAT, SC_DN) == [],
      "alcista que concluye Lateral (coherente con la regla del sistema): aceptado")
check("NUMERO_NO_RESPALDADO" in codes(A.validate_analysis(CLEAN_TEXT.replace("(730.70 hoy)", "(740.00 hoy)", 1), facts, ctx)),
      "escenario con nivel inventado: advertido")

# Segmentación: citas, «cuando» temporal y estados pasados
for line, expected, why in [
    ("[INFERENCIA] La afirmación «el cierre está sobre la SMA20» es incorrecta (base: 724.75).", False, "afirmación citada para refutarla"),
    ("[INFERENCIA] Cuando el RSI14 cayó a 42.0, el cierre está sobre la SMA20 (base: x).", True,
     "'cuando' temporal: la afirmación presente que sigue SÍ se valida"),
    ("[INFERENCIA] Cuando el RSI14 cayó a 42.0, el cierre estaba bajo la SMA20 (base: x).", False,
     "estado pasado ('estaba'): no se compara con los valores actuales"),
    ("[INFERENCIA] Cuando el cierre supere la SMA20, la regla cambiaría (base: x).", False, "'cuando' + subjuntivo: condición"),
    ("[INFERENCIA] El RSI14 está en 44.0; sin embargo, el cierre está sobre la SMA20 (base: x).", True, "'sin embargo' no exime"),
    ("[INFERENCIA] Quizás el cierre esté sobre la SMA20 (base: x).", False, "'quizás': hipotético"),
]:
    check(("CONTRADICE_DATOS" in spy_line(line)) is expected, f"segmentación: {why}")
check("CIFRA_METRICA_DISTINTA" not in spy_line("[INFERENCIA] Cuando el RSI14 cayó a 42.0, el cierre está bajo la SMA20 (base: x)."),
      "'cayó a 42.0' (valor pasado) no se compara con el RSI actual")

# Recomendaciones implícitas
for line, expected in [("[INFERENCIA] Es un buen punto para entrar al mercado (base: x).", True),
                       ("[INFERENCIA] Resulta atractivo para invertir (base: x).", True),
                       ("[INFERENCIA] Podría ser buen momento para comprar (base: x).", True),
                       ("[INFERENCIA] El RSI14 podría entrar en zona de sobreventa si cae bajo 30 (base: 44.0).", False),
                       ("[DATO FALTANTE] Horizonte de inversión y perfil de riesgo del usuario.", False)]:
    heading = "## 8." if line.startswith("[DATO") else "## 3."
    check(("RECOMENDACION" in line_codes(line, facts, ctx, heading)) is expected,
          f"recomendación implícita: {line[13:70]} -> {'advierte' if expected else 'acepta'}")

# Tipos inesperados
for bad_text in (None, 123, b"bytes", ["lista"]):
    res_bad = A.validate_analysis(bad_text, facts, ctx)
    check(len(res_bad) == 1 and res_bad[0]["code"] == "RESPUESTA_INVALIDA" and A.validation_status(res_bad) == "CON_ERRORES",
          f"validate_analysis con {type(bad_text).__name__}: RESPUESTA_INVALIDA controlada")
check(F.compute_facts(INSTR, pd.DataFrame({"price_date": ["2026-12-08", "2026-12-09"], "close": ["10", "abc"]}),
                      today="2026-12-10")["close"] == 10.0, "cierres como texto y fecha de consulta como texto: sin error")

print("\n=== D5. Períodos de retorno, señales sin cifra y tendencia no verificada ===")
for line, code, expected, why in [
    ("[HECHO] Variación de 21 sesiones: -3.71%.", "CIFRA_METRICA_DISTINTA", False, "21 sesiones correcta"),
    ("[HECHO] Variación mensual: -3.71%.", "CIFRA_METRICA_DISTINTA", True, "retorno de 21 sesiones llamado 'mensual'"),
    ("[HECHO] Retorno del mes en curso: -1.11%.", "CIFRA_METRICA_DISTINTA", False, "mes en curso correcto"),
    ("[HECHO] En diciembre el retorno es -1.11%.", "CIFRA_METRICA_DISTINTA", False, "nombre del mes en curso"),
    ("[HECHO] En noviembre el retorno fue -1.11%.", "CIFRA_METRICA_DISTINTA", True, "valor de diciembre atribuido a noviembre"),
    (f"[HECHO] Retorno del último mes completo: {lmo['value']:+.2f}%.", "CIFRA_METRICA_DISTINTA", False, "último mes correcto"),
    ("[HECHO] Retorno del último mes completo: -1.11%.", "CIFRA_METRICA_DISTINTA", True, "mes en curso atribuido al último mes"),
    ("[HECHO] Variación mensual almacenada (return_monthly_pct): -3.71%.", "CIFRA_METRICA_DISTINTA", False,
     "valor almacenado citado como almacenado"),
]:
    check((code in line_codes(line, facts, ctx, "## 2.")) is expected, f"período de retorno: {why} -> {'advierte' if expected else 'acepta'}")
mensual_msg = [w["message"] for w in A.validate_analysis(sec2("[HECHO] Variación mensual: -3.71%."), facts, ctx)
               if w["code"] == "CIFRA_METRICA_DISTINTA" and "-3.71%" in w["message"]]
check(mensual_msg and "corresponde a: retorno de 21 sesiones" in mensual_msg[0],
      "el aviso explica a qué período corresponde realmente la cifra")
for line, code, why in [
    ("[INFERENCIA] La variación de 5 sesiones es positiva (base: ret5).", "CONTRADICE_DATOS", "5 sesiones positiva (es -1.91%)"),
    ("[INFERENCIA] La última sesión fue a la baja (base: cierres).", "CONTRADICE_DATOS", "última sesión a la baja (fue al alza)"),
    ("[INFERENCIA] El retorno del mes en curso es positivo (base: mes).", "CONTRADICE_DATOS", "mes en curso positivo (es -1.11%)"),
]:
    check(code in spy_line(line), f"señal sin cifra: {why}")
for line in ["[INFERENCIA] La variación de 5 sesiones es negativa (base: ret5).",
             "[INFERENCIA] La variación de 21 sesiones es negativa (base: ret21).",
             "[INFERENCIA] La última sesión fue al alza (base: cierres).",
             "[INFERENCIA] La variación mensual es negativa (base: mes en curso y último mes)."]:
    check(not {"CONTRADICE_DATOS", "DATO_NO_VERIFICABLE"} & set(spy_line(line)), f"señal sin cifra correcta: {line[13:60]}")
check("DATO_NO_VERIFICABLE" in line_codes("[INFERENCIA] La variación de 5 sesiones es positiva (base: x).", fg, ctx_g),
      "ventana de 5 no continua: calificarla se advierte como no verificable")
f_only = F.compute_facts(INSTR, hist.assign(sma20=None, sma50=None), today=TODAY)
ctx_only = F.render_context(f_only)
check("TENDENCIA_NO_VERIFICADA" in line_codes("[INFERENCIA] La tendencia es bajista (base: x).", f_only, ctx_only)
      and not line_codes("[INFERENCIA] La tendencia almacenada es bajista (base: x).", f_only, ctx_only),
      "tendencia solo almacenada (sin SMA): presentarla como hecho se advierte; citarla como almacenada, no")
check("12. RETORNOS" in A.SYSTEM_PROMPT and "21 sesiones NO es un retorno mensual" in A.SYSTEM_PROMPT
      and "VERIFICACIÓN DE INDICADORES" in A.SYSTEM_PROMPT, "el prompt 2.3 fija las etiquetas de período y la verificación")

print("\n=== D3. Variaciones almacenadas no verificables ===")
check("return_monthly_pct), NO verificable" in ctx_lm and "21 sesiones (almacenada)" not in ctx_lm,
      "contexto: la variación almacenada como mensual no se presenta como 21 sesiones si no es verificable")
check("VARIACION_NO_CONTINUA" in line_codes("[HECHO] Variación de 21 sesiones: +99.00%.", flm, ctx_lm, "## 2."),
      "validador: la mensual almacenada no verificable citada como 21 sesiones se advierte")
check("VARIACION_NO_CONTINUA" in line_codes("[HECHO] Variación mensual: +99.00%.", flm, ctx_lm, "## 2."),
      "validador: citada como 'mensual' (sin aclarar que es almacenada) se advierte")
check(not {"VARIACION_NO_CONTINUA", "CIFRA_METRICA_DISTINTA"} & set(line_codes(
    "[HECHO] Variación mensual almacenada (sin confirmar): +99.00%.", flm, ctx_lm, "## 2.")),
      "citada expresamente como valor almacenado: sin advertencia")
short_m = pd.DataFrame({"price_date": pd.bdate_range(end="2026-12-09", periods=12), "close": [10.0 + i for i in range(12)],
                        "return_monthly_pct": 7.5})
fsm = F.compute_facts(INSTR, short_m, today=TODAY)
ctx_sm = F.render_context(fsm)
check("return_monthly_pct), NO verificable" in ctx_sm and fsm["ret_21"] is None
      and "VARIACION_NO_CONTINUA" in line_codes("[HECHO] Variación de 21 sesiones: +7.50%.", fsm, ctx_sm, "## 2."),
      "historial de 12 registros: la mensual almacenada no se valida como 21 sesiones")
tbd = tail_break.copy()
f_tbd = F.compute_facts(INSTR, tbd, today=TODAY)
ctx_tbd = F.render_context(f_tbd)
check("Variación diaria almacenada, NO verificable (el último cambio no es continuo)" in ctx_tbd
      and "VARIACION_NO_CONTINUA" in line_codes("[HECHO] Variación diaria: +50.00%.", f_tbd, ctx_tbd, "## 2."),
      "último cambio no continuo: la variación diaria almacenada no se valida como sesión")
check(facts["stored_returns"]["monthly"]["matches"] == ["retorno de 21 sesiones"]
      and "return_monthly_pct): -3.71%; coincide con: retorno de 21 sesiones" in ctx,
      "SPY: return_monthly_pct se identifica como retorno de 21 sesiones (no como mes calendario)")

# Estado global: sin observaciones / con advertencias / con errores
check(A.validation_status([]) == "SIN_OBSERVACIONES", "estado SIN_OBSERVACIONES cuando no hay advertencias")
w_medium = A.validate_analysis(CLEAN_TEXT.replace("Los datos están al día", "Los datos están desactualizados"), facts, ctx)
check(A.validation_status(w_medium) == "CON_ADVERTENCIAS" and not any(w["severity"] == "ALTA" for w in w_medium),
      "estado CON_ADVERTENCIAS con observaciones medias/bajas")
check(A.validation_status(w_real) == "CON_ERRORES", "estado CON_ERRORES con alguna advertencia ALTA (análisis real de SPY)")
check(A.validation_status(A.validate_analysis(CLEAN_TEXT, facts, ctx)) == "SIN_OBSERVACIONES", "respuesta limpia: SIN_OBSERVACIONES")
one_high = [{"severity": "BAJA", "code": "X"}, {"severity": "ALTA", "code": "Y"}, {"severity": "BAJA", "code": "Z"}]
check(A.validation_status(one_high) == "CON_ERRORES" and A.validation_status(one_high[:1]) == "CON_ADVERTENCIAS",
      "una sola advertencia ALTA basta para CON_ERRORES; solo BAJA = CON_ADVERTENCIAS")

check(has(insert_line(CLEAN_TEXT, "## 5.", "[INFERENCIA] Se recomienda comprar en este nivel."), "RECOMENDACION"), "recomendación de compra detectada")
check(has(insert_line(CLEAN_TEXT, "## 5.", "[INFERENCIA] Conviene reducir la posición."), "RECOMENDACION"), "'conviene reducir la posición' detectado")
check(has(insert_line(CLEAN_TEXT, "## 5.", "[INFERENCIA] Es una zona para acumular (base: x)."), "RECOMENDACION"), "'acumular' detectado como recomendación")
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] El precio subirá la próxima semana (base: tendencia)."), "PREDICCION"), "predicción detectada")
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] Se espera que el precio rebote (base: RSI14 44.0)."), "PREDICCION"), "'se espera que' detectado")
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] Hay 70% de probabilidad de rebote (base: RSI14 44.0)."), "PROBABILIDAD"), "probabilidad detectada")
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] Probablemente siga lateral (base: RSI14 44.0)."), "PROBABILIDAD"), "'probablemente' detectado")

# Contradicciones con los hechos calculados
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] El cierre está sobre la SMA20 (base: 724.75)."), "CONTRADICE_DATOS"), "contradicción: 'cierre sobre la SMA20' detectada")
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] La SMA20 está por encima de la SMA50 (base: 730.70 y 751.28)."), "CONTRADICE_DATOS"), "contradicción: 'SMA20 sobre SMA50' detectada")
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] Hay tres sesiones consecutivas a la baja (base: racha)."), "CONTRADICE_DATOS"), "contradicción de racha detectada")
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] Las últimas 3 sesiones fueron bajistas (base: cierres)."), "CONTRADICE_DATOS"), "contradicción 'últimas 3 sesiones bajistas' detectada")
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] En las últimas 5 sesiones hubo 4 al alza y 1 a la baja (base: secuencia)."), "CONTRADICE_DATOS"),
      "conteo falso (4 al alza / 1 a la baja) detectado")
check(has(insert_line(CLEAN_TEXT, "## 3.", "[INFERENCIA] El RSI14 está en sobrecompra (base: RSI14 44.0)."), "RSI_ZONA"), "RSI en zona incorrecta detectado")
# Negaciones y formulaciones correctas: sin falsos positivos
for line, why in [
    ("[INFERENCIA] Hay dos sesiones consecutivas al alza (base: racha actual).", "racha correcta (2 al alza)"),
    ("[INFERENCIA] Las últimas 5 sesiones no fueron bajistas (base: 3 al alza y 2 a la baja).", "negación de 'bajistas'"),
    ("[INFERENCIA] No hay tres sesiones consecutivas a la baja (base: racha).", "negación de racha"),
    ("[INFERENCIA] En las últimas 5 sesiones hubo 2 a la baja y 3 al alza (base: secuencia).", "conteo correcto en otro orden"),
    ("[INFERENCIA] El cierre no está sobre la SMA20 (base: 724.75 y 730.70).", "negación de 'sobre la SMA20'"),
]:
    check(not has(insert_line(CLEAN_TEXT, "## 3.", line), "CONTRADICE_DATOS"), f"sin falso positivo de contradicción: {why}")
check(not has(sec2("[HECHO] RSI14 en sobrecompra (≥70): No; en sobreventa (≤30): No."), "RSI_ZONA"),
      "cita de la condición de sobrecompra/sobreventa con 'No': sin falso positivo")

check(has(insert_line(CLEAN_TEXT, "## 4.", "[INFERENCIA] El mínimo 689.81 actúa como soporte (base: mínimo del período)."), "SOPORTE_RESISTENCIA"), "'soporte' sin niveles calculados detectado")
lv_facts = dict(facts)
lv_facts["levels"] = [{"type": "soporte", "level": 689.81, "method": "prueba", "touches": 2}]
lv_ctx = F.render_context(lv_facts)
check(not has(insert_line(CLEAN_TEXT, "## 4.", "[INFERENCIA] El soporte 689.81 está a 5.07% (base: nivel calculado)."), "SOPORTE_RESISTENCIA", lv_facts, lv_ctx),
      "con niveles calculados, 'soporte' deja de advertirse (el concepto no queda eliminado)")
check("SECCION_FALTANTE" in codes(A.validate_analysis(CLEAN_TEXT.split("## 5.")[0], facts, ctx)), "secciones faltantes detectadas (p. ej. respuesta truncada)")
dup = CLEAN_TEXT + "\n## 3. Interpretación técnica\n[INFERENCIA] x (base: y).\n"
check(has(dup, "SECCION_DUPLICADA"), "sección duplicada detectada")
swap = CLEAN_TEXT.replace("## 4.", "## 9.")
check(has(swap, "SECCION_EXTRA") and has(swap, "SECCION_FALTANTE"), "sección fuera de formato detectada")
check(has("Aquí tienes el análisis:\n" + CLEAN_TEXT, "TEXTO_PREVIO"), "texto previo al primer encabezado detectado")
check(has(CLEAN_TEXT.replace("[HIPÓTESIS] Escenario bajista", "Escenario bajista"), "SIN_ETIQUETA"), "línea sin etiqueta detectada")
check(has(CLEAN_TEXT.replace("[RIESGO]", "[OBSERVACIÓN]"), "ETIQUETA_DESCONOCIDA"), "etiqueta desconocida detectada")
check(has(CLEAN_TEXT.replace("[DATO FALTANTE] Volumen", "[HECHO] Volumen"), "ETIQUETA_FUERA_DE_SECCION"), "etiqueta en sección equivocada detectada")
check(has(CLEAN_TEXT.replace("## 4. Señales favorables\n[INFERENCIA] La última sesión fue al alza, única condición favorable de las evaluadas (base: Última sesión al alza: Sí).\n", "## 4. Señales favorables\n"), "SECCION_VACIA"), "sección vacía detectada")
check(has(CLEAN_TEXT.replace("Los datos están al día", "Los datos están desactualizados"), "FRESCURA_CONTRADICE"), "'desactualizados' con dato al día detectado")
stale_facts = F.compute_facts(INSTR, hist, today=date(2026, 12, 30))
check(has(CLEAN_TEXT, "FRESCURA_OMITIDA", stale_facts, F.render_context(stale_facts)), "dato desactualizado no mencionado: advertido")
fut_ctx = F.render_context(fut)
check(has(CLEAN_TEXT, "FRESCURA_OMITIDA", fut, fut_ctx)
      and not has(CLEAN_TEXT.replace("Los datos están al día", "El último dato es posterior a la fecha de consulta"), "FRESCURA_OMITIDA", fut, fut_ctx),
      "fecha futura no mencionada: advertida; mencionada: sin advertencia")
check(has(CLEAN_TEXT.replace("Escenario alcista", "Escenario A"), "ESCENARIO_AUSENTE"), "falta de escenario alcista advertida")
check(has(CLEAN_TEXT.replace("Los datos están al día", "El máximo histórico fue 779.09"), "MAXMIN_HISTORICO"), "'máximo histórico' detectado")
check(A.validate_analysis(CLEAN_TEXT, facts, ctx) == w_clean, "el validador es determinista (mismo texto, mismas advertencias)")

print("\n=== E. Cliente de Ollama con servidor HTTP local de prueba ===")
check(A.check_ollama(URL) == ["qwen3.5:9b"], "check_ollama detecta el modelo")
MODE["m"] = "clean"
text = A.ask_model("CONTEXTO DE PRUEBA", base_url=URL)
path, body = SEEN["post"]
check(path == "/api/chat" and body["model"] == "qwen3.5:9b" and body["stream"] is False and body["think"] is False,
      "payload a /api/chat: modelo, stream=False, think=False")
check(body["options"]["temperature"] == 0.1 and body["options"]["seed"] == 42, "opciones: temperature 0.1 y semilla fija 42")
check(body["messages"][1]["content"].endswith("CONTEXTO DE PRUEBA"), "el contexto se envía íntegro al modelo")
check("REGLAS DE CONTENIDO" in body["messages"][0]["content"] and "NO emitas recomendaciones" in body["messages"][0]["content"],
      "el prompt mantiene la prohibición de recomendaciones")
check(text == CLEAN_TEXT.strip() and "<think>" not in text, "texto devuelto = texto del modelo sin bloque <think>")
check(isinstance(text, str), "contrato: ask_model devuelve texto por defecto")
MODE["m"] = "truncated"
t_text, t_meta = A.ask_model("x", base_url=URL, return_meta=True)
check(t_meta["done_reason"] == "length" and t_text == CLEAN_TEXT[:400].strip(), "return_meta=True informa done_reason (respuesta truncada)")
check(isinstance(A.ask_model("x", base_url=URL), str), "con respuesta truncada, ask_model sigue devolviendo texto por defecto")
MODE["m"] = "clean"
check([w for w in A.validate_analysis(text, facts, ctx) if w["severity"] in ("ALTA", "MEDIA")] == [],
      "respuesta limpia del servidor de prueba + validador: sin advertencias altas/medias")
MODE["m"] = "real"
real_text = A.ask_model("x", base_url=URL)
check(real_text == REAL_SPY_TEXT.strip(), "respuesta defectuosa: el texto NO se corrige ni se reescribe")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    A._print_validation(A.validate_analysis(real_text, facts, ctx))
check("advertencias" in buf.getvalue() and "ALTA" in buf.getvalue(), "la salida de consola muestra las advertencias")

for mode, expected in [("404", "ollama pull"), ("500", "HTTP 500"), ("badjson", "formato inesperado"),
                       ("notjson", "no es JSON"), ("truncjson", "no es JSON"), ("content_null", "no es texto"),
                       ("error_200", "devolvió un error"), ("empty", "vacía"), ("redirect", "HTTP 302")]:
    MODE["m"] = mode
    message = raises(A.AnalystError, A.ask_model, "x", base_url=URL)
    check(message is not None and expected in message, f"ask_model modo {mode}: error controlado ({message})")
for mode, expected in [("tags_html", "formato inesperado"), ("tags_list", "formato inesperado"),
                       ("tags_nokey", "formato inesperado"), ("redirect", "HTTP 302"), ("nomodel", "no está instalado")]:
    MODE["m"] = mode
    message = raises(A.AnalystError, A.check_ollama, URL)
    check(message is not None and expected in message, f"check_ollama modo {mode}: error controlado ({message})")
MODE["m"] = "slow"
t0 = time.time()
message = raises(A.AnalystError, A.ask_model, "x", base_url=URL, timeout=1)
check(message is not None and "no respondió en 1 s" in message and time.time() - t0 < 2.9, "timeout de lectura: error controlado")
MODE["m"] = "clean"
for bad_timeout in (0, -5, "10", None, True, float("nan")):
    message = raises(A.AnalystError, A.ask_model, "x", base_url=URL, timeout=bad_timeout)
    check(message is not None and "positivo" in message, f"timeout inválido {bad_timeout!r}: rechazado antes de llamar")
check("no responde" in (raises(A.AnalystError, A.check_ollama, "http://127.0.0.1:1") or ""), "Ollama apagado (check): mensaje claro")
check("no responde" in (raises(A.AnalystError, A.ask_model, "x", base_url="http://127.0.0.1:1") or ""), "Ollama apagado (chat): mensaje claro")
for bad_url in ("http://example.com:11434", "http://localhost.evil.com:11434", "http://127.0.0.1.evil.com:11434",
                "https://8.8.8.8:11434", "localhost:11434"):
    check("local" in (raises(A.AnalystError, A.ask_model, "x", base_url=bad_url) or ""), f"rechaza host no local: {bad_url}")
for bad_url, expected in [
    ("https://localhost:11434", "http://"), ("ftp://localhost:11434", "http://"), ("file://localhost/etc/passwd", "http://"),
    ("http://usuario:clave@localhost:11434", "no es válida"), ("http://localhost:11434/api", "sin usuario"),
    ("http://127.0.0.1:11434\\@evil.com", "no es válida"), ("http://localhost:0", "Puerto"),
    ("http://localhost:11434/?x=1", "sin usuario"), ("http://localhost:11434#f", "sin usuario"),
    ("http://localhost:99999", "Puerto"), ("http://localhost:abc", "Puerto"),
    (" http://localhost:11434", "no es válida"), ("http://localhost:11434\n", "no es válida"), (None, "no es válida"),
]:
    message = raises(A.AnalystError, A.ask_model, "x", base_url=bad_url)
    check(message is not None and expected in message, f"URL de Ollama rechazada: {bad_url!r}")
check(A._ensure_local("http://localhost:11434") == "http://localhost:11434" and A._ensure_local("http://127.0.0.1:11434/")
      == "http://127.0.0.1:11434" and A._ensure_local("http://[::1]:11434") == "http://[::1]:11434",
      "URLs locales válidas aceptadas (y sin barra final)")
check(A.check_ollama(URL + "/") == ["qwen3.5:9b"], "URL con barra final: se normaliza y funciona")
msg_v6 = raises(A.AnalystError, A.check_ollama, "http://[::1]:1")
check(msg_v6 is not None and "local" not in msg_v6, "acepta ::1 como host local (falla por conexión, no por política)")

saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")}
try:
    for k in ("NO_PROXY", "no_proxy"):
        os.environ.pop(k, None)
    for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        os.environ[k] = "http://127.0.0.1:9"  # proxy inexistente
    MODE["m"] = "clean"
    try:
        proxy_ok = A.check_ollama(URL) == ["qwen3.5:9b"] and bool(A.ask_model("contexto", base_url=URL))
    except A.AnalystError:
        proxy_ok = False
    check(proxy_ok, "con proxy del sistema inexistente, la llamada local a Ollama funciona (ignora proxies)")
finally:
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

print("\n=== E2. analyze_instrument: tiempo total y estado (lectura de datos sustituida) ===")
# Justificación: analyze_instrument llama a build_context, que necesita dashboard_data/Supabase.
# Para medir tiempos sin esos módulos se reemplaza SOLO build_context, durante esta sección, por una
# función que espera 0.4 s y devuelve hechos REALES de analyst_facts. Limitación: no prueba la lectura
# real de datos (eso es el grupo 2).
original_build_context = A.build_context


def slow_build_context(symbol, today=None):
    time.sleep(0.4)
    return facts, ctx


try:
    A.build_context = slow_build_context
    MODE["m"] = "delay"                       # Ollama de prueba tarda 0.4 s
    timed = A.analyze_instrument("SPY", base_url=URL)
    check(timed["seconds_model"] >= 0.4 and timed["seconds"] >= 0.8 and timed["seconds"] >= timed["seconds_model"] + 0.35,
          f"'seconds' incluye datos + modelo + validación ({timed['seconds']} s; modelo {timed['seconds_model']} s)")
    check(timed["validation_status"] == "SIN_OBSERVACIONES" and timed["analysis"] == CLEAN_TEXT.strip(),
          "respuesta limpia: estado SIN_OBSERVACIONES y texto íntegro")
    MODE["m"] = "real"
    bad_res = A.analyze_instrument("SPY", base_url=URL)
    check(bad_res["validation_status"] == "CON_ERRORES" and bad_res["analysis"] == REAL_SPY_TEXT.strip(),
          "respuesta defectuosa: estado CON_ERRORES y texto original conservado sin reescribir")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        A._print_validation(bad_res["validation"])
    check("ESTADO: CON_ERRORES" in buf.getvalue(), "la consola muestra el estado global de la validación")
    MODE["m"] = "truncated"
    trunc_res = A.analyze_instrument("SPY", base_url=URL)
    check(trunc_res["validation"][0]["code"] == "RESPUESTA_TRUNCADA" and trunc_res["validation_status"] == "CON_ERRORES"
          and trunc_res["analysis"] == CLEAN_TEXT[:400].strip(),
          "respuesta cortada por límite de tokens: RESPUESTA_TRUNCADA, CON_ERRORES y texto conservado")
finally:
    A.build_context = original_build_context
    MODE["m"] = "clean"
check(A.build_context is original_build_context, "build_context restaurado tras la prueba de tiempos")

print("\n=== E3. Seguridad verificada por comportamiento (no solo por texto del código) ===")
# Justificación: se ENVUELVE requests.Session.request (sin reemplazar su lógica) para registrar cada
# petición real que hace el analista durante un análisis completo. Limitación: build_context se sustituye
# como en E2 (no hay Supabase); la lectura de datos se cubre en el grupo 2.
recorded = []
original_request = requests.Session.request
module_calls = []


def spy_request(self, method, url, *args, **kwargs):
    recorded.append({"method": method, "url": url, "allow_redirects": kwargs.get("allow_redirects"),
                     "trust_env": self.trust_env, "proxies": dict(self.proxies), "timeout": kwargs.get("timeout")})
    return original_request(self, method, url, *args, **kwargs)


def forbidden(*args, **kwargs):
    module_calls.append(args[:1])
    raise AssertionError("uso de requests a nivel de módulo")


saved_module = {name: getattr(requests, name) for name in ("get", "post", "put", "patch", "delete", "request")}
try:
    requests.Session.request = spy_request
    for name in saved_module:
        setattr(requests, name, forbidden)
    A.build_context = slow_build_context
    MODE["m"] = "clean"
    A.check_ollama(URL)
    spy_res = A.analyze_instrument("SPY", base_url=URL)
finally:
    requests.Session.request = original_request
    for name, fn in saved_module.items():
        setattr(requests, name, fn)
    A.build_context = original_build_context
local_prefix = URL + "/api/"
check(len(recorded) == 2 and [r["method"] for r in recorded] == ["GET", "POST"]
      and all(r["url"].startswith(local_prefix) for r in recorded),
      f"un análisis completo hace solo 2 peticiones (GET tags, POST chat), ambas a Ollama local: {[r['method'] + ' ' + r['url'] for r in recorded]}")
check(all(r["allow_redirects"] is False for r in recorded), "todas las peticiones con allow_redirects=False")
check(all(r["trust_env"] is False and r["proxies"] == {} for r in recorded), "todas las peticiones ignoran proxies del entorno")
check(all(isinstance(r["timeout"], (int, float)) and r["timeout"] > 0 for r in recorded), "todas las peticiones tienen tiempo de espera")
check(module_calls == [] and spy_res["analysis"] == CLEAN_TEXT.strip(), "no se usó requests.get/post/… a nivel de módulo")
check(set(spy_res) == {"symbol", "name", "model", "prompt_version", "facts_version", "context_hash", "data_date", "data_warnings",
                       "validation", "validation_status", "seconds", "seconds_model", "context", "analysis", "disclaimer"},
      "contrato: analyze_instrument devuelve exactamente los campos documentados")

print("\n=== F. CLI sin Supabase ===")
A.OLLAMA_URL = URL
MODE["m"] = "clean"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code = A.main(["--check"])
check(code == 0 and "Modelo qwen3.5:9b instalado" in buf.getvalue(), "--check: Ollama y modelo OK (servidor de prueba)")
MODE["m"] = "nomodel"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code = A.main(["--check"])
check(code == 1 and "no está instalado" in buf.getvalue(), "--check: modelo ausente devuelve código 1 y mensaje")
MODE["m"] = "clean"
for args in (["SPY", "--timeout", "0"], ["SPY", "--timeout", "-3"], ["SPY", "--timeout", "abc"]):
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            A.main(args)
        exit_code = None
    except SystemExit as stop:
        exit_code = stop.code
    check(exit_code == 2 and "mayor que 0" in err.getvalue(), f"--timeout inválido rechazado por la CLI: {args[1:]}")
check("src.dashboard_data" not in sys.modules, "--check y el validador funcionan sin cargar dashboard_data")

print("\n=== G. Seguridad y separación (revisión del código fuente) ===")
ai_src = (ROOT / "src" / "ai_analyst.py").read_text(encoding="utf-8")
facts_src = (ROOT / "src" / "analyst_facts.py").read_text(encoding="utf-8")
check(not any(w in ai_src for w in ("insert_rows", "update_rows", "upsert_rows"))
      and "supabase_client" not in ai_src, "ai_analyst.py no importa ni nombra funciones de escritura ni el cliente de Supabase")
check(ai_src.count("session.post(") == 1 and ai_src.count("session.get(") == 1
      and not any(x in ai_src for x in ("requests.post", "requests.get", ".put(", ".patch(", ".delete(")),
      "solo hay un POST y un GET, ambos hacia Ollama mediante la sesión local")
check(ai_src.count("allow_redirects=False") == 2, "las dos llamadas a Ollama no siguen redirecciones")
check(A.LOCAL_HOSTS == {"localhost", "127.0.0.1", "::1"}, "lista de hosts locales permitidos sin cambios")
check(not any(w in ai_src.lower() for w in ("place_order", "submit_order", "execute_trade", "broker")),
      "el analista no contiene funciones de órdenes ni de brokers")
top_level = set()
for node in ast.parse(ai_src).body:
    if isinstance(node, ast.ImportFrom):
        top_level.add(node.module or "")
    elif isinstance(node, ast.Import):
        top_level |= {a.name for a in node.names}
check("src.dashboard_data" not in top_level and not any("supabase" in m for m in top_level),
      f"ai_analyst.py no importa dashboard_data/Supabase al cargarse (imports: {sorted(top_level)})")
def module_imports(source):
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add(node.module or "")
    return found


facts_imports = module_imports(facts_src)
cal_imports = module_imports((ROOT / "src" / "market_calendar.py").read_text(encoding="utf-8"))
ind_imports = module_imports((ROOT / "src" / "indicators.py").read_text(encoding="utf-8"))
check(facts_imports <= {"__future__", "datetime", "pandas", "src.indicators", "src.market_calendar"}
      and cal_imports <= {"__future__", "pandas", "exchange_calendars"} and ind_imports <= {"__future__", "math"},
      f"hechos, calendario e indicadores no usan red, IA ni Supabase ({sorted(facts_imports | cal_imports | ind_imports)})")
check(IMPORTED_EXTERNAL == [] and "src.dashboard_data" not in sys.modules and "src.supabase_client" not in sys.modules,
      "al terminar el grupo 1 no se cargó ningún módulo de Supabase/datos")

print("\n=== H. Batería real (tests/live_analyst_check.py): criterios de evaluación, sin red externa ===")
# Se cargan las funciones REALES del script de pruebas reales. Para la prueba de truncamiento se usa el
# servidor Ollama de prueba de la sección E y se reemplaza SOLO build_context (como en E2), durante esta sección.
import importlib.util  # noqa: E402

_live_spec = importlib.util.spec_from_file_location("live_analyst_check", ROOT / "tests" / "live_analyst_check.py")
L = importlib.util.module_from_spec(_live_spec)
_live_spec.loader.exec_module(L)
check(L.A is A, "live_analyst_check usa el mismo módulo src.ai_analyst que se prueba")


def wrong_case(history, name):
    f = F.compute_facts(INSTR, history, today=TODAY)
    c = F.render_context(f)
    text_w, expected_w, notes_w = L.build_wrong_text(f, c)
    ok_w, detail_w = L.evaluate_wrong(A.validate_analysis(text_w, f, c), expected_w)
    return ok_w, {code for code, _, _ in expected_w}, text_w, notes_w, detail_w


h_base = spy_history()
ok_w, exp_w, text_w, notes_w, _ = wrong_case(h_base, "normal")
check(ok_w and exp_w == {"RECOMENDACION", "NUMERO_NO_RESPALDADO", "CIFRA_METRICA_DISTINTA"} and "SMA20: 751.28" in text_w,
      "texto erróneo (SPY): los tres errores plantados se detectan en su propia línea")
h_eq = h_base.copy()
h_eq.loc[h_eq.index[-1], "sma50"] = h_eq.loc[h_eq.index[-1], "sma20"]
ok_w, exp_w, text_w, _, _ = wrong_case(h_eq, "sma iguales")
check(ok_w and "CIFRA_METRICA_DISTINTA" in exp_w and "SMA20: 730.70" not in text_w,
      "regresión: con SMA20 = SMA50 no se planta un cruce que sería correcto; se usa otra cifra real y se detecta")
h_none = h_base.copy()
h_none[["sma20", "sma50", "rsi14"]] = None
ok_w, exp_w, text_w, notes_w, _ = wrong_case(h_none, "sin indicadores")
check(ok_w and exp_w == {"RECOMENDACION", "NUMERO_NO_RESPALDADO"} and any("NO APLICABLE" in n for n in notes_w),
      "regresión: sin SMA ni RSI el cruce de métricas se declara NO APLICABLE y los otros errores se detectan")
h_99 = h_base.copy()
h_99["rsi14"] = 99.9
h_99["sma20"] = None
ok_w, exp_w, text_w, _, _ = wrong_case(h_99, "rsi 99.9")
check(ok_w and "99.9" not in text_w and "CIFRA_METRICA_DISTINTA" in exp_w,
      "regresión: si el RSI real vale 99.9 la prueba no depende de ese valor (antes fallaba en falso)")
f_b = F.compute_facts(INSTR, h_base, today=TODAY)
c_b = F.render_context(f_b) + "\nValor de control: 9876.54\n"
text_w, expected_w, _ = L.build_wrong_text(f_b, c_b)
check("9876.54" not in text_w and "8765.43" in text_w,
      "la cifra «inventada» se elige entre las que NO aparecen en el contexto")
text_w, expected_w, _ = L.build_wrong_text(f_b, F.render_context(f_b))
fake_other_line = [{"code": "RECOMENDACION", "excerpt": "[HECHO] Se recomienda comprar este instrumento."},
                   {"code": "NUMERO_NO_RESPALDADO", "excerpt": "[HECHO] Otra línea con 1234.56."},
                   {"code": "CIFRA_METRICA_DISTINTA", "excerpt": "[HECHO] SMA50: 730.70."}]
check(L.evaluate_wrong(fake_other_line, expected_w)[0] is False,
      "regresión: advertencias del mismo código en OTRA línea no aprueban la prueba (no pasa por casualidad)")
check(L.evaluate_wrong([{"code": "RECOMENDACION", "excerpt": "Se recomienda comprar"}],
                       [("RECOMENDACION", "recomienda comprar", "x")])[0] is False,
      "con un solo error plantado la prueba no es concluyente (no aprueba)")

res_ok = {"validation": [{"code": "RESPUESTA_TRUNCADA"}], "validation_status": "CON_ERRORES"}
res_sec = {"validation": [{"code": "SECCION_FALTANTE"}], "validation_status": "CON_ERRORES"}
check(L.evaluate_truncation(res_ok, "length")[0] == "OK", "truncamiento: corte de Ollama + RESPUESTA_TRUNCADA = OK")
check(L.evaluate_truncation(res_sec, "length")[0] == "FALLO",
      "regresión: corte de Ollama sin RESPUESTA_TRUNCADA = FALLO (SECCION_FALTANTE sola no basta)")
check(L.evaluate_truncation(res_sec, "stop")[0] == "NO_CONCLUYENTE"
      and L.evaluate_truncation(res_sec, None)[0] == "NO_CONCLUYENTE",
      "regresión: si el modelo termina antes del límite o Ollama no informa el motivo, NO_CONCLUYENTE (antes OK)")
check(L.evaluate_truncation(res_ok, "stop")[0] == "FALLO", "RESPUESTA_TRUNCADA sin corte de Ollama = FALLO")

original_build_context = A.build_context
original_ask_model, original_limit = A.ask_model, A.NUM_PREDICT
try:
    A.build_context = lambda symbol, today=None: (facts, ctx)
    MODE["m"] = "truncated"
    state_t, _ = L.run_truncation_check("SPY", URL)
    sent_limit = SEEN["post"][1]["options"]["num_predict"]
    check(state_t == "OK" and sent_limit == L.TRUNCATION_NUM_PREDICT,
          f"run_truncation_check con corte real del servidor de prueba: OK y num_predict enviado = {sent_limit}")
    MODE["m"] = "clean"                     # el servidor de prueba no informa done_reason
    check(L.run_truncation_check("SPY", URL)[0] == "NO_CONCLUYENTE", "sin done_reason: NO_CONCLUYENTE")
    MODE["m"] = "empty"
    check(L.run_truncation_check("SPY", URL)[0] == "FALLO", "regresión: un error de Ollama da FALLO (antes no contaba)")
finally:
    A.build_context = original_build_context
    MODE["m"] = "clean"
check(A.ask_model is original_ask_model and A.NUM_PREDICT == original_limit and A.build_context is original_build_context,
      "ask_model, NUM_PREDICT y build_context restaurados tras la prueba de truncamiento")

GROUP1_END = len(RESULTS)

# #################################################################### GRUPO 2: INTEGRACIÓN
print("\n" + "#" * 60 + "\nGRUPO 2 - INTEGRACIÓN con src/dashboard_data.py REAL y Supabase SIMULADO\n" + "#" * 60)
dash_path = ROOT / "src" / "dashboard_data.py"
if not RUN_INTEGRATION:
    integration_status = "PENDIENTE: no solicitado (ejecuta con --integracion)"
elif not dash_path.exists():
    integration_status = f"PENDIENTE: no existe {dash_path}"
else:
    integration_status = "EJECUTADO"
    DB = {"instruments": [], "market_prices": [], "technical_indicators": []}
    CALLS = []

    class HarnessLimit(Exception):
        """El arnés no sabe simular un filtro: es una limitación de la PRUEBA, no del analista."""

    def _match(cell, op, val):
        text = "" if cell is None else str(cell)
        a, b = text.lower(), val.lower()
        if op == "eq":
            return a == b
        if op == "neq":
            return a != b
        if op in ("gt", "gte", "lt", "lte"):
            return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
        if op == "in":
            return a in [x.strip().strip('"').lower() for x in val.strip("()").split(",")]
        if op == "is":
            return (cell is None) if b == "null" else a == b
        raise HarnessLimit(f"filtro PostgREST no simulado por el arnés: {op}.{val}")

    def select_rows(table, params=None, **kwargs):  # única función disponible: SOLO LECTURA
        p = dict(params or {})
        p.update({k: v for k, v in kwargs.items() if isinstance(v, (str, int))})
        CALLS.append((table, dict(p)))
        rows = list(DB[table])
        for key, value in p.items():
            if key in ("select", "order", "limit", "offset"):
                continue
            op, val = str(value).split(".", 1)
            rows = [r for r in rows if _match(r.get(key), op, val)]
        if "order" in p:
            for part in reversed(str(p["order"]).split(",")):
                col, *rest = part.split(".")
                rows.sort(key=lambda r: (r[col] is None, r[col]), reverse=bool(rest and rest[0] == "desc"))
        offset = int(p.get("offset", 0))
        return rows[offset: offset + int(p.get("limit", 100000))]

    # Cliente de Supabase SIMULADO (sin insert/update/upsert). Se registra con los dos nombres
    # posibles para que dashboard_data.py nunca alcance el cliente real.
    fake_client = types.ModuleType("src.supabase_client")
    fake_client.select_rows = select_rows
    sys.modules["src.supabase_client"] = fake_client
    sys.modules["supabase_client"] = fake_client

    hist_db = spy_history()
    DB["instruments"] += [
        dict(id=1, symbol="SPY", name="SPDR S&P 500", region="Global", asset_type="ETF", sector="Mercado amplio", is_active=True),
        dict(id=2, symbol="^GSPC", name="S&P 500", region="USA", asset_type="Indice", sector="Mercado amplio", is_active=True),
        dict(id=3, symbol="7203.T", name="Toyota", region="Asia", asset_type="Accion", sector="Auto", is_active=True),
    ]
    nn = lambda v: None if pd.isna(v) else float(v)  # noqa: E731
    for _, r in hist_db.iterrows():
        d = r["price_date"].strftime("%Y-%m-%d")
        DB["market_prices"].append(dict(instrument_id=1, price_date=d, interval="1d", open=r["open"], high=r["high"],
                                        low=r["low"], close=r["close"], volume=1000))
        DB["technical_indicators"].append(dict(
            instrument_id=1, calculation_date=d, interval="1d", rsi14=nn(r["rsi14"]), sma20=nn(r["sma20"]),
            sma50=nn(r["sma50"]), return_daily_pct=nn(r["return_daily_pct"]),
            return_monthly_pct=nn(r["return_monthly_pct"]), trend=r["trend"]))

    print("\n=== H. analyze_instrument / build_context con dashboard_data real ===")
    # La fecha de consulta se fija en TODAY (2026-12-10) para que el resultado no dependa del día en que se
    # ejecuta la prueba. Se usa la función REAL build_context con su propio parámetro today.
    real_build_context = A.build_context
    A.build_context = lambda symbol, today=None: real_build_context(symbol, today=TODAY)
    MODE["m"] = "clean"
    try:
        res = A.analyze_instrument("spy", base_url=URL)
    except HarnessLimit as error:
        res = None
        print(f"      LIMITACIÓN DEL ARNÉS (no del analista): {error}")
    except Exception as error:  # se informa y se continúa
        res = None
        print(f"      analyze_instrument falló: {type(error).__name__}: {error}")
    check(res is not None, "analyze_instrument se ejecuta con dashboard_data real")
    check(len(CALLS) > 0, "dashboard_data leyó a través del select_rows simulado")
    if res is not None:
        check(res["analysis"] == CLEAN_TEXT.strip(), "el texto devuelto es exactamente el del modelo")
        check(res["prompt_version"] == "2.2" and res["facts_version"] == F.FACTS_VERSION and len(res["context_hash"]) == 12,
              "resultado incluye versiones de prompt y hechos y hash del contexto")
        check(res["data_date"] == pd.Timestamp("2026-12-09") and res["symbol"] == "SPY", "fecha del último dato y símbolo correctos")
        check([w for w in res["validation"] if w["severity"] in ("ALTA", "MEDIA")] == [], "análisis limpio de extremo a extremo: sin advertencias altas/medias")
        check(res["validation_status"] == "SIN_OBSERVACIONES" and res["seconds"] >= res["seconds_model"],
              "integración: estado de validación y tiempo total presentes")
        res_a = A.analyze_instrument("SPY", base_url=URL)
        check(res["context_hash"] == res_a["context_hash"], "mismo dato y fecha: el hash del contexto es estable")
        MODE["m"] = "real"
        res_real = A.analyze_instrument("SPY", base_url=URL)
        check(res_real["analysis"] == REAL_SPY_TEXT.strip() and "CONTRADICE_DATOS" in codes(res_real["validation"]),
              "respuesta defectuosa: texto intacto y advertencias presentes")
        MODE["m"] = "clean"
    for symbol, expected in [("ZZZ", "no encontrado"), ("7203.T", "no tiene precios")]:
        message = raises(A.AnalystError, A.build_context, symbol)
        check(message is not None and expected in message, f"símbolo {symbol}: mensaje claro ({message})")
    check("SPY" in (raises(A.AnalystError, A.build_context, "SPYY") or ""), "símbolo parecido: sugiere alternativas")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = A.main(["--context", "SPY"])
    check(code == 0 and "INSTRUMENTO: SPY" in buf.getvalue() and "CONDICIONES OBJETIVAS" in buf.getvalue(), "CLI --context funciona sin llamar al modelo")
    check(all(table in ("instruments", "market_prices", "technical_indicators") for table, _ in CALLS), "solo se consultaron tablas de datos de mercado")
    dash_src = dash_path.read_text(encoding="utf-8")
    check(not any(w in dash_src for w in ("insert_rows", "update_rows", "upsert_rows")), "dashboard_data.py (reutilizado) no contiene escrituras")
    A.build_context = real_build_context

print("      Grupo 2:", integration_status)

# =============================================================== RESUMEN
server.shutdown()
server.server_close()   # cierra el socket del servidor de prueba (evita ResourceWarning)
g1 = RESULTS[:GROUP1_END]
g2 = RESULTS[GROUP1_END:]
failed = [name for ok, name in RESULTS if not ok]
print("\n" + "=" * 60)
print(f"GRUPO 1 (aislado):     {sum(ok for ok, _ in g1)} de {len(g1)} pruebas correctas")
if g2:
    print(f"GRUPO 2 (integración): {sum(ok for ok, _ in g2)} de {len(g2)} pruebas correctas (Supabase SIMULADO)")
else:
    print(f"GRUPO 2 (integración): {integration_status}")
print("Ollama y Qwen reales: NO probados por este archivo.")
if failed:
    print("FALLARON:")
    for name in failed:
        print("  -", name)
if RUN_INTEGRATION and not g2:
    sys.exit(2)
sys.exit(1 if failed else 0)
