# Analista IA v3.0.1 — Cómo probarlo en Windows 11

Proyecto: `C:\AI_INVESTMENT_AGENT` · Python del entorno: `.\.venv\Scripts\python.exe` (no hace falta activar el entorno).
Todo lo que sigue es de **solo lectura** respecto de Supabase: el analista no escribe datos ni ejecuta operaciones.

## Qué contiene el ZIP `analista_ia_v3_0_1.zip`

| Archivo del ZIP | Estado | Qué hacer con él |
|---|---|---|
| `src/analyst_facts.py` | Reemplaza | copiar a `src\` (paso 5) |
| `src/ai_analyst.py` | Reemplaza | copiar a `src\` (paso 5) |
| `src/market_calendar.py` | **Nuevo** (calendarios bursátiles) | copiar a `src\` (paso 5) |
| `src/indicators.py` | **Nuevo** (fórmulas de referencia SMA/RSI, solo para verificar) | copiar a `src\` (paso 5) |
| `tests/test_analyst_offline.py` | Reemplaza (o nuevo si no existe) | copiar a `tests\` (paso 5) |
| `tests/live_analyst_check.py` | **Nuevo** (pruebas reales con Qwen y Supabase) | copiar a `tests\` (paso 5) |
| `requirements_analyst.txt` | Dependencia `exchange_calendars==4.13.4` | **no se copia**: se usa desde la carpeta de revisión para instalar (paso 3) |
| `README_ANALYST_TESTS.md`, `MANIFEST.txt`, `INFORME_FINAL_v3_0.md`, `REVISION_CLAUDE_v3_0.md`, `resultado_pruebas.txt` | Documentación | **no se copian**: quedan en la carpeta de revisión |

La dependencia queda registrada en **un solo lugar**: tu `requirements.txt` (paso 3). No se agrega un segundo archivo de dependencias al proyecto.
No se modifican `supabase_sync.py`, `dashboard_data.py`, `supabase_client.py`, `market_data.py`, `market_sync.py` ni `app.py`.

## Secuencia (PowerShell, desde `C:\AI_INVESTMENT_AGENT`)

Descarga `analista_ia_v3_0_1.zip` en tu carpeta Descargas y abre PowerShell.

### 1. Respaldar los archivos actuales (no borra nada)
```powershell
cd C:\AI_INVESTMENT_AGENT
$r = "respaldo_analista_" + (Get-Date -Format "yyyyMMdd_HHmmss")
New-Item -ItemType Directory -Path "$r\src","$r\tests" -Force | Out-Null
Copy-Item src\analyst_facts.py, src\ai_analyst.py, src\market_calendar.py, src\indicators.py "$r\src\" -ErrorAction SilentlyContinue
Copy-Item tests\test_analyst_offline.py, tests\live_analyst_check.py "$r\tests\" -ErrorAction SilentlyContinue
Copy-Item requirements.txt "$r\" -ErrorAction SilentlyContinue
Write-Host "Respaldo en $r"
```

### 2. Descomprimir en una carpeta aparte y verificar la integridad
```powershell
Expand-Archive "$env:USERPROFILE\Downloads\analista_ia_v3_0_1.zip" -DestinationPath revision_v3_0_1 -Force
Get-FileHash revision_v3_0_1\src\*.py, revision_v3_0_1\tests\*.py, revision_v3_0_1\requirements_analyst.txt -Algorithm SHA256 | Format-Table Hash, Path -AutoSize
Test-Path src\market_calendar.py
Test-Path src\indicators.py
```
- Los hashes deben coincidir con `revision_v3_0_1\MANIFEST.txt` (en el manifiesto, en minúsculas).
- Las dos últimas líneas deben responder `False`. Si alguna responde `True`, **detente y avísame**: ya existe un archivo con ese nombre y no debe sobrescribirse sin revisarlo.

### 3. Instalar la dependencia y registrarla en `requirements.txt`
Instalar (desde la carpeta de revisión, sin copiar el archivo al proyecto):
```powershell
.\.venv\Scripts\python.exe -m pip install -r revision_v3_0_1\requirements_analyst.txt
.\.venv\Scripts\python.exe -c "import exchange_calendars as x; print('exchange_calendars', x.__version__)"
```
Debe mostrar `exchange_calendars 4.13.4`.

Registrar (para que `pip install -r requirements.txt` la instale en el futuro):
```powershell
Select-String -Path requirements.txt -Pattern "exchange[-_.]calendars"
```
- Si **no muestra nada**: abre el archivo con `notepad requirements.txt`, agrega al final, **en una línea propia**, `exchange_calendars==4.13.4`, guarda y repite el `Select-String`: ahora debe mostrar esa línea.
- Si muestra `exchange_calendars==4.13.4`: ya está registrada; no cambies nada.
- Si muestra **otra versión**: no la cambies y avísame.

Se edita con el Bloc de notas, y no con `Add-Content`, porque el Bloc de notas conserva la codificación del archivo. En PowerShell 5.1, `Add-Content` puede escribir en otra codificación (por ejemplo, si `requirements.txt` se generó con `pip freeze > requirements.txt`, que lo deja en UTF-16) o pegar la línea a la anterior si el archivo no termina en salto de línea.

### 4. Pruebas offline en la carpeta de revisión (sin tocar tu proyecto)
```powershell
.\.venv\Scripts\python.exe -W error revision_v3_0_1\tests\test_analyst_offline.py
```
Resultado esperado al final: `GRUPO 1 (aislado): 491 de 491 pruebas correctas`.
- La línea `(se esperaba ValueError y se obtuvo KeyError: 'x')` es intencional.
- Si aparece `se importaron desde fuera de …`, las pruebas no se ejecutaron porque Python cargó otra copia de `src` (revisa la variable PYTHONPATH) y debes avisarme.

### 5. Copiar los archivos de código al proyecto
```powershell
New-Item -ItemType Directory -Path tests -Force | Out-Null
Copy-Item revision_v3_0_1\src\analyst_facts.py, revision_v3_0_1\src\ai_analyst.py, revision_v3_0_1\src\market_calendar.py, revision_v3_0_1\src\indicators.py src\ -Force
Copy-Item revision_v3_0_1\tests\test_analyst_offline.py, revision_v3_0_1\tests\live_analyst_check.py tests\ -Force
.\.venv\Scripts\python.exe -W error tests\test_analyst_offline.py
```
Debe repetir `491 de 491`. Solo se copian los 6 archivos `.py`, no la documentación ni `requirements_analyst.txt`.

### 6. Integración de lectura con tu `dashboard_data.py` (Supabase simulado)
```powershell
.\.venv\Scripts\python.exe tests\test_analyst_offline.py --integracion
```
Esperado: el grupo 2 se ejecuta y todas sus pruebas pasan. Si aparece `LIMITACIÓN DEL ARNÉS`, es un límite de la prueba, no del analista: envíame esa línea.

### 7. Ollama/Qwen
```powershell
.\.venv\Scripts\python.exe -m src.ai_analyst --check
```
Esperado: `Ollama OK en http://localhost:11434. Modelo qwen3.5:9b instalado.`

