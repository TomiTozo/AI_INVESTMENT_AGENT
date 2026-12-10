# Encargo de revisión independiente — Analista IA v3.0.1

Pega este texto en una conversación nueva con Claude, junto con el ZIP `analista_ia_v3_0_1.zip` (o sus archivos). Está escrito para un revisor que **no participó** en el desarrollo.

---

Actúa como ingeniero revisor independiente del subsistema «Analista IA» del proyecto AI Investment Agent (Python 3.14 en Windows 11, pandas, requests, Supabase solo lectura, Ollama local con qwen3.5:9b). No reescribas el diseño: busca **defectos demostrables** y corrígelos con una prueba de regresión cada uno. No declares probado nada que no hayas ejecutado.

## Arquitectura (debe preservarse)
Supabase → `dashboard_data.py` (lectura; no incluido) → `analyst_facts.py` (hechos deterministas, sin red) → contexto de texto → Ollama/Qwen (interpreta) → validador Python en `ai_analyst.py` (solo advierte; nunca reescribe el texto de Qwen) → informe con estado `SIN_OBSERVACIONES` / `CON_ADVERTENCIAS` / `CON_ERRORES`.
- Fuente de verdad de los indicadores: los valores almacenados por la ingesta (`supabase_sync.py`, no incluido). `indicators.py` solo **verifica** (SMA simple, RSI de Wilder) y nunca reemplaza valores.
- `market_calendar.py`: calendarios de `exchange_calendars` 4.13.4 por símbolo (convención Yahoo). Sin calendario confirmado, el estado se declara «NO verificado».
- Seguridad: Ollama solo por `http://` a localhost / 127.0.0.1 / ::1, sin proxies ni redirecciones y con timeout; sin escrituras en Supabase ni operaciones.

## Archivos
- `src/analyst_facts.py` (hechos 2.0) · `src/ai_analyst.py` (prompt 2.3) · `src/market_calendar.py` (nuevo) · `src/indicators.py` (nuevo)
- `tests/test_analyst_offline.py`: 491 pruebas aisladas (la sección H cubre los criterios de `live_analyst_check.py`); un grupo 2 opcional (`--integracion`) que usa el `dashboard_data.py` real con Supabase simulado.
- `tests/live_analyst_check.py`: batería real para el PC del usuario. El truncamiento solo es OK con `done_reason=length` + `RESPUESTA_TRUNCADA`; el texto erróneo exige detectar cada error plantado en su propia línea.
- `requirements_analyst.txt` (solo para instalar; no se copia al proyecto: la dependencia se registra en `requirements.txt`), `README_ANALYST_TESTS.md`, `INFORME_FINAL_v3_0.md`, `MANIFEST.txt` (SHA-256), `resultado_pruebas.txt`.

## Cómo ejecutar
```
pip install pandas numpy requests exchange_calendars==4.13.4
python -W error tests/test_analyst_offline.py          # esperado: 491 de 491
```

## Revisa especialmente (riesgos conocidos)
1. **Continuidad por sesiones** (`compute_facts`): sesiones faltantes, registros en feriados, registros inválidos o sin fecha, tolerancia de 1 día por zona horaria y frescura (≥2 sesiones sin dato = desactualizado). ¿Hay casos en que un festivo cuente como hueco, o un hueco real pase como continuo?
2. **Retornos de mes calendario**: «mes en curso / mes del último dato» y «último mes completo». Solo son verificables si el último registro de cada mes es la última sesión del mes según el calendario y el tramo es continuo. Revisa los cambios de año (enero ↔ diciembre) y los historiales que empiezan a mitad de mes.
3. **Identificación de `return_monthly_pct`** por coincidencia (±0,1 pp) con 21 sesiones, mes en curso o último mes. ¿Puede coincidir por casualidad con dos períodos? ¿Se rotula bien en el contexto y en el validador (`_slots`, `stored_monthly_for`)?
4. **Verificación de indicadores**: tolerancias (SMA: el mayor entre 0,01 y 0,05 %; RSI: 0,5 puntos con al menos 60 cierres continuos) y la ventana continua exigida. ¿Riesgo de DIFIERE falso por redondeo, o de VERIFICADO falso?
5. **Validador** (`check_percent_values`, `_slots`, `_signal_issues`, `check_categorical_claims`, `_categorical_segments`, `check_scenarios`): falsos positivos y falsos negativos en español real. Las decisiones aceptadas provisionalmente son: lo que sigue a «si» hasta el final de la oración es hipotético; «cuando» + pasado es temporal; los descargos negados de sustantivos no se marcan; `VARIACION_NO_CONTINUA` es MEDIA.
6. **Escenarios**: exactamente uno alcista, uno lateral y uno bajista. Sin etiqueta, el tipo se deduce de la condición.
7. **Mapeo de calendarios** (`calendar_code_for`): los 49 símbolos del universo están en la prueba B5. ¿Alguna asignación es discutible? ¿Son correctos ^IBEX → XMAD y los índices de EE. UU. → XNYS?
8. **Compatibilidad**: contratos entre `compute_facts`, `render_context` y el validador; los campos de `analyze_instrument` están fijados por una prueba; la CLI (`--check`, `--context`, `--timeout`).

## Lo que no se pudo verificar (no lo trates como defecto si no lo puedes demostrar)
- El código real de `dashboard_data.py`, `supabase_client.py` y `supabase_sync.py` (fórmulas de la ingesta, precios ajustados, definición de `return_monthly_pct`).
- Ollama/Qwen y Supabase reales.
- Python 3.14.10 exacto (se usó 3.14.6).

## Entrega esperada
Los archivos corregidos completos (si hubo cambios); una tabla de defectos (archivo, defecto, corrección y prueba); el resultado exacto de la suite (aprobadas, fallidas y omitidas) y el entorno; y el dictamen: APTO PARA PRUEBAS LOCALES / APTO CON LIMITACIONES DOCUMENTADAS / NO APTO.
