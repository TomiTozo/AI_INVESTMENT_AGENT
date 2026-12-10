# Informe final — Analista IA v3.0 (AI Investment Agent)

**Versiones:** hechos 2.0 (`analyst_facts.py`) · prompt 2.3 (`ai_analyst.py`) · módulos nuevos `market_calendar.py` e `indicators.py`.
**Base:** v2.5.1 (última entrega de Claude). **Entorno de prueba:** nube de Claude (Linux); Supabase y Ollama **simulados**.

## A. Dictamen

### APTO CON LIMITACIONES DOCUMENTADAS

Es apto para pruebas locales esta noche. No está certificado para producción. Las limitaciones (sección D) requieren tu PC: integración con `dashboard_data.py` real, Supabase real, Qwen real, y la confirmación de la fórmula de indicadores en `supabase_sync.py`, que no tengo.

## B. Correcciones realizadas

### Estructurales
| # | Problema | Solución |
|---|---|---|
| 1 | La continuidad se medía en días corridos: un festivo podía parecer un dato faltante y una sesión faltante dentro de 4 días no se detectaba | Nuevo `market_calendar.py` con calendarios de bolsa (exchange_calendars 4.13.4, sin red) para los 49 instrumentos del universo: EE. UU. XNYS; Europa XETR/XPAR/XLON/XAMS/XCSE/XMAD; Asia XTKS/XHKG/XSHG/XKRX/XTAI; cripto 24/7. Sin calendario confirmado: CLP=X, ^STOXX50E y ^NSEI se declaran **NO verificados** (no se inventa calendario). La continuidad y la frescura se miden en **sesiones**: Semana Santa en XETR no es un hueco; el lunes de Pascua en XNYS sí lo es |
| 2 | Frescura en días corridos | Desactualizado si faltan ≥2 sesiones de la bolsa sin dato (sin contar hoy). Sin calendario, se mantiene la regla de días. Se tolera 1 día de adelanto por zona horaria (Tokio/Hong Kong respecto de Chile) |
| 3 | No había retornos de mes calendario y `return_monthly_pct` se rotulaba «mensual, 21 sesiones» sin comprobar su definición | Se calculan desde los precios el **retorno del mes en curso** y el del **último mes completo**, solo si el calendario confirma la última sesión de cada mes y el tramo es continuo (si no, «NO verificable» con el motivo). `return_monthly_pct` se **identifica** comparándolo con los retornos verificables: con el SPY de prueba coincide con «retorno de 21 sesiones»; si no coincide con ninguno, se advierte. Ningún retorno de 21 sesiones se rotula como mensual |
| 4 | Los indicadores almacenados solo se validaban por rango | Nuevo `indicators.py` con fórmulas de referencia: SMA = media simple; RSI14 = Wilder, contrastado con una implementación independiente (diferencia 1e-14) y con el ejemplo clásico (70.46). El analista **verifica** SMA20, SMA50 y RSI14 almacenados contra los cierres (VERIFICADO / DIFIERE / NO VERIFICABLE / SIN DATO) y **siempre informa el valor almacenado**, sin corregirlo. La fuente de verdad sigue siendo la ingesta; no hay un segundo sistema que reemplace valores |
| 5 | Tendencia: política incompleta | Estado determinista `trend_status`: COHERENTE / CONFLICTO / SOLO_ALMACENADA / SOLO_CALCULADA / NO_DISPONIBLE. En CONFLICTO, el contexto lo declara, el prompt prohíbe elegir una y el validador advierte cualquier tendencia presentada como hecho. Si solo existe la almacenada, no se acepta como verificada |
| 6 | Validador de períodos: «mensual» aceptaba el retorno de 21 sesiones | «mensual», «mes en curso», «último mes» y los nombres de mes se asocian solo a retornos de mes calendario verificados. Si la cifra corresponde a otro período, el aviso lo explica («corresponde a: retorno de 21 sesiones»). En el análisis real de SPY se detecta «La variación mensual es negativa (-3.71%)» |
| 7 | Señales escritas sin cifra no se validaban | «la variación de 5/21 sesiones es positiva», «la última sesión fue al alza» y «el retorno del mes en curso es positivo» se contrastan con las condiciones calculadas; si no son verificables, `DATO_NO_VERIFICABLE` |
| 8 | Prompt | Versión 2.3: etiquetas exactas de período («21 sesiones NO es mensual») y mención obligatoria de indicadores DIFIERE / NO VERIFICABLE en la sección 6 |