### 8. Lectura real de Supabase (sin modelo)
```powershell
.\.venv\Scripts\python.exe -m src.ai_analyst SPY --context
```
Revisa que aparezcan `Calendario de sesiones: XNYS`, `VERIFICACIÓN DE INDICADORES ALMACENADOS` y los retornos de 5 y 21 sesiones, del mes en curso y del último mes completo.

### 9. Primer análisis real
```powershell
.\.venv\Scripts\python.exe -m src.ai_analyst SPY
```
Al final verás `ESTADO: SIN_OBSERVACIONES`, `CON_ADVERTENCIAS` o `CON_ERRORES` y la lista de advertencias. El texto de Qwen nunca se modifica.

### 10. Batería real (varios mercados, respuesta truncada forzada y texto erróneo)
```powershell
.\.venv\Scripts\python.exe tests\live_analyst_check.py
```
Analiza SPY, SAP.DE, 7203.T, BTC-USD y CLP=X y guarda los resultados en `analyst_live_results\<fecha>\`. Cada análisis puede tardar alrededor de un minuto.
- **Truncamiento** (límite de 60 tokens): `OK` solo si Ollama informa que cortó la respuesta (`done_reason=length`) y el analista la marca como `RESPUESTA_TRUNCADA`. Si el modelo termina antes o Ollama no informa el motivo, el resultado es `NO_CONCLUYENTE`, nunca `OK`.
- **Texto erróneo**: `OK` solo si cada error plantado (recomendación, cifra inexistente en el contexto y cifra de otra métrica) se detecta en su propia línea. Si con tus datos un error no puede plantarse (p. ej. no hay SMA ni RSI), se informa como `NO APLICABLE`.
- Código de salida: `0` solo si todo es concluyente y correcto; `2` si hay algo que revisar o no concluyente; `1` si Ollama no responde.

## Qué enviar si algo falla
1. Las líneas que empiezan con `FAIL` o el mensaje `ERROR`/`Traceback` completo.
2. Para la integración: `src\dashboard_data.py` y la parte de `src\supabase_client.py` con `select_rows` (sin `.env` ni claves).
3. Para la verificación de indicadores, si dice `DIFIERE` con tus datos reales: `src\supabase_sync.py` (sin claves), para comprobar qué fórmula usa la ingesta.
4. De la batería real: `analyst_live_results\<fecha>\RESUMEN.txt` y, si hay `CON_ERRORES` o `NO_CONCLUYENTE`, el `*_analisis_qwen.txt` y `*_validacion.json` de ese instrumento.

## Notas de compatibilidad
- Probado en Python 3.14.6 y 3.13.18 con pandas 3.1.2 / 2.3.3, numpy 2.5, requests 2.34 y exchange_calendars 4.13.4. Tu PC usa Python 3.14.10 (no disponible en el entorno de prueba).
- Con pandas 2.x y numpy 2.5, `-W error` falla al importar `exchange_calendars` por un aviso interno de pandas (no del analista); en ese caso ejecuta las pruebas sin `-W error`.
- Si `exchange_calendars` no está instalada, el analista sigue funcionando, pero declara la continuidad como NO verificada (días corridos). La suite offline sí la exige y, si falta, termina con código 3 sin ejecutar pruebas.
