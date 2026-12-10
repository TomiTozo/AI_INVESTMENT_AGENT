"""
AI Investment Agent - Analista IA local (versión 2).

Flujo:
  1. Lee de Supabase (SOLO LECTURA) los datos reales de un instrumento,
     reutilizando las funciones de src/dashboard_data.py.
  2. src/analyst_facts.py calcula los hechos numéricos (sin IA, sin red).
  3. Qwen (Ollama, local) interpreta esos hechos y redacta el análisis.
  4. Un validador revisa la respuesta y emite ADVERTENCIAS. No corrige ni
     reescribe el texto del modelo.

No ejecuta ni propone órdenes de compra o venta. No escribe en Supabase.

Uso desde C:\\AI_INVESTMENT_AGENT:
    .\\.venv\\Scripts\\python.exe -m src.ai_analyst --check
    .\\.venv\\Scripts\\python.exe -m src.ai_analyst SPY --context
    .\\.venv\\Scripts\\python.exe -m src.ai_analyst SPY

--check SOLO comprueba que Ollama responde en localhost:11434 y que el modelo
figura en /api/tags. No carga el modelo, no genera texto y no consulta Supabase.

src.dashboard_data (lectura de Supabase) se importa solo cuando se piden datos;
el validador y el cliente de Ollama funcionan sin él.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import re
import sys
import time
import unicodedata
from urllib.parse import urlparse

import requests

from src.analyst_facts import FACTS_VERSION, FactsError, compute_facts, render_context

PROMPT_VERSION = "2.3"

OLLAMA_URL = "http://localhost:11434"
MODEL = "qwen3.5:9b"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

DEFAULT_TIMEOUT = 300      # segundos de espera para la respuesta del modelo
NUM_CTX = 8192             # ventana de contexto solicitada a Ollama
NUM_PREDICT = 2500         # tope de tokens de la respuesta
TEMPERATURE = 0.1
SEED = 42                  # semilla fija: facilita comparar versiones (no garantiza salida idéntica)

SECTIONS = [
    "Resumen ejecutivo",
    "Hechos observados en los datos",
    "Interpretación técnica",
    "Señales favorables",
    "Señales desfavorables",
    "Riesgos y limitaciones",
    "Escenarios posibles",
    "Información adicional necesaria",
]

DISCLAIMER = (
    "Aviso: análisis generado por un modelo de IA local a partir de datos "
    "técnicos almacenados. No es una recomendación de inversión ni una orden "
    "de compra o venta. Toda decisión y operación es del usuario."
)

SYSTEM_PROMPT = """Eres un analista financiero cuantitativo prudente. Escribes siempre en español.
Recibirás datos reales de UN instrumento, ya calculados por un programa. Tu tarea es INTERPRETARLOS, no recalcularlos.

REGLAS DE CONTENIDO
1. Usa SOLO los datos entregados. No inventes precios, cifras, fechas, noticias, resultados de empresas, fundamentales ni eventos. No hagas cálculos propios: cita las cifras tal como aparecen.
2. Las señales favorables y desfavorables salen EXCLUSIVAMENTE de la sección «CONDICIONES OBJETIVAS»: favorable = condición cumplida («Sí»); desfavorable = condición no cumplida («No»). No presentes como señal nada que no figure allí. Un nivel de precio o un extremo del período no es una señal favorable.
3. No describas patrones, secuencias ni el orden de los cierres por tu cuenta. Para el comportamiento reciente cita solo lo que dice «SECUENCIA RECIENTE DE CIERRES» (racha actual, cuántas sesiones fueron al alza o a la baja). Un cambio marcado «NO continuo» no es una sesión: no lo cuentes en rachas ni conteos.
4. RSI14: indica solo su zona, su posición frente a 50, su cambio y su historial, tal como los entrega el programa. No infieras presión compradora o vendedora, agotamiento, divergencias ni rebotes. Un RSI en zona neutra no es una señal por sí mismo.
5. Máximos y mínimos son extremos de CIERRE del período disponible (su duración figura en «RANGO DEL HISTORIAL DISPONIBLE»): llámalos así. No uses «máximo histórico» ni «mínimo histórico». No uses las palabras «soporte» ni «resistencia» salvo que la sección «NIVELES CALCULADOS» entregue niveles; si los entrega, usa solo esos niveles y su método.
6. Sin datos de volumen no puedes hablar de presión compradora o vendedora ni de la fuerza de un movimiento.
7. Los indicadores técnicos describen el pasado: no son predicciones. No asignes probabilidades. Evita lenguaje concluyente (confirma, demuestra, claramente) y adjetivos de intensidad sin cifra (significativamente, fuertemente).
8. Respeta el estado de frescura del contexto: no digas que los datos están desactualizados si el contexto dice AL DÍA. Si el contexto indica que la tendencia está EN CONFLICTO, no presentes ninguna tendencia como hecho: menciona el conflicto.
9. Causas externas (noticias, macroeconomía, resultados) solo pueden aparecer como [HIPÓTESIS] y aclarando que requieren verificación externa.
10. NO emitas recomendaciones ni órdenes de comprar, vender, mantener, aumentar o reducir posiciones. Describe condiciones y riesgos, no instrucciones.
11. Si los datos son escasos, hay advertencias o hay diferencias entre datos almacenados y recalculados, dilo en la sección 6. Si la «VERIFICACIÓN DE INDICADORES» marca un indicador como DIFIERE o NO VERIFICABLE, menciónalo en la sección 6.
12. RETORNOS: nombra cada retorno con su etiqueta exacta del contexto («5 sesiones», «21 sesiones», «mes en curso», «último mes completo»). Un retorno de 21 sesiones NO es un retorno mensual. No presentes como confirmado un valor marcado NO verificable.

ETIQUETAS: cada línea de las secciones 2 a 8 comienza con una de estas etiquetas, y no se permiten otras:
[HECHO] dato del contexto citado con su valor (solo en la sección 2).
[INFERENCIA] conclusión razonable derivada de los datos; termina con «(base: dato citado)» (secciones 3, 4 y 5).
[RIESGO] o [LIMITACIÓN] (sección 6).
[HIPÓTESIS] posibilidad que los datos no permiten confirmar (sección 7).
[DATO FALTANTE] información externa que haría falta (sección 8).

