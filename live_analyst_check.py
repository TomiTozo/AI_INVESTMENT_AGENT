"""
Pruebas REALES del Analista IA en tu PC (Supabase y Ollama/Qwen reales). SOLO LECTURA.

Qué hace:
  1. Comprueba que Ollama responde en localhost y que el modelo está instalado.
  2. Analiza varios instrumentos de distintos mercados (lee Supabase solo con las funciones de
     lectura de dashboard_data) y guarda, por cada uno, el contexto, el texto de Qwen y la validación.
  3. Fuerza una respuesta TRUNCADA (límite de tokens bajo) y comprueba que se detecta.
  4. Valida un texto DELIBERADAMENTE ERRÓNEO construido con los datos reales y comprueba que el
     validador lo detecta (sin llamar al modelo).
No escribe en Supabase ni ejecuta operaciones. Solo crea archivos de texto en la carpeta de resultados.

Uso desde C:\\AI_INVESTMENT_AGENT:
    .\\.venv\\Scripts\\python.exe tests\\live_analyst_check.py
    .\\.venv\\Scripts\\python.exe tests\\live_analyst_check.py SPY 7203.T BTC-USD
"""

import json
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


def save(name, text):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / name).write_text(text, encoding="utf-8")


def summary_line(symbol, result):
    counts = {s: sum(1 for w in result["validation"] if w["severity"] == s) for s in ("ALTA", "MEDIA", "BAJA")}
    return (f"{symbol:10s} {result['validation_status']:18s} ALTA={counts['ALTA']:<3d} MEDIA={counts['MEDIA']:<3d} "
            f"BAJA={counts['BAJA']:<3d} total={result['seconds']:>6.1f} s  modelo={result['seconds_model']:>6.1f} s")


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

    print("\n3) Respuesta truncada forzada (límite de 150 tokens)")
    truncated_ok = None
    if first_ok:
        saved = A.NUM_PREDICT
        try:
            A.NUM_PREDICT = 150
            res = A.analyze_instrument(first_ok[0], base_url=A.OLLAMA_URL)
            truncated_ok = res["validation_status"] == "CON_ERRORES" and any(
                w["code"] in ("RESPUESTA_TRUNCADA", "SECCION_FALTANTE") for w in res["validation"])
            print(f"   {'OK' if truncated_ok else 'REVISAR'}: estado {res['validation_status']}; "
                  f"códigos {sorted({w['code'] for w in res['validation']})[:6]}")
        except A.AnalystError as error:
            print(f"   ERROR: {error}")
        finally:
            A.NUM_PREDICT = saved

    print("\n4) Texto deliberadamente erróneo con datos reales (sin modelo)")
    wrong_ok = None
    if first_ok:
        facts, context = A.build_context(first_ok[0])
        sma20, sma50 = facts.get("sma20"), facts.get("sma50")
        wrong = (
            "## 1. Resumen ejecutivo\nResumen.\n## 2. Hechos observados en los datos\n"
            + (f"[HECHO] SMA20: {sma50:.2f}.\n" if sma20 and sma50 else "[HECHO] El RSI14 es 99.9.\n")
            + "[HECHO] La tendencia es alcista y se recomienda comprar.\n"
        )
        codes = {w["code"] for w in A.validate_analysis(wrong, facts, context)}
        wrong_ok = bool({"RECOMENDACION"} & codes) and bool({"CIFRA_METRICA_DISTINTA", "NUMERO_NO_RESPALDADO"} & codes)
        print(f"   {'OK' if wrong_ok else 'REVISAR'}: códigos detectados {sorted(codes)[:8]}")

    report = ["RESUMEN DE PRUEBAS REALES", f"Fecha: {datetime.now():%Y-%m-%d %H:%M}", f"Modelo: {A.MODEL}",
              f"Prompt {A.PROMPT_VERSION}", ""] + summary + [
        "", f"Truncamiento detectado: {truncated_ok}", f"Texto erróneo detectado: {wrong_ok}",
        f"Instrumentos con error: {problems}"]
    save("RESUMEN.txt", "\n".join(report))
    print(f"\nResultados guardados en: {OUT_DIR}")
    print("Revisa cada *_analisis_qwen.txt junto a su *_validacion.json y envía RESUMEN.txt para la revisión.")
    return 0 if problems == 0 and truncated_ok is not False and wrong_ok is not False else 2


if __name__ == "__main__":
    started = time.time()
    code = main(sys.argv[1:])
    print(f"Tiempo total: {time.time() - started:.1f} s")
    sys.exit(code)
