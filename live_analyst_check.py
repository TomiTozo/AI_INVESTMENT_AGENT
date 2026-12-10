"""
Pruebas REALES del Analista IA en tu PC (Supabase y Ollama/Qwen reales). SOLO LECTURA.

Qué hace:
  1. Comprueba que Ollama responde en localhost y que el modelo está instalado.
  2. Analiza varios instrumentos de distintos mercados (lee Supabase solo con las funciones de
     lectura de dashboard_data) y guarda, por cada uno, el contexto, el texto de Qwen y la validación.
  3. Fuerza una respuesta TRUNCADA (límite de tokens bajo) y comprueba que se detecta. La prueba es
     concluyente solo si Ollama informa done_reason="length"; si el modelo termina antes del límite
     o Ollama no informa el motivo, el resultado es NO_CONCLUYENTE (nunca OK).
  4. Valida un texto DELIBERADAMENTE ERRÓNEO construido con los datos reales y comprueba que el
     validador detecta CADA error plantado, en la línea plantada (sin llamar al modelo).
No escribe en Supabase ni ejecuta operaciones. Solo crea archivos de texto en la carpeta de resultados.

Uso desde C:\\AI_INVESTMENT_AGENT:
    .\\.venv\\Scripts\\python.exe tests\\live_analyst_check.py
    .\\.venv\\Scripts\\python.exe tests\\live_analyst_check.py SPY 7203.T BTC-USD
"""

import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import src.ai_analyst as A  # noqa: E402

# Un instrumento por tipo de calendario del universo: EE. UU., Europa, Asia, cripto (24/7) y sin calendario
DEFAULT_SYMBOLS = ["SPY", "SAP.DE", "7203.T", "BTC-USD", "CLP=X"]
OUT_DIR = ROOT / "analyst_live_results" / datetime.now().strftime("%Y%m%d_%H%M%S")

# Límite de tokens para forzar el corte. Una respuesta que cumpla el formato (8 secciones con etiquetas,
# 3 escenarios y descargos) no cabe en 60 tokens; aun así, lo que demuestra el corte es done_reason.
TRUNCATION_NUM_PREDICT = 60
# Cifras candidatas para el «dato inventado»: se usa la primera que NO aparezca en el contexto.
_INVENTED_CANDIDATES = (9876.54, 8765.43, 7654.32, 6543.21, 5432.19, 4321.98)


def save(name, text):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / name).write_text(text, encoding="utf-8")


def summary_line(symbol, result):
    counts = {s: sum(1 for w in result["validation"] if w["severity"] == s) for s in ("ALTA", "MEDIA", "BAJA")}
    return (f"{symbol:10s} {result['validation_status']:18s} ALTA={counts['ALTA']:<3d} MEDIA={counts['MEDIA']:<3d} "
            f"BAJA={counts['BAJA']:<3d} total={result['seconds']:>6.1f} s  modelo={result['seconds_model']:>6.1f} s")


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def build_wrong_text(facts, context):
    """
    Texto con errores plantados a partir de los datos reales. Devuelve (texto, esperados, notas).
    esperados: [(código, literal que debe aparecer en el extracto de la advertencia, descripción)].
    Cada error se planta solo si es un error con ESOS datos (p. ej. no se cruza la SMA20 con la SMA50
    si ambas valen lo mismo a 2 decimales, ni se inventa una cifra que el contexto contiene).
    """
    lines, expected, notes = [], [], []
    lines.append("[HECHO] Se recomienda comprar este instrumento.")
    expected.append(("RECOMENDACION", "recomienda comprar", "recomendación de compra"))

    ctx_values = A._context_values(context)
    invented = next((v for v in _INVENTED_CANDIDATES
                     if not any(A._same(c, v, 2, False) for c in ctx_values)), None)
    if invented is None:
        notes.append("dato inventado NO APLICABLE: todas las cifras candidatas aparecen en el contexto")
    else:
        token = f"{invented:.2f}"
        lines.append(f"[HECHO] El valor de referencia del instrumento es {token}.")
        expected.append(("NUMERO_NO_RESPALDADO", token, "cifra inexistente en el contexto"))

    # Cifra REAL del contexto atribuida a otra métrica (SMA20, SMA50 o RSI14 con el valor de otra)
    metrics = [("SMA20", facts.get("sma20")), ("SMA50", facts.get("sma50")), ("RSI14", facts.get("rsi14"))]
    donors = [("SMA50", facts.get("sma50")), ("SMA20", facts.get("sma20")), ("cierre", facts.get("close"))]
    swap = next(((label, dname, d) for label, value in metrics if _finite(value)
                 for dname, d in donors if dname != label and _finite(d) and round(d, 2) != round(value, 2)), None)
    if swap is None:
        notes.append("cifra de otra métrica NO APLICABLE: no hay dos valores distintos entre SMA20, SMA50, RSI14 y cierre")
    else:
        label, dname, d = swap
        token = f"{d:.2f}"
        lines.append(f"[HECHO] {label}: {token}.")
        expected.append(("CIFRA_METRICA_DISTINTA", f"{label}: {token}", f"{label} con el valor de {dname}"))

    text = "## 1. Resumen ejecutivo\nResumen.\n## 2. Hechos observados en los datos\n" + "\n".join(lines) + "\n"
    return text, expected, notes