FORMATO: responde únicamente con estos ocho encabezados, en este orden y con esta numeración exacta:
## 1. Resumen ejecutivo
## 2. Hechos observados en los datos
## 3. Interpretación técnica
## 4. Señales favorables
## 5. Señales desfavorables
## 6. Riesgos y limitaciones
## 7. Escenarios posibles
## 8. Información adicional necesaria
Sección 1: 3 a 4 líneas, sin etiquetas ni viñetas. Secciones 2 a 8: una línea por afirmación, cada una con su etiqueta. Sección 4 = condiciones favorables y sección 5 = desfavorables, tomadas de CONDICIONES OBJETIVAS; si no hay ninguna, escribe una línea [INFERENCIA] que lo indique.
Sección 7: exactamente tres líneas, en este orden y con esta forma: «[HIPÓTESIS] Escenario alcista: si ocurre X, se observaría Y», «[HIPÓTESIS] Escenario lateral: si …, …» y «[HIPÓTESIS] Escenario bajista: si …, …». La condición debe ser observable y usar solo valores del contexto (por ejemplo la SMA20 o la SMA50 actuales), aclarando que esos valores cambian cada día.
Sección 8: qué datos externos faltan (por ejemplo volumen, fundamentales, noticias, contexto macroeconómico, horizonte y perfil de riesgo del usuario)."""


class AnalystError(Exception):
    """Error controlado del analista (mensaje pensado para el usuario)."""


# ------------------------------------------------------------------ utilidades
def _ensure_local(base_url):
    """
    Exige una URL de Ollama local y simple: http://<localhost|127.0.0.1|[::1]>[:puerto][/].
    Rechaza otros protocolos (https, file, ftp…), credenciales, rutas, parámetros, espacios y
    puertos inválidos. Devuelve la URL sin barra final.
    """
    if not isinstance(base_url, str) or base_url != base_url.strip() or any(
            ch.isspace() or ord(ch) < 32 or ch in "\\@" for ch in base_url):
        raise AnalystError(f"La URL de Ollama no es válida: {base_url!r}")
    parsed = urlparse(base_url)
    host = parsed.hostname
    if host not in LOCAL_HOSTS:
        raise AnalystError(
            f"La conexión con Ollama debe ser local (localhost); se recibió: {host}"
        )
    if parsed.scheme != "http":
        raise AnalystError(
            f"La conexión con Ollama local debe usar http://; se recibió: {parsed.scheme or 'sin protocolo'}"
        )
    if parsed.username or parsed.password or parsed.params or parsed.query or parsed.fragment \
            or parsed.path not in ("", "/"):
        raise AnalystError(
            "La URL de Ollama solo puede indicar protocolo, host local y puerto (sin usuario, ruta ni parámetros)."
        )
    try:
        port = parsed.port
    except ValueError:
        port = -1
    if port is not None and not 1 <= port <= 65535:
        raise AnalystError(f"Puerto de Ollama no válido en {base_url!r}")
    return base_url.rstrip("/")


def _session():
    """Sesión HTTP que ignora variables de proxy del sistema (conexión local directa)."""
    session = requests.Session()
    session.trust_env = False
    return session


def _check_timeout(timeout):
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout > 0:
        raise AnalystError(f"El tiempo de espera debe ser un número positivo de segundos; se recibió: {timeout!r}")


def _context_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


# --------------------------------------------------------------- datos (Supabase)
def _data_layer():
    """
    Importa src.dashboard_data solo cuando se necesitan datos (funciones de LECTURA:
    load_instruments, load_history). Así el validador y el cliente de Ollama no
    dependen de Supabase.
    """
    from src import dashboard_data
    return dashboard_data


def find_instrument(symbol):
    """Busca el instrumento por símbolo (sin distinguir mayúsculas)."""
    data = _data_layer()
    try:
        instruments = data.load_instruments()
    except data.DataError as error:
        raise AnalystError(f"No se pudo leer Supabase: {error}") from None

    if instruments.empty:
        raise AnalystError("La tabla `instruments` está vacía.")

    wanted = symbol.strip().upper()
    match = instruments[instruments["symbol"].str.upper() == wanted]
    if match.empty:
        close = difflib.get_close_matches(
            wanted, list(instruments["symbol"].str.upper()), n=5, cutoff=0.5
        )
        hint = f" ¿Quisiste decir: {', '.join(close)}?" if close else ""
        raise AnalystError(f"Símbolo no encontrado en Supabase: {symbol}.{hint}")
    return match.iloc[0]


def build_context(symbol, today=None):
    """
    Lee datos reales (solo lectura) y calcula los hechos.
    Devuelve (hechos: dict, texto_para_el_modelo: str).
    """
    instrument = find_instrument(symbol)

    data = _data_layer()
    try:
        history = data.load_history(instrument["id"])
    except data.DataError as error:
        raise AnalystError(f"No se pudo leer el historial: {error}") from None

    try:
        facts = compute_facts(instrument, history, today=today)
    except FactsError as error:
        raise AnalystError(
            f"{instrument['symbol']} no tiene precios almacenados válidos en Supabase ({error})"
        ) from None

    return facts, render_context(facts)


# --------------------------------------------------------------------- Ollama
def check_ollama(base_url=OLLAMA_URL, model=MODEL):
    """Comprueba que Ollama responde y que el modelo está instalado."""
    base_url = _ensure_local(base_url)
    try:
        with _session() as session:
            # Sin seguir redirecciones: la conexión no debe salir de localhost.
            response = session.get(f"{base_url}/api/tags", timeout=10, allow_redirects=False)
    except requests.exceptions.ConnectionError:
        raise AnalystError(
            "Ollama no responde en " + base_url + ". Abre la aplicación Ollama "
            "o ejecuta `ollama serve` y vuelve a intentarlo."
        ) from None
    except requests.exceptions.RequestException as error:
        raise AnalystError(f"Error al consultar Ollama: {error}") from None

    if response.status_code != 200:
        raise AnalystError(f"Ollama devolvió HTTP {response.status_code} en /api/tags.")
    try:
        names = [str(m.get("name", "")) for m in response.json()["models"]]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise AnalystError(
            "Respuesta de /api/tags con formato inesperado (no parece Ollama). "
            "Revisa qué programa está usando el puerto."
        ) from None
    if model not in names:
        raise AnalystError(
            f"El modelo {model} no está instalado. Modelos disponibles: "
            f"{', '.join(names) or 'ninguno'}. Instálalo con: ollama pull {model}"
        )
    return names


def ask_model(context_text, base_url=OLLAMA_URL, model=MODEL, timeout=DEFAULT_TIMEOUT, return_meta=False):
    """
    Envía el contexto a Qwen vía API local de Ollama y devuelve el texto.
    Con return_meta=True devuelve (texto, {"done_reason": …}) para detectar respuestas truncadas.
    """
    base_url = _ensure_local(base_url)
    _check_timeout(timeout)
    payload = {
        "model": model,
        "stream": False,
        "think": False,  # sin cadena de razonamiento: respuesta directa
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": "Analiza el siguiente instrumento usando únicamente estos datos.\n\n"
                + context_text,
            },
        ],
        "options": {
            "temperature": TEMPERATURE,
            "seed": SEED,
            "num_ctx": NUM_CTX,
            "num_predict": NUM_PREDICT,
        },
    }
    try:
        with _session() as session:
            response = session.post(f"{base_url}/api/chat", json=payload, timeout=timeout,
                                    allow_redirects=False)
    except requests.exceptions.ConnectionError:
        raise AnalystError(
            "Ollama no responde. Abre la aplicación Ollama o ejecuta `ollama serve`."
        ) from None
    except requests.exceptions.Timeout:
        raise AnalystError(
            f"Ollama no respondió en {timeout} s. Prueba de nuevo o aumenta --timeout."
        ) from None
    except requests.exceptions.RequestException as error:
        raise AnalystError(f"Error de comunicación con Ollama: {error}") from None

    if response.status_code == 404:
        raise AnalystError(
            f"Ollama no encontró el modelo {model}. Instálalo con: ollama pull {model}"
        )
    if response.status_code != 200:
        raise AnalystError(
            f"Ollama devolvió HTTP {response.status_code}: {response.text[:300]}"
        )

    try:
        data = response.json()
    except ValueError:
        raise AnalystError("Respuesta de Ollama con formato inesperado (no es JSON).") from None
    if isinstance(data, dict) and data.get("error"):
        raise AnalystError(f"Ollama devolvió un error: {str(data['error'])[:300]}")
    try:
        content = data["message"]["content"]
    except (KeyError, TypeError):
        raise AnalystError("Respuesta de Ollama con formato inesperado.") from None
    if not isinstance(content, str):
        raise AnalystError("Respuesta de Ollama con formato inesperado (contenido no es texto).")

    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    if not content:
        raise AnalystError("El modelo devolvió una respuesta vacía.")
    if return_meta:
        return content, {"done_reason": data.get("done_reason") if isinstance(data, dict) else None}
    return content


# ------------------------------------------------------------------ validador
# El validador SOLO emite advertencias. Nunca modifica el texto del modelo.
SEVERITY_ORDER = {"ALTA": 0, "MEDIA": 1, "BAJA": 2}

# Estado global del análisis según la advertencia más grave.
STATUS_TEXT = {
    "SIN_OBSERVACIONES": "el validador no encontró problemas (no garantiza que el análisis sea correcto)",
    "CON_ADVERTENCIAS": "revisar las observaciones de severidad media o baja antes de usar el análisis",
    "CON_ERRORES": "hay errores graves (cifras, contradicciones, recomendaciones o estructura): "
                   "no usar el análisis sin revisarlo frente a los datos",
}


def validation_status(warnings):
    """SIN_OBSERVACIONES / CON_ADVERTENCIAS (solo MEDIA o BAJA) / CON_ERRORES (alguna ALTA)."""
    if not warnings:
        return "SIN_OBSERVACIONES"
    if any(w["severity"] == "ALTA" for w in warnings):
        return "CON_ERRORES"
    return "CON_ADVERTENCIAS"

CANONICAL_TAGS = {
    "HECHO": "[HECHO]",
    "INFERENCIA": "[INFERENCIA]",
    "RIESGO": "[RIESGO]",
    "LIMITACION": "[LIMITACIÓN]",
    "HIPOTESIS": "[HIPÓTESIS]",
    "DATO FALTANTE": "[DATO FALTANTE]",
}
TAGS_BY_SECTION = {
    2: {"HECHO"},
    3: {"INFERENCIA"},
    4: {"INFERENCIA"},
    5: {"INFERENCIA"},
    6: {"RIESGO", "LIMITACION"},
    7: {"HIPOTESIS"},
    8: {"DATO FALTANTE"},
}

_HEADING_RE = re.compile(r"^\s*#{1,6}\s*(\d+)\s*[.)]\s*(.*?)\s*$")
_TAG_RE = re.compile(r"^\s*(?:[-*•]\s*)?\[([^\]]+)\]")
# Cifras: enteros y decimales, con signo opcional; acepta miles con coma (1,234.56)
# y coma decimal (724,75). No toma dígitos pegados a letras (SMA20, RSI14).
_NUM_RE = re.compile(
    r"(?<![\w.,+\-−])([-+−]?)(\d+,\d{1,2}(?!\d)|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?!\w)"
)
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_LIST_MARK_RE = re.compile(r"^\s*\d+[.)]\s")
_NEG_RE = re.compile(r"\b(no|ni|sin|tampoco)\b", re.IGNORECASE)
_CONDITIONAL_RE = re.compile(r"\b(si|cuando|en caso de|siempre que)\b", re.IGNORECASE)
_SCENARIO_CONDITIONAL_RE = re.compile(
    r"\b(?:si|cuando|en caso de|siempre que|de (?:producirse|mantenerse|ocurrir|darse|continuar|romperse|superarse))\b",
    re.IGNORECASE,
)
_SCENARIO_REFERENCE_RE = re.compile(
    r"SMA\s?\d+|\bRSI|\bmedias?\b|m[aá]xim|m[ií]nim|variaci[oó]n|racha|tendencia", re.IGNORECASE
)

_ABOVE = ("por encima de", "sobre", "supera")
_MA_WORDS = re.compile(
    r"\b(?:cierre|precio)\b(?:[^.\n;]|(?<=\d)\.(?=\d)){0,60}?\b(por encima de|por debajo de|sobre|bajo|supera\w*|inferior a)\b"
    r"(?:[^.\n;]|(?<=\d)\.(?=\d)){0,30}?\bSMA\s?(20|50)\b",
    re.IGNORECASE,
)
_MA_SYMBOL = re.compile(r"\b(?:cierre|precio)\s*([<>])\s*SMA\s?(20|50)\b", re.IGNORECASE)
_MA_CROSS_WORDS = re.compile(
    r"\bSMA\s?20\b(?:[^.\n;]|(?<=\d)\.(?=\d)){0,30}?\b(por encima de|por debajo de|sobre|bajo|supera\w*|inferior a)\b"
    r"(?:[^.\n;]|(?<=\d)\.(?=\d)){0,20}?\bSMA\s?50\b",
    re.IGNORECASE,
)
_MA_CROSS_SYMBOL = re.compile(r"\bSMA\s?20\s*([<>])\s*SMA\s?50\b", re.IGNORECASE)

# (código, severidad, patrón, mensaje)
_LINT_RULES = [
    ("RECOMENDACION", "ALTA",
     r"\b(comprar|vender|compraría|vendería)\b|\bse[ñn]al(?:es)? de (?:compra|venta)\b|\brecomend\w+|\brecomienda\w*"
     r"|\brecomiendo\b|\bconviene\w*|\bes (?:buen )?momento de\b|\boportunidad de (?:compra|venta|entrada)\b"
     r"|\b(?:tomar|abrir|cerrar|aumentar|reducir|mantener)\s+(?:una\s+|la\s+|su\s+)?posici\w+"
     r"|\bacumular\b|\btomar ganancias\b|\bstop[- ]?loss\b|\bprecio objetivo\b|\bpunto de entrada\b"
     r"|\bzona de (?:compra|venta|entrada)\b"
     r"|\bbuen(?:a|os|as)?\s+(?:punto|momento|nivel|oportunidad|precio)\s+(?:para|de)\s+(?:entrar|comprar|vender|salir|invertir)"
     r"|\bentrar\s+(?:al|en\s+el)\s+mercado|\b(?:abrir|tomar)\s+(?:una\s+)?posici\w+|\batractiv\w*\s+para\s+(?:invertir|comprar|entrar)"
     r"|\b(?:invertir|inviert\w*)\s+(?:en|ahora|ya)\b",
     "Posible recomendación u orden de compra/venta (puede ser una negación; revísalo). El sistema no emite recomendaciones."),
    ("PREDICCION", "ALTA",
     r"\b(subir[áa]|bajar[áa]|caer[áa]|aumentar[áa]|disminuir[áa]|seguir[áa]\s+(?:subiendo|bajando|cayendo)"
     r"|va a (?:subir|bajar|caer)|inevitablemente|garantiz\w+|con certeza|seguramente"
     r"|rebotar[áa]|repuntar[áa]|se esperan? que)\b",
     "Lenguaje de predicción: los indicadores describen el pasado y no predicen."),
    ("PROBABILIDAD", "MEDIA",
     r"\bprobabilidad(?:es)?\b|\bchances?\b|\bprobablemente\b|\bes (?:muy |poco )?probable\b",
     "Menciona probabilidades: el sistema no las calcula; no deben asignarse."),
    ("PRESION_SIN_VOLUMEN", "MEDIA",
     r"\bpresi[oó]n\s+(?:compradora|vendedora|de\s+venta|de\s+compra|bajista|alcista|vendedor|comprador)\b",
     "Habla de presión compradora/vendedora sin datos de volumen que la respalden."),
    ("MAXMIN_HISTORICO", "MEDIA",
     r"\b(?:m[aá]ximos?|m[ií]nimos?)\s+hist[oó]ric\w+|\bhist[oó]ricamente\b|\ball[- ]time\b",
     "Los extremos son del período disponible en los datos, no históricos."),
    ("CONCLUYENTE", "MEDIA",
     r"\bconfirm\w+|\bdemuestra\w*|\bsin duda\b|\bindudabl\w+|\bclaramente\b",
     "Lenguaje concluyente: los indicadores describen, no confirman."),
    ("PATRON_DE_CIERRES", "BAJA",
     r"\b(secuencia|sucesi[oó]n|consecutiv\w+|racha|descendente|ascendente|escalonad\w+)\b",
     "Describe un patrón de cierres: contrástalo con «SECUENCIA RECIENTE DE CIERRES» del contexto."),
    ("INTENSIFICADOR", "BAJA",
     r"\b(significativ\w+|fuertemente|dr[aá]stic\w+|contundent\w+|dram[aá]tic\w+)\b",
     "Adjetivo de intensidad sin cifra de respaldo."),
]
_WORD_NUM = {"cero": 0, "ninguna": 0, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4,
             "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10}
_UP_WORDS = r"al alza|alcistas?|ascendentes?|ascenso"
_DOWN_WORDS = r"a la baja|bajistas?|descendentes?|descenso|ca[ií]da"
_NUMBER = r"(?<!\w)(\d+|" + "|".join(_WORD_NUM) + r")"
_SESSION_NOUN = r"(?:sesiones|cierres|d[ií]as|ruedas)"
_STREAK_DIR = r"(" + _UP_WORDS + "|" + _DOWN_WORDS + r")"
# Afirmaciones sobre la racha ACTUAL. Se exige la longitud exacta calculada por el programa.
_STREAK_CLAIMS = [
    re.compile(_NUMBER + r"\s+" + _SESSION_NOUN + r"\s+consecutiv\w+\s+" + _STREAK_DIR, re.IGNORECASE),
    re.compile(r"racha\s+(?:actual\s+)?de\s+" + _NUMBER + r"\s+" + _SESSION_NOUN + r"\s+(?:consecutiv\w+\s+)?"
               + _STREAK_DIR, re.IGNORECASE),
    re.compile(r"\b(?:lleva|acumula|suma|encadena|completa|registra)\s+" + _NUMBER + r"\s+" + _SESSION_NOUN
               + r"\s+(?:consecutiv\w+\s+)?" + _STREAK_DIR, re.IGNORECASE),
    re.compile(_NUMBER + r"\s+(alzas|subidas|ascensos|bajas|ca[ií]das|descensos)\s+consecutiv\w+", re.IGNORECASE),
]
_STREAK_UP_NOUNS = re.compile(r"alzas|subidas|ascensos", re.IGNORECASE)
# Indicios de que la racha descrita es de otro período (fechas, meses, «entre … y …»): no es la actual.
_HISTORICAL_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}|\b(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre"
    r"|noviembre|diciembre)\b|\bentre\s+(?:el|los|las)\b|\bhist[oó]ric|\ben\s+el\s+pasado\b",
    re.IGNORECASE,
)
_RECENT_CLAIM = re.compile(
    r"[úu]ltim\w+\s+" + _NUMBER + r"\s+(?:cierres|sesiones|d[ií]as|variaciones(?:\s+diarias)?)\b[^.\n]{0,60}?\b("
    + _UP_WORDS + "|" + _DOWN_WORDS + r")",
    re.IGNORECASE,
)
# Conteos explícitos: «3 al alza», «dos sesiones a la baja»
_COUNT_CLAIM = re.compile(
    _NUMBER + r"\s+(?:(?:sesiones|cierres|d[ií]as|variaciones)\s+)?(al alza|a la baja)\b", re.IGNORECASE
)
_UP_RE = re.compile(_UP_WORDS, re.IGNORECASE)


def _as_int(token):
    token = token.lower()
    return int(token) if token.isdigit() else _WORD_NUM.get(token)


def _recent_signs(facts):
    """
    Signos (+1/-1/0) de los cambios diarios CONTINUOS más recientes entregados por el programa.
    Un cambio no continuo (registro descartado o hueco de días) corta la secuencia: lo anterior no se usa.
    """
    signs = []
    for row in facts.get("recent_rows", []):
        change = row.get("change_pct")
        if row.get("continuous") is False:
            signs = []
            continue
        if change is not None:
            signs.append(1 if change > 1e-12 else (-1 if change < -1e-12 else 0))
    return signs


def check_recent_claims(line, facts):
    """Compara afirmaciones sobre las últimas sesiones con los datos calculados por el programa."""
    issues = []
    signs = _recent_signs(facts)
    streak = facts.get("streak")
    seen = []
    historical = bool(_HISTORICAL_RE.search(line))
    for pattern in _STREAK_CLAIMS:
        for match in pattern.finditer(line):
            if any(a < match.end() and match.start() < b for a, b in seen):
                continue                                  # la misma afirmación ya fue evaluada
            seen.append((match.start(), match.end()))
            if _negated(line, match.start(), span=20):   # «no hay tres sesiones consecutivas…»
                continue
            if historical:
                continue   # racha de otro período: no es la racha actual (no verificable con estos hechos)
            word = match.group(2)
            says_up = bool(_UP_RE.fullmatch(word) or _STREAK_UP_NOUNS.fullmatch(word))
            n = _as_int(match.group(1))
            real_dir = None if not streak else {"al alza": True, "a la baja": False}.get(streak["direction"])
            if streak is None or real_dir is None or real_dir != says_up or n != streak["length"]:
                real = ("no verificable (el último cambio no es continuo o no hay datos)" if not streak
                        else f"{streak['length']} {'sesión' if streak['length'] == 1 else 'sesiones'} {streak['direction']}")
                issues.append(f"Afirma una racha actual de {n} sesiones {'al alza' if says_up else 'a la baja'}; "
                              f"la racha calculada es: {real}.")
    for match in _RECENT_CLAIM.finditer(line):
        n = _as_int(match.group(1))
        if not n or n > len(signs):
            continue
        sub = signs[-n:]
        up, down = sub.count(1), sub.count(-1)
        clause = re.split(r"[;\n]|\.(?!\d)", line[match.end(1):])[0]
        counts = [(_as_int(c.group(1)), c.group(2).lower()) for c in _COUNT_CLAIM.finditer(clause)]
        if counts:  # «hubo 3 al alza y 2 a la baja»: se comparan los conteos
            for claimed, direction in counts:
                actual = up if direction == "al alza" else down
                if claimed is not None and claimed != actual:
                    issues.append(f"Afirma {claimed} sesiones {direction} en las últimas {n}; "
                                  f"el programa calcula {up} al alza y {down} a la baja.")
            continue
        if _NEG_RE.search(line[match.start(): match.start(2)]):  # «no fueron bajistas»
            continue
        says_up = bool(_UP_RE.fullmatch(match.group(2)))
        if (says_up and not up > down) or (not says_up and not down > up):
            issues.append(f"Describe las últimas {n} sesiones como {'alcistas' if says_up else 'bajistas'}, "
                          f"pero el programa calcula {up} al alza y {down} a la baja.")
    return issues


# --- asociación cifra ↔ métrica (RSI14, SMA20, SMA50, cierre, máximo/mínimo del período)
_METRIC_RE = re.compile(
    r"\b(?:(?P<ext>m[aá]xim[oa]|m[ií]nim[oa])(?:\s+de\s+cierre)?|(?P<rsi>RSI)(?:\s?14)?"
    r"|SMA\s?(?P<sma>20|50)|(?P<close>cierre|precio))\b",
    re.IGNORECASE,
)
_CLAUSE_END_RE = re.compile(r"[;\n]|\.(?!\d)")
# Si entre la métrica y la cifra aparece una comparación u otra magnitud, la cifra no es el valor de la métrica.
_ASSOC_BLOCK_RE = re.compile(
    r"encima|debajo|\bsobre\b|\bbajo\b|supera|inferior|superior|frente|respecto|distancia|diferencia"
    r"|\bentre\b|umbral|cambio|variaci|desde|hasta|historial|promedio|\bmedia|[úu]ltim|sesion|semana|\bmes|\bbase\b"
    r"|\bbaj[ae]n?\b|\bsub[ae]n?\b|\bca(?:e|en|iga|igan)\b|\bcay[óo]\b|\bbaj[óo]\b|\bsubi[óo]\b|perfor|\brompe|\bcruza|\bsi\b"
    r"|[<>≥≤=]",
    re.IGNORECASE,
)
# Palabras inmediatamente anteriores que indican otra magnitud («mínimo del RSI14», «cierre anterior»).
_ASSOC_LOOKBACK_RE = re.compile(
    r"(?:m[aá]xim|m[ií]nim|cambio|variaci|distancia|anterior|previ|inicial|primer|promedio)\w*"
    r"(?:\s+\w+){0,2}\s*$",
    re.IGNORECASE,
)
_ENUM_JOIN_RE = re.compile(r"^\s*(?:y|e|,)\s*(?:la|el|los|las)?\s*$", re.IGNORECASE)
_UNIT_AFTER_RE = re.compile(r"^\s*(?:%|puntos\b|pp\b|p\.\s?p\.)", re.IGNORECASE)


def _date_closes(facts):
    """Cierres que el programa entregó asociados a una fecha concreta."""
    out = {}
    for row in facts.get("recent_rows") or []:
        out[_fmt_day(row["date"])] = row["close"]
    window = facts.get("window") or {}
    for key_close, key_date in (("max_close", "max_date"), ("min_close", "min_date")):
        if window.get(key_date) is not None:
            out[_fmt_day(window[key_date])] = window[key_close]
    for r in (facts.get("ret_5"), facts.get("ret_21")):
        if r:
            out[_fmt_day(r["base_date"])] = r["base_close"]
    return out


def _fmt_day(value):
    return str(value)[:10]


def check_metric_values(line, facts):
    """
    Comprueba que una cifra escrita junto a una métrica sea el valor calculado de ESA métrica
    (p. ej. «SMA20: 751.28» es una cifra real del contexto, pero corresponde a la SMA50).
    Es conservador: si la cifra está separada por una comparación, un porcentaje u otra magnitud, no se evalúa.
    """
    issues = []
    numbers = _extract_numbers(line)
    if not numbers:
        return issues
    masked = _mask_dates(line)
    matches = list(_METRIC_RE.finditer(masked))
    window = facts.get("window") or {}
    rsi_info = facts.get("rsi_info") or {}
    date_closes = None

    for i, m in enumerate(matches):
        nxt = matches[i + 1].start() if i + 1 < len(matches) else len(line)
        end_clause = _CLAUSE_END_RE.search(line, m.end())
        region_end = min(nxt, end_clause.start() if end_clause else len(line))
        region = [n for n in numbers if m.end() <= n["start"] < region_end]
        if not region:
            continue
        first = region[0]
        between = masked[m.end(): first["start"]]
        before = line[max(0, m.start() - 25): m.start()]
        kind = next(k for k in ("ext", "rsi", "sma", "close") if m.group(k))

        if _UNIT_AFTER_RE.match(line[first["end"]:]) or _ASSOC_BLOCK_RE.search(between):
            continue
        if kind != "ext" and _ASSOC_LOOKBACK_RE.search(before):
            continue

        # ¿enumeración («SMA20 y SMA50: 730.70 y 751.28») o grupo entre paréntesis?
        enum = i > 0 and _ENUM_JOIN_RE.match(masked[matches[i - 1].end(): m.start()])
        if enum or between.rstrip().endswith("("):
            close_paren = line.find(")", first["start"])
            limit = region_end if enum or close_paren < 0 else min(region_end, close_paren)
            candidates = [n for n in region if n["start"] < limit
                          and not _UNIT_AFTER_RE.match(line[n["end"]:])]
        else:
            candidates = [first]

        date_match = _DATE_RE.search(line[m.end(): first["start"]]) or re.match(
            r"\s*(?:del|\(|,)?\s*(\d{4}-\d{2}-\d{2})", line[first["end"]:])
        day = date_match.group(date_match.lastindex or 0) if date_match else None
        if kind == "rsi":
            if day:   # «RSI14 del 2026-12-07: 42.0»: se compara con el valor de esa fecha
                rsi_by_day = {_fmt_day(d): v for d, v in rsi_info.get("recent") or []}
                for key in ("min", "max"):
                    if rsi_info.get(f"{key}_date") is not None:
                        rsi_by_day.setdefault(_fmt_day(rsi_info[f"{key}_date"]), rsi_info[key])
                if day not in rsi_by_day:
                    continue
                expected, label = rsi_by_day[day], f"el RSI14 del {day}"
            else:
                expected, label = facts.get("rsi14"), "el RSI14"
        elif kind == "sma":
            expected, label = facts.get(f"sma{m.group('sma')}"), f"la SMA{m.group('sma')}"
        elif kind == "close":
            if day:
                date_closes = date_closes if date_closes is not None else _date_closes(facts)
                if day not in date_closes:
                    continue  # fecha no verificable aquí (la revisa FECHA_NO_RESPALDADA)
                expected, label = date_closes[day], f"el cierre del {day}"
            else:
                expected, label = facts.get("close"), "el cierre actual"
        else:
            is_max = m.group("ext").lower().startswith("máx") or m.group("ext").lower().startswith("max")
            clause_start = max((c.end() for c in _CLAUSE_END_RE.finditer(line, 0, m.start())), default=0)
            if re.search(r"\bRSI", line[clause_start: m.start()], re.IGNORECASE):
                expected = rsi_info.get("max" if is_max else "min")
                label = f"el {'máximo' if is_max else 'mínimo'} del RSI14 del período"
            else:
                expected = window.get("max_close" if is_max else "min_close")
                label = f"el {'máximo' if is_max else 'mínimo'} de cierre del período"

        if expected is None:
            continue
        if not any(_same(expected, n["value"], n["decimals"], n["signed"]) for n in candidates):
            tokens = " / ".join(n["token"] for n in candidates)
            issues.append(f"La cifra {tokens} aparece asociada a {label}, cuyo valor calculado es {expected:,.2f}.")
    return issues


# --- porcentajes y puntos: métrica y signo
_PCT_KEYWORD_RE = re.compile(
    # Relación explícita entre medias: «SMA20 respecto a la SMA50», «brecha entre la SMA20 y la SMA50»
    r"(?P<gap>SMA\s?20\s+(?:respecto|frente|en\s+relaci[oó]n)\s+(?:a\s+)?(?:la\s+)?SMA\s?50"
    r"|(?:entre|brecha|diferencia)\s+(?:de\s+)?(?:la\s+)?SMA\s?20\s+y\s+(?:la\s+)?SMA\s?50)"
    r"|(?P<sma>SMA\s?(?:20|50))"
    r"|(?P<sess>\b\d+(?:\s*(?:,|y)\s*\d+)*\s+(?P<sessword>sesiones|ruedas|registros))"
    r"|(?P<mtd>\bmes\s+(?:en\s+curso|actual|del\s+[úu]ltimo\s+dato)\b|\ben\s+lo\s+que\s+va\s+del\s+mes\b|\beste\s+mes\b)"
    r"|(?P<lastm>\b[úu]ltimo\s+mes(?:\s+completo)?\b|\bmes\s+(?:anterior|pasado|completo)\b)"
    r"|(?P<mname>\b(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre)\b)"
    r"|(?P<monthly>\bmensual\b|\bdel mes\b|\ben el mes\b)"
    r"|(?P<daily>\bdiari[ao]\b|[úu]ltima sesi[oó]n|\bhoy\b)"
    r"|(?P<ext>\bm[aá]xim[oa]\b|\bm[ií]nim[oa]\b)"
    r"|(?P<total>\btotal\b|per[ií]odo completo)",
    re.IGNORECASE,
)
_AFTER_CONNECTOR_RE = re.compile(
    r"^\s*(?:por\s+(?:encima|debajo)\s+)?(?:del|de\s+la|de\s+su|de|al|a\s+la|respecto\s+(?:al|a\s+la|a\s+ese|a\s+esa|a\s+su|a)"
    r"|frente\s+(?:al|a\s+la|a)|desde\s+(?:el|la|su)|bajo\s+(?:el|la)|sobre\s+(?:el|la))\s+(?:\w+\s+)?$",
    re.IGNORECASE,
)
_ENUM_SEP_RE = re.compile(r"^\s*(?:,|y|e)\s*(?:la|el|las|los|de|del)?\s*$", re.IGNORECASE)
# Para porcentajes, «(base: …)» abre una cita de valores sin métrica propia.
_PCT_CLAUSE_END_RE = re.compile(r"[;\n]|\.(?!\d)|\(\s*base\s*:", re.IGNORECASE)
_NEG_WORDS_RE = re.compile(
    r"ca[ií]d|cay[óo]|\bbaj[óoa]\b|bajada|descen|retroce|p[eé]rdid|perdi[óo]|disminu|negativ|por\s+debajo"
    r"|inferior|\bced(?:e|i[óo])\b|a\s+la\s+baja",
    re.IGNORECASE,
)
_POS_WORDS_RE = re.compile(
    r"\bsub(?:e|i[óo]|ida)\b|al\s+alza|ascen|aument|ganan|gan[óo]|avanz|positiv|por\s+encima|superior|repunt"
    r"|crec|\bsobre\b",
    re.IGNORECASE,
)


def _clauses(line, pattern=_CLAUSE_END_RE):
    """Límites (inicio, fin) de las cláusulas de una línea."""
    bounds, start = [], 0
    for m in pattern.finditer(line):
        bounds.append((start, m.start()))
        start = m.end()
    bounds.append((start, len(line)))
    return bounds


_MONTH_NAMES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
                "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12}


def _period_values(facts):
    """Todas las cifras de período conocidas (nombre, valor), para explicar una atribución equivocada."""
    out = []
    for key, name in (("ret_5", "retorno de 5 sesiones"), ("ret_21", "retorno de 21 sesiones")):
        r = facts.get(key)
        if r and r.get("continuous", True):
            out.append((name, r["value"]))
        elif r:
            out.append((f"variación de {r['periods']} registros NO continuos", r["value"]))
    for key in ("mtd", "last_month"):
        r = (facts.get("month_returns") or {}).get(key)
        if r and r.get("verifiable"):
            out.append(("retorno del " + r["label"], r["value"]))
    if facts.get("return_monthly_pct") is not None:
        out.append(("valor almacenado return_monthly_pct", facts["return_monthly_pct"]))
    if facts.get("return_daily_pct") is not None:
        out.append(("variación diaria almacenada", facts["return_daily_pct"]))
    return out


def _slots(kw, facts, clause=""):
    """
    Métricas que designa una palabra clave, como lista de «ranuras» en orden de lectura.
    «5 y 21 sesiones» produce dos ranuras; las demás palabras clave, una. Cada ranura es una lista de
    candidatos (nombre, valor, bandera). Bandera: False = válido; True = ventana no continua citada como
    sesiones; "almacenado" = valor almacenado no verificable.
    Los valores almacenados se aceptan para un período solo si se verificó que corresponden a ese período,
    o si el texto los cita expresamente como «almacenados».
    """
    stored = facts.get("stored_returns") or {}
    cites_stored = bool(re.search(r"almacenad", clause, re.IGNORECASE))
    monthly_info = stored.get("monthly", {})
    matches = monthly_info.get("matches") or []

    def stored_monthly_for(period_names):
        value = facts.get("return_monthly_pct")
        if value is None:
            return []
        if cites_stored or any(m in period_names for m in matches):
            return [("valor almacenado return_monthly_pct", value, False)]
        if not matches:                                   # sin verificar: se acepta solo como advertencia
            return [("valor almacenado return_monthly_pct (no verificado)", value, "almacenado")]
        return []                                         # verificado como OTRO período: no corresponde

    daily_ok = stored.get("daily", {}).get("verifiable", True)
    daily = [("variación diaria almacenada", facts.get("return_daily_pct"),
              False if (daily_ok or cites_stored) else "almacenado")]
    rows = facts.get("recent_rows") or []
    if rows and rows[-1].get("continuous") is not False:
        daily.append(("variación de la última sesión", rows[-1].get("change_pct"), False))
    window = facts.get("window") or {}
    months = facts.get("month_returns") or {}

    def ret(r, label, as_sessions):
        if not r:
            return []
        return [(label, r["value"], as_sessions and not r.get("continuous", True))]

    def month(key):
        r = months.get(key)
        return [("retorno del " + r["label"], r["value"], False)] if r and r.get("verifiable") else []

    calendar_months = ("retorno del mes en curso", "retorno del último mes completo")
    if kw.group("gap"):
        slots = [[("SMA20 respecto a SMA50", facts.get("sma_gap_pct"), False)]]
    elif kw.group("sma"):
        period = re.sub(r"\D", "", kw.group("sma"))
        slots = [[(f"distancia del cierre a la SMA{period}", facts.get(f"dist_sma{period}_pct"), False)]]
    elif kw.group("sess"):
        as_sessions = kw.group("sessword").lower() != "registros"
        slots = []
        for p in re.findall(r"\d+", kw.group("sess")):
            if p == "5":
                slots.append(ret(facts.get("ret_5"), "variación de 5 sesiones", as_sessions))
            elif p == "21":
                slots.append(ret(facts.get("ret_21"), "variación de 21 sesiones", as_sessions)
                             + stored_monthly_for(("retorno de 21 sesiones",)))
            elif p == "1":
                slots.append(list(daily))
            else:
                slots.append([])                 # ventana no calculada: no se puede asociar
    elif kw.group("mtd"):
        slots = [month("mtd") + stored_monthly_for(("retorno del mes en curso",))]
    elif kw.group("lastm"):
        slots = [month("last_month") + stored_monthly_for(("retorno del último mes completo",))]
    elif kw.group("mname"):
        number = _MONTH_NAMES[kw.group("mname").lower()]
        slot = []
        for key, name in (("mtd", "retorno del mes en curso"), ("last_month", "retorno del último mes completo")):
            r = months.get(key)
            if r and r.get("verifiable") and re.search(rf"\d{{4}}-{number:02d}\b", r["label"]):
                slot += month(key) + stored_monthly_for((name,))
        slots = [slot]
    elif kw.group("monthly"):
        slots = [month("mtd") + month("last_month") + stored_monthly_for(calendar_months)]
    elif kw.group("daily"):
        slots = [list(daily)]
    elif kw.group("ext"):
        is_max = kw.group("ext").lower().startswith(("máx", "max"))
        slots = [[("distancia al máximo del período" if is_max else "distancia al mínimo del período",
                   window.get("dist_from_max_pct" if is_max else "dist_from_min_pct"), False)]]
    else:
        slots = [[("cambio total del período", window.get("change_total_pct"), False)]]
    return [[c for c in slot if c[1] is not None] for slot in slots]


def _is_sma(kw, period):
    return bool(kw.group("sma")) and period in kw.group("sma")


def check_percent_values(line, facts):
    """
    Porcentajes («%») y puntos de RSI. Cada porcentaje se asocia SOLO con su propia métrica:
      - la palabra clave más cercana anterior a él (sin cruzar el porcentaje anterior), o
      - la que le sigue con un conector («-0.81% de la SMA20», «5.07% sobre el mínimo»), o
      - en enumeraciones («5 y 21 sesiones … -1.91% y -3.71%», «SMA20 y SMA50 (…)»), por orden.
    Si no puede asociarlo con seguridad, no lo evalúa aquí (sigue pasando por NUMERO_NO_RESPALDADO).
    Comprueba la magnitud y el signo o la dirección («subió», «por encima», «caída»…).
    Devuelve [(severidad, código, mensaje)].
    """
    issues = []
    numbers = _extract_numbers(line)
    masked = _mask_dates(line)
    date_changes = {_fmt_day(r["date"]): r["change_pct"] for r in facts.get("recent_rows") or []
                    if r.get("change_pct") is not None and r.get("continuous") is not False}
    rsi_info = facts.get("rsi_info") or {}

    def evaluate(num, unit, candidates, c_start, c_end):
        if not candidates:
            return
        magnitude = [c for c in candidates if abs(abs(round(c[1], num["decimals"])) - abs(num["value"])) < 1e-9]
        if not magnitude:
            names = ", ".join(dict.fromkeys(f"{name} = {v:+.2f}" for name, v, _ in candidates))
            other = [name for name, v in _period_values(facts) if unit == "%"
                     and abs(abs(round(v, num["decimals"])) - abs(num["value"])) < 1e-9]
            hint = f" Esa cifra corresponde a: {', '.join(dict.fromkeys(other))}." if other else ""
            issues.append(("ALTA", "CIFRA_METRICA_DISTINTA",
                           f"La cifra {num['token']}{'%' if unit == '%' else ' puntos'} no corresponde a la métrica "
                           f"que la acompaña ({names}).{hint}"))
            return
        if num["signed"]:
            said, how = (1 if num["value"] > 0 else -1), f"el signo {num['token'][0]}"
        else:
            window_text = line[max(c_start, num["start"] - 45): min(c_end, num["end"] + 30)]
            neg, pos = bool(_NEG_WORDS_RE.search(window_text)), bool(_POS_WORDS_RE.search(window_text))
            said, how = (None, "") if neg == pos else ((1 if pos else -1), "la dirección descrita")
        if said is not None and not any(round(v, num["decimals"]) == 0 or (1 if v > 0 else -1) == said
                                         for _, v, _ in magnitude):
            name, v, _ = magnitude[0]
            issues.append(("ALTA", "SIGNO_CONTRADICE",
                           f"{how.capitalize()} de {num['token']} contradice el dato calculado ({name} = {v:+.2f})."))
            return
        if all(flag for _, _, flag in magnitude):
            clause = line[c_start:c_end]
            stored_cited = all(flag == "almacenado" for _, _, flag in magnitude) and re.search(
                r"almacenad", clause, re.IGNORECASE)
            if not stored_cited:   # citar expresamente el valor «almacenado» no lo presenta como verificado
                issues.append(("MEDIA", "VARIACION_NO_CONTINUA",
                               f"La cifra {num['token']}% se presenta como retorno de un período verificado, pero el "
                               "programa no puede verificarla (registros no continuos o valor almacenado sin confirmar)."))

    for c_start, c_end in _clauses(line, _PCT_CLAUSE_END_RE):
        in_clause = [n for n in numbers if c_start <= n["start"] < c_end]
        tokens = []
        for n in in_clause:
            unit_m = _UNIT_AFTER_RE.match(line[n["end"]:])
            if unit_m:
                tokens.append((n, unit_m.group(0).strip().lower()))
        if not tokens:
            continue
        keywords = list(_PCT_KEYWORD_RE.finditer(masked, c_start, c_end))
        clause_text = line[c_start:c_end]
        pct_tokens = [(n, u) for n, u in tokens if u == "%"]
        next_starts = [n["start"] for n, _ in pct_tokens[1:]] + [c_end]

        # Puntos: solo el cambio del RSI14
        for num, unit in tokens:
            if unit.startswith("punto") and re.search(r"\bRSI", clause_text, re.IGNORECASE) \
                    and rsi_info.get("change_points") is not None:
                evaluate(num, unit, [("cambio del RSI14 (puntos)", rsi_info["change_points"], False)], c_start, c_end)

        cursor = c_start
        enum_slots, enum_index = None, 0
        for (num, unit), next_start in zip(pct_tokens, next_starts):
            own = [k for k in keywords if k.start() >= cursor and k.end() <= num["start"]]
            after = next((k for k in keywords if num["end"] <= k.start() < next_start
                          and _AFTER_CONNECTOR_RE.match(masked[num["end"]: k.start()].replace("%", " ", 1))), None)
            cursor = max(num["end"], after.end() if after else num["end"])
            candidates = None
            if own:
                # ¿enumeración? palabra clave con varias ranuras, o varias palabras clave unidas por «y» / «,»
                group = [own[-1]]
                for k in reversed(own[:-1]):
                    if _ENUM_SEP_RE.match(masked[k.end(): group[0].start()]):
                        group.insert(0, k)
                    else:
                        break
                slots = [slot for k in group for slot in _slots(k, facts, clause_text)]
                if len(slots) > 1:
                    enum_slots, enum_index = slots, 1
                    candidates = slots[0]
                else:
                    enum_slots = None
                    candidates = list(slots[0]) if slots else []
                    if after:
                        if (_is_sma(own[-1], "20") and _is_sma(after, "50")) or (
                                _is_sma(own[-1], "50") and _is_sma(after, "20")):
                            candidates = ([("SMA20 respecto a SMA50", facts["sma_gap_pct"], False)]
                                          if facts.get("sma_gap_pct") is not None else [])
                        else:
                            candidates += [c for slot in _slots(after, facts, clause_text) for c in slot]
            elif after:
                enum_slots = None
                candidates = [c for slot in _slots(after, facts, clause_text) for c in slot]
            elif enum_slots is not None:
                candidates = enum_slots[enum_index] if enum_index < len(enum_slots) else None
                enum_index += 1
            date_m = _DATE_RE.search(line, c_start, num["start"])
            if date_m and date_m.group(0) in date_changes and not own and not after:
                candidates = [(f"variación del {date_m.group(0)}", date_changes[date_m.group(0)], False)]
            if candidates is None:
                continue                     # sin métrica identificable: no se asocia
            evaluate(num, unit, candidates, c_start, c_end)
    return issues


# --- escenarios de la sección 7
_SCENARIO_LABEL_RE = re.compile(r"\bescenario\s+(alcista|lateral|bajista)\b", re.IGNORECASE)
_SCENARIO_WORD_RE = re.compile(r"\b(alcista|lateral|bajista)\b", re.IGNORECASE)
_SCENARIO_START_RE = re.compile(r"^\s*(?:[-*•]\s*)?\[[^\]]+\]\s*escenario\b", re.IGNORECASE)
_COND_UP_RE = re.compile(
    r"\bsobre\b|por\s+encima|\bsuper\w*|\bsub(?:e|a|iera|iese|iendo)\b|recuper\w*|rebas\w*|al\s+alza|aument\w*"
    r"|mayor\s+que", re.IGNORECASE)
_COND_DOWN_RE = re.compile(
    r"\bbajo\b|por\s+debajo|\bca(?:e|en|iga|igan|yera|yese|er)\b|pierd\w*|perd\w*|perfor\w*|desc(?:iend|end)\w*"
    r"|a\s+la\s+baja|disminu\w*|menor\s+que|retroced\w*", re.IGNORECASE)
_CONSEQ_SPLIT_RE = re.compile(r",|\bentonces\b|;", re.IGNORECASE)
_COND_RANGE_RE = re.compile(         # rango explícito
    r"\bentre\b|oscil\w*|\brango\b|lateral|sin\s+(?:superar|perder|romper|rebasar|perforar)|\bestable\b|alrededor"
    r"|cerca\s+de", re.IGNORECASE)
_COND_STAY_RE = re.compile(r"se\s+mant\w+|permanec\w*|persist\w*|contin[uú]\w*", re.IGNORECASE)   # permanencia
# Palabras que, antes de «bajista»/«alcista», indican que esa situación TERMINA (no que se concluya en ella)
_WEAKENING_RE = re.compile(
    r"(?:debilit\w*|fin|final\w*|revers\w*|reviert\w*|revirti\w*|ruptura|agotamient\w*|salida|abandon\w*|cambio\s+de"
    r"|dej\w*\s+(?:de|atr[aá]s)|termin\w*|p[eé]rdida\s+de\s+fuerza|fin\s+de)\W+(?:\w+\W+){0,3}$", re.IGNORECASE)


def _split_condition(line):
    """(condición, consecuencia): desde el marcador condicional hasta la primera coma, «entonces» o «;»."""
    marker = _SCENARIO_CONDITIONAL_RE.search(line)
    rest = line[marker.start():] if marker else line
    cut = _CONSEQ_SPLIT_RE.search(rest)
    return (rest[:cut.start()], rest[cut.end():]) if cut else (rest, "")


def _kind_without_label(line):
    """Tipo de un escenario sin etiqueta: palabra de tipo en la CONDICIÓN, o dirección de la condición."""
    condition, _ = _split_condition(line)
    word = _SCENARIO_WORD_RE.search(condition)
    if word:
        return word.group(1).lower()
    up, down, rng, stay = (bool(r.search(condition)) for r in (_COND_UP_RE, _COND_DOWN_RE, _COND_RANGE_RE, _COND_STAY_RE))
    if rng or (up and down):
        return "lateral"
    if up:
        return "alcista"
    if down:
        return "bajista"          # «si persisten los cierres por debajo…»: permanencia bajista
    if stay:
        return "lateral"
    word = _SCENARIO_WORD_RE.search(line)
    return word.group(1).lower() if word else None


def check_scenarios(lines):
    """
    Sección 7. Devuelve [(severidad, código, mensaje, extracto)].
    Si algún escenario usa la etiqueta «Escenario alcista/lateral/bajista», solo esas líneas son escenarios;
    si ninguna la usa, el tipo se toma de la primera palabra alcista/lateral/bajista de cada [HIPÓTESIS].
    Otras hipótesis (p. ej. causas externas) pueden aparecer en la sección sin ser escenarios.
    Sin etiquetas, el tipo se deduce de la CONDICIÓN (palabra de tipo o dirección), no de la consecuencia.
    Coherencia: alcista/bajista no pueden tener la condición en la dirección contraria; lateral debe describir un
    rango o una permanencia.
    """
    out = []
    hyp = [ln for ln in lines if (t := _TAG_RE.match(ln)) and _norm(t.group(1)) == "HIPOTESIS"]
    labelled = any(_SCENARIO_LABEL_RE.search(ln) for ln in hyp)
    found = {}
    for ln in hyp:
        labels = [x.lower() for x in _SCENARIO_LABEL_RE.findall(ln)]
        if len(set(labels)) > 1 or re.search(r"\bescenario\s+(?:alcista|lateral|bajista)\s+(?:o|y|/)\s+(?:alcista|lateral|bajista)",
                                              ln, re.IGNORECASE):
            out.append(("MEDIA", "ESCENARIO_MEZCLADO", "La línea mezcla más de un tipo de escenario.", ln))
            continue
        if labelled:
            kind = labels[0] if labels else None
            if kind is None and _SCENARIO_START_RE.match(ln):
                out.append(("MEDIA", "ESCENARIO_SIN_TIPO",
                             "Escenario sin tipo identificado (debe ser alcista, lateral o bajista).", ln))
        else:
            kind = _kind_without_label(ln)
        if kind is None:
            continue                                   # otra hipótesis de la sección, no un escenario
        found.setdefault(kind, []).append(ln)

        if not _SCENARIO_CONDITIONAL_RE.search(ln):
            out.append(("MEDIA", "ESCENARIO_NO_CONDICIONAL",
                        "El escenario no está planteado como condición («si ocurre X, se observaría Y»).", ln))
            continue
        if not (_extract_numbers(ln) or _SCENARIO_REFERENCE_RE.search(ln)):
            out.append(("BAJA", "ESCENARIO_SIN_VALOR", "El escenario no cita ningún valor ni indicador del contexto.", ln))
        condition, consequence = _split_condition(ln)
        up, down = bool(_COND_UP_RE.search(condition)), bool(_COND_DOWN_RE.search(condition))
        if (kind == "alcista" and down and not up) or (kind == "bajista" and up and not down):
            out.append(("MEDIA", "ESCENARIO_INCOHERENTE",
                        f"La condición del escenario {kind} describe un movimiento en la dirección contraria.", ln))
        elif kind == "lateral" and not (_COND_RANGE_RE.search(condition) or _COND_STAY_RE.search(condition) or (up and down)):
            out.append(("MEDIA", "ESCENARIO_INCOHERENTE",
                        "La condición del escenario lateral no describe un rango ni una permanencia "
                        "(p. ej. «si el cierre oscilara entre la SMA20 y la SMA50»).", ln))
        opposite = {"alcista": "bajista", "bajista": "alcista"}.get(kind)
        if opposite:
            m = re.search(r"\b" + opposite + r"\b", consequence, re.IGNORECASE)
            if m and not _negated(consequence, m.start()) and not _WEAKENING_RE.search(consequence[:m.start()]):
                out.append(("MEDIA", "ESCENARIO_INCOHERENTE",
                            f"El escenario {kind} concluye en una situación {opposite}.", ln))
    if found and not labelled:
        out.append(("BAJA", "ESCENARIO_SIN_ETIQUETA",
                    "Los escenarios no usan la forma «Escenario alcista/lateral/bajista:»; el tipo se dedujo de la condición.", ""))
    for kind in ("alcista", "lateral", "bajista"):
        if kind not in found:
            out.append(("MEDIA", "ESCENARIO_AUSENTE", f"Falta el escenario {kind}.", ""))
        elif len(found[kind]) > 1:
            out.append(("MEDIA", "ESCENARIO_DUPLICADO", f"El escenario {kind} aparece {len(found[kind])} veces.",
                        found[kind][1]))
    return out


# --- partes categóricas de una línea
_HYPOTHETICAL_RE = re.compile(
    r"\b\w+(?:ar|er|ir)[ií]an?\b|\bpudier\w*|\bpodr[ií]\w*|\bquiz[aá]s?\b|\btal vez\b|\bentonces\b",
    re.IGNORECASE,
)
_PART_SEP_RE = re.compile(r",|\s(?:y|e|pero|aunque|mientras que|sin embargo|no obstante)\s")
_QUOTED_RE = re.compile(r"«[^»]*»|“[^”]*”|\"[^\"]*\"")
# «cuando» + pretérito/imperfecto de indicativo = referencia temporal (no condición)
_PAST_INDICATIVE_RE = re.compile(
    r"\b\w+(?:ó|aron|ieron|aba|aban)\b|\b\w+[^r]ían?\b|\b(?:fue|fueron|estuvo|estuvieron|estaba|estaban|era|eran"
    r"|hubo|tuvo)\b", re.IGNORECASE)
# Estado pasado: describe otro momento, no los valores actuales; no se compara con los hechos de hoy
_PAST_STATE_RE = re.compile(
    r"\b(?:estaba|estaban|estuvo|estuvieron|era|eran|se\s+ubicaba|se\s+encontraba|se\s+manten[ií]a|permanec[ií]a"
    r"|hab[ií]a\s+estado)\b", re.IGNORECASE)


def _categorical_segments(line):
    """
    Devuelve, por cada oración de la línea (separada por «;» o punto), el texto con las partes
    HIPOTÉTICAS reemplazadas por espacios, para validar solo lo que se afirma de forma categórica:
      - desde la cláusula con «si», «cuando», «en caso de», «de mantenerse»… hasta el final de la oración;
      - las cláusulas con verbo en condicional («estaría», «sería», «podría»).
    Una condicional en otra parte de la línea ya no exime a las afirmaciones categóricas.
    También se ocultan: el texto citado entre comillas, la cláusula «cuando» + pasado (referencia temporal; lo
    que sigue SÍ se valida) y las cláusulas en pasado de estado («estaba», «era»), que no describen el presente.
    """
    out = []
    for s_start, s_end in _clauses(line):
        # Lo citado entre comillas no es una afirmación del texto (p. ej. «X» es incorrecto)
        sentence = _QUOTED_RE.sub(lambda m: " " * len(m.group(0)), line[s_start:s_end])
        bounds, pos = [], 0
        for m in _PART_SEP_RE.finditer(sentence):
            bounds.append((pos, m.start()))
            pos = m.end()
        bounds.append((pos, len(sentence)))
        chars = list(sentence)
        for i, (a, b) in enumerate(bounds):
            part = sentence[a:b]
            conditional = _SCENARIO_CONDITIONAL_RE.search(part) or _CONDITIONAL_RE.search(part)
            only_cuando = conditional and not re.search(
                r"\b(?:si|en caso de|siempre que|de (?:producirse|mantenerse|ocurrir|darse|continuar|romperse|superarse))\b",
                part, re.IGNORECASE)
            if only_cuando and _PAST_INDICATIVE_RE.search(part):
                chars[a:b] = " " * (b - a)                 # «cuando el RSI cayó…»: referencia temporal, no condición
                continue
            if conditional:
                chars[a:] = " " * (len(sentence) - a)      # resto de la oración: hipotético
                break
            if _HYPOTHETICAL_RE.search(part) or _PAST_STATE_RE.search(part):
                chars[a:b] = " " * (b - a)
        masked = "".join(chars)
        if masked.strip():
            out.append(masked)
    return out


# Señales escritas sin cifra: «la variación de 5 sesiones es positiva», «la última sesión fue al alza»
_SIGNAL_SESSIONS_RE = re.compile(
    r"\b(?:variaci[oó]n|retorno|rentabilidad)\s+de\s+(?:las?\s+[úu]ltimas?\s+)?(5|21|cinco|veinti[uú]n[oa]?)\s+sesiones\b"
    r"[^.;\n]{0,25}?\b(positiv[oa]|negativ[oa])\b", re.IGNORECASE)
_SIGNAL_LAST_RE = re.compile(
    r"\b[úu]ltima\s+sesi[oó]n\b[^.;\n]{0,25}?\b(al\s+alza|a\s+la\s+baja|en\s+alza|en\s+baja|positiva|negativa)\b",
    re.IGNORECASE)
_SIGNAL_MONTH_RE = re.compile(
    r"\b(?:variaci[oó]n|retorno|rentabilidad)\s+(mensual|del\s+mes\s+en\s+curso|del\s+mes\s+del\s+[úu]ltimo\s+dato"
    r"|del\s+[úu]ltimo\s+mes(?:\s+completo)?)\b"
    r"[^.;\n]{0,25}?\b(positiv[oa]|negativ[oa])\b", re.IGNORECASE)


def _signal_issues(segment, facts, conditions):
    """Compara señales escritas sin cifra con las condiciones y retornos calculados."""
    issues = []
    for match in _SIGNAL_SESSIONS_RE.finditer(segment):
        if _NEG_RE.search(segment[match.start(): match.start(2)]):
            continue
        period = "5" if match.group(1).lower() in ("5", "cinco") else "21"
        actual = conditions.get(f"ret{period}_pos")
        says_pos = match.group(2).lower().startswith("positiv")
        if actual is None:
            issues.append(("MEDIA", "DATO_NO_VERIFICABLE",
                           f"Califica la variación de {period} sesiones, pero el programa no puede verificarla "
                           "(historial insuficiente o ventana no continua)."))
        elif says_pos != actual:
            issues.append(("ALTA", "CONTRADICE_DATOS",
                           f"Afirma que la variación de {period} sesiones es {'positiva' if says_pos else 'negativa'}, "
                           "pero el programa calcula lo contrario."))
    for match in _SIGNAL_LAST_RE.finditer(segment):
        if _NEG_RE.search(segment[match.start(): match.start(1)]):
            continue
        actual = conditions.get("last_up")
        says_up = bool(re.search(r"alza|positiva", match.group(1), re.IGNORECASE))
        if actual is None:
            issues.append(("MEDIA", "DATO_NO_VERIFICABLE",
                           "Califica la última sesión, pero el programa no puede verificarla (cambio no continuo)."))
        elif says_up != actual:
            issues.append(("ALTA", "CONTRADICE_DATOS",
                           f"Afirma que la última sesión fue {'al alza' if says_up else 'a la baja'}, "
                           "pero el programa calcula lo contrario."))
    months = facts.get("month_returns") or {}
    for match in _SIGNAL_MONTH_RE.finditer(segment):
        if _NEG_RE.search(segment[match.start(): match.start(2)]):
            continue
        which = match.group(1).lower()
        keys = ["mtd"] if ("curso" in which or "dato" in which) else (["last_month"] if "mes" in which and "ltimo" in which else ["mtd", "last_month"])
        values = [months[k]["value"] for k in keys if months.get(k, {}).get("verifiable")]
        says_pos = match.group(2).lower().startswith("positiv")
        if not values:
            issues.append(("MEDIA", "DATO_NO_VERIFICABLE",
                           "Califica un retorno mensual, pero no hay un retorno de mes calendario verificable."))
        elif all((v > 0) != says_pos for v in values if v != 0):
            issues.append(("ALTA", "CONTRADICE_DATOS",
                           f"Afirma un retorno mensual {'positivo' if says_pos else 'negativo'}, pero el retorno de mes "
                           "calendario verificado tiene el signo contrario."))
    return issues


_TREND_CLAIM_RE = re.compile(r"\btendencia\b([^.;\n]{0,40}?)\b(alcista|bajista|lateral)\b(?!-)", re.IGNORECASE)
_TREND_PAST_RE = re.compile(r"previ[ao]|anterior|pasad[ao]|revirti|revierte|dej[óo] de|hasta (?:el|la)", re.IGNORECASE)
_RSI_50_RE = re.compile(          # RSI frente a un umbral: «RSI14 sobre 50», «por debajo de 30», «supera el nivel de 70»
    r"\bRSI\s?(?:14)?\b([^.;\n]{0,30}?)\b(por encima de|sobre|supera\w*|por debajo de|bajo|inferior a)\s+"
    r"(?:el\s+|la\s+)?(?:nivel\s+(?:de\s+)?|umbral\s+(?:de\s+)?|l[ií]nea\s+(?:de\s+)?)?(\d{1,3}(?:[.,]\d+)?)\b(?!\s*%)",
    re.IGNORECASE,
)
_VOLUME_RE = re.compile(r"\bvol[uú]men(?:es)?\b", re.IGNORECASE)
_VOLUME_MISSING_RE = re.compile(
    r"\bsin\b|\bno\s+(?:hay|se\s+dispone|dispon\w*|incluye|se\s+incluye|se\s+analiz\w*|analiz\w*|cuenta|contiene|permite)"
    r"|\bfalta\w*|\bausencia\b|\bcarece\w*|\bdato faltante\b|\bno disponible",
    re.IGNORECASE,
)


def check_categorical_claims(segment, facts, conditions):
    """Contradicciones entre una afirmación categórica y los hechos calculados. Devuelve [(severidad, código, mensaje)]."""
    issues = []
    for pattern in (_MA_WORDS, _MA_SYMBOL):
        for match in pattern.finditer(segment):
            direction, period = match.group(1).lower(), match.group(2)
            says_above = direction == ">" or direction.startswith(_ABOVE)
            actual = conditions.get(f"close_gt_sma{period}")
            if actual is not None and says_above != actual and not _NEG_RE.search(segment[match.start(): match.start(1)]):
                issues.append(("ALTA", "CONTRADICE_DATOS",
                               f"Afirma que el cierre está {'sobre' if says_above else 'bajo'} la SMA{period}, "
                               "pero el programa indica lo contrario."))
    for pattern in (_MA_CROSS_WORDS, _MA_CROSS_SYMBOL):
        for match in pattern.finditer(segment):
            direction = match.group(1).lower()
            says_above = direction == ">" or direction.startswith(_ABOVE)
            actual = conditions.get("sma20_gt_sma50")
            if actual is not None and says_above != actual and not _NEG_RE.search(segment[match.start(): match.start(1)]):
                issues.append(("ALTA", "CONTRADICE_DATOS",
                               f"Afirma que la SMA20 está {'sobre' if says_above else 'bajo'} la SMA50, "
                               "pero el programa indica lo contrario."))
    for issue in check_recent_claims(segment, facts):
        issues.append(("ALTA", "CONTRADICE_DATOS", issue))
    issues.extend(_signal_issues(segment, facts, conditions))

    # Tendencia del sistema
    stored = (facts.get("trend") or "").strip().capitalize()
    valid = {t for t in (stored if stored in ("Alcista", "Bajista", "Lateral") else None, facts.get("trend_rule")) if t}
    if not _TREND_PAST_RE.search(segment):
        for match in _TREND_CLAIM_RE.finditer(segment):
            said = match.group(2).capitalize()
            if _NEG_RE.search(match.group(1)):
                continue
            if not valid:
                issues.append(("MEDIA", "TENDENCIA_NO_DISPONIBLE",
                               f"Afirma una tendencia {said.lower()}, pero el contexto no tiene tendencia disponible."))
            elif said not in valid:
                issues.append(("ALTA", "CONTRADICE_DATOS",
                               f"Afirma una tendencia {said.lower()}, pero el programa la clasifica como "
                               f"{' / '.join(sorted(valid))}."))
            elif facts.get("trend_status") == "SOLO_ALMACENADA" and not re.search(
                    r"almacenad|no verificad|sin verificar", segment, re.IGNORECASE):
                issues.append(("MEDIA", "TENDENCIA_NO_VERIFICADA",
                               f"Presenta la tendencia {said.lower()} como hecho, pero solo existe la almacenada: no hay "
                               "SMA para comprobarla con la regla."))
            elif facts.get("trend_conflict") and not re.search(r"conflict|no coincid|discrep|difier|contradic",
                                                               segment, re.IGNORECASE):
                issues.append(("MEDIA", "TENDENCIA_EN_CONFLICTO",
                               f"Presenta la tendencia {said.lower()} como hecho, pero la almacenada "
                               f"({facts.get('trend')}) y la de la regla ({facts.get('trend_rule')}) se contradicen."))

    # RSI frente a un umbral (30, 50, 70 u otro)
    rsi = facts.get("rsi14")
    for match in _RSI_50_RE.finditer(segment):
        if _NEG_RE.search(match.group(1)) or re.match(r"\s*:\s*no\b", segment[match.end():], re.IGNORECASE):
            continue                       # negación o cita de la condición «RSI14 sobre 50: No»
        level = float(match.group(3).replace(",", "."))
        says_above = not match.group(2).lower().startswith(("por debajo", "bajo", "inferior"))
        if rsi is None:
            issues.append(("MEDIA", "RSI_ZONA", "Compara el RSI14 con un umbral, pero el RSI14 no está disponible."))
        elif rsi != level and says_above != (rsi > level):
            issues.append(("ALTA", "CONTRADICE_DATOS",
                           f"Afirma que el RSI14 está {'sobre' if says_above else 'bajo'} {match.group(3)}, "
                           f"pero vale {rsi:.1f}."))

    # Zona del RSI (sobrecompra / sobreventa / neutra)
    zone = facts.get("rsi_zone")
    for term, term_zone, needs_rsi in (("sobrecompra", "Sobrecompra", False), ("sobreventa", "Sobreventa", False),
                                       (r"neutral?", "Neutra", True)):
        if needs_rsi and not re.search(r"\bRSI", segment, re.IGNORECASE):
            continue
        for match in re.finditer(r"\b" + term + r"\b", segment, re.IGNORECASE):
            after = segment[match.end():]
            quoted = re.match(r"[^:]{0,15}:\s*no\b", after, re.IGNORECASE) or re.search(
                r"umbral", segment[max(0, match.start() - 25): match.end() + 25], re.IGNORECASE)
            if quoted or _negated(segment, match.start()):
                continue
            if zone is None and re.search(r"\bRSI", segment, re.IGNORECASE):
                issues.append(("MEDIA", "RSI_ZONA", f"Ubica el RSI14 en zona {term_zone.lower()}, pero el RSI14 no está disponible."))
                break
            if zone is not None and zone != term_zone:
                issues.append(("MEDIA", "RSI_ZONA",
                               f"Menciona zona {term_zone.lower()}, pero el programa clasifica el RSI14 como zona {zone}."))
                break
    return issues


# Citas y descargos: «no constituye una recomendación», «la frase "subirá" no está respaldada»
_QUOTABLE_CODES = {"RECOMENDACION", "PREDICCION", "PROBABILIDAD"}


def _inside_quotes(line, pos):
    before = line[:pos]
    open_angle = before.count("«") - before.count("»")
    open_curly = before.count("“") - before.count("”")
    return open_angle > 0 or open_curly > 0 or before.count('"') % 2 == 1


def _is_quoted_or_disclaimer(code, match, line):
    if code not in _QUOTABLE_CODES:
        return False
    if _inside_quotes(line, match.start()):
        return True
    if not _negated(line, match.start(), span=30):
        return False
    token = match.group(0).lower()
    if code == "RECOMENDACION":       # negar un sustantivo («no es una recomendación») es un descargo
        return bool(re.match(r"recomendaci|se[ñn]al|oportunidad", token))
    if code == "PREDICCION":          # «no garantiza», «no se puede afirmar con certeza»
        return bool(re.match(r"garantiz|con certeza|seguramente|inevitablemente", token))
    return token.startswith("probabilidad")   # «no se asignan probabilidades»


_LINT_COMPILED = [(c, s, re.compile(p, re.IGNORECASE), m) for c, s, p, m in _LINT_RULES]
_LEVEL_RE = re.compile(r"\b(soportes?|resistencias?)\b", re.IGNORECASE)


def _norm(text):
    stripped = unicodedata.normalize("NFD", text)
    return "".join(c for c in stripped if unicodedata.category(c) != "Mn").upper().strip()


def _excerpt(line, limit=150):
    line = " ".join(line.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _negated(line, start, span=40):
    return bool(_NEG_RE.search(line[max(0, start - span): start]))


def _mask_dates(line):
    """Reemplaza las fechas ISO por espacios (mismas posiciones) para no leerlas como cifras."""
    line = _DATE_RE.sub(lambda m: " " * len(m.group(0)), line)
    return _LIST_MARK_RE.sub(lambda m: " " * len(m.group(0)), line)


def _parse_number(body):
    if re.fullmatch(r"\d+,\d{1,2}", body):            # coma decimal
        whole, frac = body.split(",")
        return float(f"{whole}.{frac}"), len(frac)
    body = body.replace(",", "")
    return float(body), (len(body.split(".")[1]) if "." in body else 0)


def _extract_numbers(line):
    """
    Cifras de una línea (sin fechas ni marcadores de lista).
    Devuelve dicts: token, value (con signo), decimals, signed (si el texto trae signo), start, end.
    """
    out = []
    for match in _NUM_RE.finditer(_mask_dates(line)):
        sign, body = match.group(1), match.group(2)
        value, decimals = _parse_number(body)
        if sign in ("-", "−"):
            value = -value
        out.append({"token": match.group(0), "value": value, "decimals": decimals,
                    "signed": bool(sign), "start": match.start(), "end": match.end()})
    return out


def _context_values(context_text):
    """Cifras disponibles en el contexto (con signo), más los periodos de SMA/RSI y los años de las fechas."""
    values = []
    for line in context_text.splitlines():
        values.extend(n["value"] for n in _extract_numbers(line))
    values.extend(float(p) for p in re.findall(r"\b(?:SMA|RSI)\s?(\d+)\b", context_text))
    values.extend(float(d[:4]) for d in _DATE_RE.findall(context_text))
    return values


def _same(expected, value, decimals, signed):
    rounded = round(expected, decimals)
    return abs(rounded - value) < 1e-9 if signed else abs(abs(rounded) - abs(value)) < 1e-9


def split_sections(text):
    """Separa el texto en (líneas_previas, [secciones])."""
    pre, sections, current = [], [], None
    for line in text.splitlines():
        match = _HEADING_RE.match(line)
        if match:
            current = {"num": int(match.group(1)), "title": match.group(2), "lines": []}
            sections.append(current)
        elif current is None:
            if line.strip():
                pre.append(line)
        else:
            current["lines"].append(line)
    return pre, sections


def validate_analysis(text, facts, context_text):
    """
    Revisa la respuesta del modelo contra el contexto y los hechos.
    Devuelve una lista de advertencias; NO modifica `text`.
    Cada advertencia: {"severity", "code", "message", "excerpt", "section"}.
    """
    found = []
    if not isinstance(text, str):
        return [{"severity": "ALTA", "code": "RESPUESTA_INVALIDA",
                 "message": f"La respuesta a validar no es texto ({type(text).__name__}).", "excerpt": "", "section": None}]

    def warn(severity, code, message, excerpt="", section=None):
        found.append({
            "severity": severity, "code": code, "message": message,
            "excerpt": _excerpt(excerpt) if excerpt else "", "section": section,
        })

    pre, sections = split_sections(text)

    # --- estructura
    if pre:
        warn("BAJA", "TEXTO_PREVIO", "Hay texto antes del primer encabezado.", pre[0])
    nums = [s["num"] for s in sections]
    for n in range(1, 9):
        if n not in nums:
            warn("ALTA", "SECCION_FALTANTE", f"Falta la sección {n}. {SECTIONS[n - 1]}.", section=n)
    for n in sorted({x for x in nums if nums.count(x) > 1}):
        warn("MEDIA", "SECCION_DUPLICADA", f"La sección {n} aparece más de una vez.", section=n)
    for n in sorted({x for x in nums if not 1 <= x <= 8}):
        warn("MEDIA", "SECCION_EXTRA", f"Aparece una sección {n} que no corresponde al formato.", section=n)
    valid_nums = [x for x in nums if 1 <= x <= 8]
    if valid_nums != sorted(valid_nums):
        warn("MEDIA", "SECCIONES_DESORDENADAS", "Las secciones no están en el orden esperado.")
    for s in sections:
        if 1 <= s["num"] <= 8 and _norm(s["title"]) != _norm(SECTIONS[s["num"] - 1]):
            warn("BAJA", "TITULO_DISTINTO",
                 f"El título de la sección {s['num']} difiere del esperado ({SECTIONS[s['num'] - 1]}).",
                 s["title"], s["num"])

    first = {}
    for s in sections:
        first.setdefault(s["num"], s)

    # --- contenido por sección: vacío, etiquetas
    for n, s in first.items():
        if not 1 <= n <= 8:
            continue
        body = [ln for ln in s["lines"] if ln.strip() and not re.fullmatch(r"\s*[-*_]{3,}\s*", ln)]
        if not body:
            warn("MEDIA", "SECCION_VACIA", f"La sección {n} está vacía.", section=n)
            continue
        if n == 1:
            if any(_TAG_RE.match(ln) for ln in body):
                warn("BAJA", "ETIQUETA_EN_RESUMEN", "La sección 1 no debe llevar etiquetas.", body[0], 1)
            continue
        allowed = TAGS_BY_SECTION[n]
        for ln in body:
            match = _TAG_RE.match(ln)
            if not match:
                warn("MEDIA", "SIN_ETIQUETA", "Línea sin etiqueta.", ln, n)
                continue
            tag = _norm(match.group(1))
            if tag not in CANONICAL_TAGS:
                warn("MEDIA", "ETIQUETA_DESCONOCIDA",
                     f"Etiqueta no permitida [{match.group(1)}].", ln, n)
            elif tag not in allowed:
                expected = ", ".join(CANONICAL_TAGS[t] for t in sorted(allowed))
                warn("MEDIA", "ETIQUETA_FUERA_DE_SECCION",
                     f"La etiqueta [{match.group(1)}] no corresponde a la sección {n} (se esperaba {expected}).",
                     ln, n)

    # --- cifras (enteras y decimales) y fechas respaldadas por el contexto
    # Una cifra con signo explícito debe coincidir también en el signo (+3.71% ≠ -3.71%).
    ctx_numbers = _context_values(context_text)
    numbered_lines = [(None, ln) for ln in pre] + [(s["num"], ln) for s in sections for ln in s["lines"]]
    for n, line in numbered_lines:
        for num in _extract_numbers(line):
            if not any(_same(c, num["value"], num["decimals"], num["signed"]) for c in ctx_numbers):
                warn("ALTA", "NUMERO_NO_RESPALDADO",
                     f"La cifra {num['token']} no aparece en el contexto entregado "
                     "(puede ser un cálculo propio, un signo cambiado o un dato inventado).",
                     line, n)
    ctx_dates = set(_DATE_RE.findall(context_text))
    for d in sorted(set(_DATE_RE.findall(text)) - ctx_dates):
        warn("ALTA", "FECHA_NO_RESPALDADA", f"La fecha {d} no aparece en el contexto entregado.", d)

    # --- revisión línea a línea
    conditions = {c["key"]: c["value"] for c in facts.get("conditions", [])}
    levels_available = bool(facts.get("levels"))
    stale = facts.get("freshness") == "Desactualizado"

    for s in sections:
        n = s["num"]
        for line in s["lines"]:
            if not line.strip():
                continue

            for code, severity, pattern, message in _LINT_COMPILED:
                for match in pattern.finditer(line):
                    if _is_quoted_or_disclaimer(code, match, line):
                        continue
                    warn(severity, code, message, line, n)
                    break

            # Volumen: el programa no analiza volumen; solo puede mencionarse como dato faltante
            if n != 8 and _VOLUME_RE.search(line) and not _VOLUME_MISSING_RE.search(line):
                warn("MEDIA", "VOLUMEN_SIN_DATOS",
                     "Hace una afirmación sobre el volumen, pero el contexto no incluye volumen analizado.", line, n)

            if not levels_available and _LEVEL_RE.search(line):
                warn("MEDIA", "SOPORTE_RESISTENCIA",
                     "Menciona soporte/resistencia, pero el contexto no incluye niveles calculados "
                     "(si es una negación, revísalo).", line, n)

            # Frescura
            for match in re.finditer(r"desactualiz\w*", line, re.IGNORECASE):
                if facts.get("freshness") == "Al día" and not _negated(line, match.start()):
                    warn("MEDIA", "FRESCURA_CONTRADICE",
                         "Dice que los datos están desactualizados, pero el programa los marca AL DÍA.", line, n)
                    break

            # Cifra asociada a una métrica distinta o con signo contrario (también en escenarios)
            for issue in check_metric_values(line, facts):
                warn("ALTA", "CIFRA_METRICA_DISTINTA", issue, line, n)
            for severity, code, issue in check_percent_values(line, facts):
                warn(severity, code, issue, line, n)

            # Contradicciones: se evalúan las partes CATEGÓRICAS de la línea. Una condicional en otra
            # cláusula no exime a las demás (también en escenarios).
            for segment in _categorical_segments(line):
                for severity, code, issue in check_categorical_claims(segment, facts, conditions):
                    warn(severity, code, issue, line, n)

    # --- frescura omitida
    if stale and not re.search(r"desactualiz|antig[uü]edad|d[ií]as de (?:atraso|rezago)", text, re.IGNORECASE):
        warn("MEDIA", "FRESCURA_OMITIDA",
             "El programa marca los datos como DESACTUALIZADOS y el análisis no lo menciona.")
    if facts.get("freshness") == "Fecha futura" and not re.search(r"futur|posterior", text, re.IGNORECASE):
        warn("MEDIA", "FRESCURA_OMITIDA",
             "El último dato tiene fecha posterior a la consulta y el análisis no lo menciona.")

    # --- escenarios: exactamente uno alcista, uno lateral y uno bajista; condicionales, con valores del
    #     contexto, coherentes con su tipo y sin mezclar tipos
    if 7 in first:
        for severity, code, message, excerpt in check_scenarios(first[7]["lines"]):
            warn(severity, code, message, excerpt, 7)

    found.sort(key=lambda w: (SEVERITY_ORDER[w["severity"]], w["section"] or 0))
    return found


# ------------------------------------------------------------------ API pública
def analyze_instrument(symbol, base_url=OLLAMA_URL, model=MODEL, timeout=DEFAULT_TIMEOUT):
    """Analiza un instrumento por su símbolo. Devuelve un diccionario."""
    started = time.perf_counter()                 # tiempo total: datos + hechos + modelo + validación
    facts, context_text = build_context(symbol)
    model_started = time.perf_counter()
    text, meta = ask_model(context_text, base_url=base_url, model=model, timeout=timeout, return_meta=True)
    seconds_model = time.perf_counter() - model_started
    validation = validate_analysis(text, facts, context_text)
    if meta.get("done_reason") == "length":
        # El texto se conserva para auditoría, pero queda marcado como incompleto.
        validation.insert(0, {"severity": "ALTA", "code": "RESPUESTA_TRUNCADA",
                              "message": f"Ollama cortó la respuesta por el límite de tokens (num_predict={NUM_PREDICT}); "
                                         "el análisis está incompleto.", "excerpt": "", "section": None})
    seconds_total = time.perf_counter() - started
    return {
        "symbol": facts["symbol"],
        "name": facts["name"],
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "facts_version": FACTS_VERSION,
        "context_hash": _context_hash(context_text),
        "data_date": facts["last_date"],
        "data_warnings": facts["warnings"] + facts["limitations"],
        "validation": validation,
        "validation_status": validation_status(validation),
        "seconds": round(seconds_total, 1),          # total (lectura de datos, hechos, Ollama y validación)
        "seconds_model": round(seconds_model, 1),    # solo la llamada a Ollama
        "context": context_text,
        "analysis": text,  # texto original del modelo, sin modificar
        "disclaimer": DISCLAIMER,
    }


# ------------------------------------------------------------------------ CLI
def _print_validation(warnings):
    print("VALIDACIÓN AUTOMÁTICA (el texto del modelo no se modifica):")
    print(f"  ESTADO: {validation_status(warnings)} - {STATUS_TEXT[validation_status(warnings)]}")
    if not warnings:
        print("  Sin advertencias.")
        return
    counts = {s: sum(1 for w in warnings if w["severity"] == s) for s in SEVERITY_ORDER}
    print(f"  {len(warnings)} advertencias: {counts['ALTA']} altas, {counts['MEDIA']} medias, {counts['BAJA']} bajas")
    for w in warnings:
        where = f" (sección {w['section']})" if w["section"] else ""
        print(f"  [{w['severity']}] {w['code']}{where}: {w['message']}")
        if w["excerpt"]:
            print(f"        → {w['excerpt']}")


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    def positive_int(value):
        try:
            number = int(value)
        except ValueError:
            number = 0
        if number <= 0:
            raise argparse.ArgumentTypeError("debe ser un número entero de segundos mayor que 0")
        return number

    parser = argparse.ArgumentParser(description="Analista IA local del AI Investment Agent")
    parser.add_argument("symbol", nargs="?", help="Símbolo del instrumento, p. ej. SPY o ^GSPC")
    parser.add_argument("--check", action="store_true",
                        help="Solo comprobar que Ollama responde en localhost y que el modelo está "
                             "instalado (no genera texto ni consulta Supabase)")
    parser.add_argument("--context", action="store_true",
                        help="Mostrar el contexto sacado de Supabase sin llamar al modelo")
    parser.add_argument("--timeout", type=positive_int, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)

    try:
        if args.check:
            names = check_ollama(OLLAMA_URL)
            print(f"Ollama OK en {OLLAMA_URL}. Modelo {MODEL} instalado.")
            print("Modelos disponibles:", ", ".join(names))
            return 0

        if not args.symbol:
            parser.error("indica un símbolo, o usa --check")

        if args.context:
            _, text = build_context(args.symbol)
            print(text)
            return 0

        check_ollama(OLLAMA_URL)
        print(f"Analizando {args.symbol.upper()} con {MODEL} (puede tardar un minuto)...\n")
        result = analyze_instrument(args.symbol, base_url=OLLAMA_URL, timeout=args.timeout)
        print("=" * 70)
        print(f"ANÁLISIS IA: {result['symbol']} - {result['name']}")
        print(f"Datos al: {result['data_date'].strftime('%Y-%m-%d')} | Modelo: {result['model']} | "
              f"Tiempo total: {result['seconds']} s (modelo: {result['seconds_model']} s)")
        print(f"Prompt v{result['prompt_version']} | Hechos v{result['facts_version']} | "
              f"Contexto #{result['context_hash']}")
        print("=" * 70)
        print(result["analysis"])
        print("\n" + "-" * 70)
        _print_validation(result["validation"])
        print("\nLimitaciones de los datos:")
        for warning in result["data_warnings"]:
            print(f"  - {warning}")
        print(result["disclaimer"])
        return 0

    except AnalystError as error:
        print(f"ERROR: {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