### Robustez
| # | Problema | Solución |
|---|---|---|
| 9 | `_field` fallaba con valores no escalares (listas, diccionarios) | Solo acepta valores simples; lo demás es «n/d». Nunca lanza excepción |
| 10 | `_ensure_local` aceptaba la barra invertida, «@» y el puerto 0 | Se rechazan |
| 11 | Concordancia gramatical («faltan 1 sesión») | Corregida |
| 12 | Etiqueta «mes en curso» con datos de un mes anterior | Se rotula «mes del último dato» |

### Pruebas
| # | Cambio |
|---|---|
| 13 | El SPY sintético era incoherente: SMA y RSI no correspondían a sus cierres y había fechas en feriados de NYSE. Se rehízo con sesiones reales de NYSE y cierres ajustados para que SMA20 = 730.70, SMA50 = 751.28 y RSI14 ≈ 44.0, conservando todos los valores que citan los textos de prueba |
| 14 | 49 pruebas nuevas: universo de 49 símbolos y su calendario; cripto 24/7; feriados; modo sin biblioteca (simulado); zona horaria; retornos de mes; identificación de `return_monthly_pct`; verificación de indicadores (verificado, difiere, redondeo, no verificable, sin dato); estados de tendencia; `_field`; períodos y señales en el validador; prompt 2.3; URLs maliciosas |
| 15 | Pruebas existentes actualizadas a la semántica de sesiones (frescura, huecos, Semana Santa, festivo de MLK) y a la de `return_monthly_pct` |
| 16 | Nuevo `tests/live_analyst_check.py`: procedimiento reproducible con Qwen y Supabase reales (5 mercados, truncamiento forzado y texto erróneo con datos reales) |
| 17 | La suite exige `exchange_calendars` y se detiene con un mensaje claro si falta (código 3) |

## C. Resultados de pruebas

| Prueba | Resultado | Entorno | Observaciones |
|---|---|---|---|
| Suite offline (grupo 1) con `-W error` | **475 aprobadas · 0 fallidas · 0 omitidas** | Python 3.14.6 · pandas 3.1.2 · numpy 2.5.5 · requests 2.34.2 · exchange_calendars 4.13.4 | — |
| Suite offline con `-W error` | 475 · 0 · 0 | Python 3.13.18 · pandas 3.0.5 · numpy 2.5.3 | — |
| Suite offline, modo normal | 475 · 0 · 0 | Python 3.13.18 · pandas 2.3.3 · numpy 2.5.5 | Con `-W error`, pandas 2.3.3 emite un aviso propio al importar exchange_calendars (no es del analista) |
| `py_compile` + `pyflakes` (6 archivos) | OK | 3.14.6 | — |
| Importación aislada | OK | 3.14.6 | No carga `dashboard_data` ni el cliente de Supabase |
| Indicadores: RSI de Wilder vs. implementación independiente y ejemplo clásico | Coinciden | 3.14.6 | Diferencia 1e-14; 70.46 |
| Robustez: 4000 textos aleatorios × 11 variantes de hechos | Sin excepciones | 3.14.6 | Incluye CLP=X, BTC-USD, 7203.T e instrumento None |
| Rendimiento: 5000 registros con calendario | 0.20 s | 3.14.6 | — |
| `live_analyst_check.py` (con `build_context` y Ollama sustituidos en memoria) | Funciona | 3.14.6 | Detecta el truncamiento y el texto erróneo |
| Contraprueba: validador v2.5.1 con las pruebas nuevas | Fallan 17 | 3.14.6 | Las pruebas nuevas detectan los defectos |
| **Integración simulada** (`dashboard_data.py` real + Supabase simulado) | **NO ejecutada** | — | Falta `src/dashboard_data.py`; `--integracion` termina con código 2 |
| **Integración real** (Supabase y Ollama/Qwen) | **NO ejecutada** | — | Requiere tu PC |

## D. Limitaciones pendientes (solo las que no pude resolver)