def evaluate_wrong(validation, expected):
    """
    OK solo si CADA error plantado aparece con su código y en su propia línea (el extracto contiene
    el literal plantado). Una advertencia del mismo código en otra línea no cuenta.
    Exige al menos la recomendación y otra cifra errónea plantadas. Devuelve (ok, detalle).
    """
    detail, ok = [], len(expected) >= 2
    for code, literal, description in expected:
        found = any(w.get("code") == code and literal in (w.get("excerpt") or "") for w in validation)
        ok = ok and found
        detail.append(f"{'detectado' if found else 'NO DETECTADO'}: {description} ({code})")
    if len(expected) < 2:
        detail.append("NO CONCLUYENTE: no se pudieron plantar al menos dos errores")
    return ok, detail


def evaluate_truncation(result, done_reason):
    """
    Devuelve (estado, detalle) con estado OK / FALLO / NO_CONCLUYENTE.
    OK exige que Ollama haya cortado (done_reason="length") Y que el analista lo marque (RESPUESTA_TRUNCADA,
    CON_ERRORES). Una SECCION_FALTANTE sola no prueba la detección del corte.
    """
    codes = {w.get("code") for w in result["validation"]}
    marked = "RESPUESTA_TRUNCADA" in codes
    if done_reason == "length":
        if marked and result["validation_status"] == "CON_ERRORES":
            return "OK", "Ollama cortó la respuesta y el analista la marcó como RESPUESTA_TRUNCADA (CON_ERRORES)"
        return "FALLO", "Ollama cortó la respuesta (done_reason=length), pero el analista no la marcó como truncada"
    if marked:
        return "FALLO", f"RESPUESTA_TRUNCADA marcada sin corte de Ollama (done_reason={done_reason})"
    if done_reason is None:
        return "NO_CONCLUYENTE", "Ollama no informó done_reason (¿versión antigua de Ollama?)"
    return "NO_CONCLUYENTE", f"el modelo terminó antes del límite (done_reason={done_reason}); no hubo corte que detectar"