| Qué falta | Por qué | Prueba concreta en casa |
|---|---|---|
| Revisar `supabase_sync.py`: fórmula real de RSI14/SMA, precios ajustados y definición de `return_monthly_pct` | El archivo no está disponible aquí; no se supone su contenido | Paso 8 del README: si la verificación dice DIFIERE con tus datos reales, envía `supabase_sync.py` (sin claves). Si dice VERIFICADO, la ingesta usa las mismas fórmulas |
| Integración con `dashboard_data.py` real | El archivo no está disponible aquí | Paso 6 del README (`--integracion`) |
| Lectura real de Supabase | Requiere tus credenciales y tu red | Paso 8 (`SPY --context`) |
| Comportamiento real de Qwen3.5:9b (y si acepta `think: false`) | No hay Ollama en este entorno | Pasos 7, 9 y 10 (`live_analyst_check.py`) |
| Python 3.14.10 exacto | No disponible aquí (se usó 3.14.6) | Paso 4 |
| Calendarios de CLP=X, ^STOXX50E y ^NSEI | La biblioteca no los incluye con certeza; quedan NO verificados (días corridos) | En el paso 10, CLP=X debe mostrar «Calendario de sesiones: NO VERIFICADO» |

**Evaluación de la salida estructurada JSON:** no se adoptó. Ollama admite un esquema JSON (`format`), pero cambiaría el contrato del informe y del validador; en esta etapa se reforzó el validador de Python, que no delega la decisión en Qwen. Se reevaluará con resultados reales de Qwen.

## E. Instrucciones para esta noche

Las encontrarás en `README_ANALYST_TESTS.md` (10 pasos):

1. Respaldar.
2. Descomprimir y verificar qué archivos ya existen.
3. Instalar `exchange_calendars`.
4. Ejecutar las pruebas offline en la carpeta de revisión (491/491 desde v3.0.1; ver el anexo).
5. Copiar los archivos.
6. Ejecutar la integración con `dashboard_data.py`.
7. Comprobar Ollama (`--check`).
8. Leer Supabase (`SPY --context`).
9. Hacer el primer análisis (`SPY`).
10. Ejecutar la batería real (`live_analyst_check.py`).

Al final del README se indica qué enviar si algo falla.

---

## Anexo v3.0.1 — revisión acotada (entrega de cierre)

Sin cambios en `src/` (las huellas SHA-256 de los cuatro módulos son las de v3.0). Cambios:

1. **Dependencia, un solo procedimiento.** `MANIFEST.txt` decía que `requirements_analyst.txt` no se copiaba y el README (paso 5) lo copiaba a la raíz. Ahora no se copia: se instala desde la carpeta de revisión y se registra una sola vez en `requirements.txt`, editándolo con el Bloc de notas y comprobándolo con `Select-String`. Se descartó `Add-Content`, que en PowerShell 5.1 puede mezclar codificaciones (p. ej. con un `requirements.txt` UTF-16 generado por `pip freeze >`) o pegar la línea a la anterior.
2. **Truncamiento (`live_analyst_check.py`).** Antes aprobaba con `SECCION_FALTANTE` aunque no se hubiera detectado el corte y, si Ollama fallaba, el resultado no contaba como fallo (código de salida 0). Ahora registra el `done_reason` real de Ollama: OK solo con `length` + `RESPUESTA_TRUNCADA` + `CON_ERRORES`; `NO_CONCLUYENTE` si el modelo termina antes o Ollama no informa el motivo; `FALLO` ante un error. El límite baja de 150 a 60 tokens.
3. **Texto erróneo.** Antes fallaba en falso si SMA20 y SMA50 valían lo mismo a 2 decimales o si el RSI real era 99.9, y aprobaba con cualquier advertencia del código esperado, en cualquier línea. Ahora planta solo errores que lo son con esos datos (recomendación, cifra ausente del contexto y cifra real atribuida a otra métrica) y exige detectar cada uno en su propia línea. Los errores que no pueden plantarse se informan como NO APLICABLE.
4. **Pruebas.** La suite verifica que importa los módulos de su propia carpeta: si Python cargara otra copia de `src`, se detiene con el código 3 sin ejecutar pruebas. Se agregó la sección H (16 pruebas, 7 de regresión). Resultado: 491/491.