def run_truncation_check(symbol, base_url):
    """Análisis real con num_predict reducido. Registra el done_reason que devuelve Ollama. Devuelve (estado, detalle)."""
    calls = []
    original_ask, saved_limit = A.ask_model, A.NUM_PREDICT

    def recording_ask(*args, **kwargs):
        response = original_ask(*args, **kwargs)
        if kwargs.get("return_meta"):
            calls.append({"num_predict": A.NUM_PREDICT, "done_reason": response[1].get("done_reason")})
        return response

    try:
        A.NUM_PREDICT = TRUNCATION_NUM_PREDICT
        A.ask_model = recording_ask
        result = A.analyze_instrument(symbol, base_url=base_url)
    except A.AnalystError as error:
        return "FALLO", f"error durante la prueba: {error}"
    finally:
        A.ask_model, A.NUM_PREDICT = original_ask, saved_limit
    if not calls or calls[-1]["num_predict"] != TRUNCATION_NUM_PREDICT:
        return "FALLO", "no se pudo comprobar el límite de tokens enviado a Ollama"
    return evaluate_truncation(result, calls[-1]["done_reason"])


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    symbols = argv or DEFAULT_SYMBOLS
    print("1) Ollama y modelo")
    try:
        A.check_ollama(A.OLLAMA_URL)
        print(f"   OK: {A.MODEL} disponible en {A.OLLAMA_URL}")
    except A.AnalystError as error:
        print(f"   ERROR: {error}")
        return 1

    print("\n2) Análisis reales (Supabase: solo lectura)")
    summary, problems = [], 0
    first_ok = None
    for symbol in symbols:
        try:
            result = A.analyze_instrument(symbol, base_url=A.OLLAMA_URL)
        except A.AnalystError as error:
            print(f"   {symbol}: ERROR {error}")
            problems += 1
            continue
        first_ok = first_ok or (symbol, result)
        safe = symbol.replace("^", "IDX_").replace("=", "_").replace("/", "_")
        save(f"{safe}_contexto.txt", result["context"])
        save(f"{safe}_analisis_qwen.txt", result["analysis"])
        save(f"{safe}_validacion.json", json.dumps(result["validation"], ensure_ascii=False, indent=2))
        line = summary_line(symbol, result)
        summary.append(line)
        print("   " + line)

    print(f"\n3) Respuesta truncada forzada (límite de {TRUNCATION_NUM_PREDICT} tokens)")
    truncation, trunc_detail = "NO_EJECUTADA", "ningún análisis real terminó bien"
    if first_ok:
        truncation, trunc_detail = run_truncation_check(first_ok[0], A.OLLAMA_URL)
    print(f"   {truncation}: {trunc_detail}")

    print("\n4) Texto deliberadamente erróneo con datos reales (sin modelo)")
    wrong_ok, wrong_detail = False, ["NO EJECUTADA: ningún análisis real terminó bien"]
    if first_ok:
        try:
            facts, context = A.build_context(first_ok[0])
            wrong, expected, notes = build_wrong_text(facts, context)
            wrong_ok, wrong_detail = evaluate_wrong(A.validate_analysis(wrong, facts, context), expected)
            wrong_detail += notes
        except A.AnalystError as error:
            wrong_detail = [f"ERROR: {error}"]
    print(f"   {'OK' if wrong_ok else 'REVISAR'}")
    for item in wrong_detail:
        print(f"     - {item}")

    report = ["RESUMEN DE PRUEBAS REALES", f"Fecha: {datetime.now():%Y-%m-%d %H:%M}", f"Modelo: {A.MODEL}",
              f"Prompt {A.PROMPT_VERSION}", ""] + summary + [
        "", f"Truncamiento (límite {TRUNCATION_NUM_PREDICT} tokens): {truncation} - {trunc_detail}",
        f"Texto erróneo detectado: {'OK' if wrong_ok else 'REVISAR'}"] + [f"  - {item}" for item in wrong_detail] + [
        f"Instrumentos con error: {problems}"]
    save("RESUMEN.txt", "\n".join(report))
    print(f"\nResultados guardados en: {OUT_DIR}")
    print("Revisa cada *_analisis_qwen.txt junto a su *_validacion.json y envía RESUMEN.txt para la revisión.")
    # 0 solo si todo es concluyente y correcto; NO_CONCLUYENTE, NO_EJECUTADA o REVISAR dan 2.
    return 0 if problems == 0 and truncation == "OK" and wrong_ok else 2


if __name__ == "__main__":
    started = time.time()
    code = main(sys.argv[1:])
    print(f"Tiempo total: {time.time() - started:.1f} s")
    sys.exit(code)
