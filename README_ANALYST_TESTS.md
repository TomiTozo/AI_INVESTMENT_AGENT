# Analista IA v3.0 — Cómo probarlo en Windows 11

Proyecto: `C:\AI_INVESTMENT_AGENT` · Python del entorno: `.\.venv\Scripts\python.exe` (no hace falta activar el entorno).
Todo lo que sigue es de **solo lectura** respecto de Supabase: el analista no escribe datos ni ejecuta operaciones.

## Qué contiene el ZIP `analista_ia_v3_0.zip`

| Archivo | Estado | Destino |
|---|---|---|
| `src/analyst_facts.py` | Reemplaza | `src\` |
| `src/ai_analyst.py` | Reemplaza | `src\` |
| `src/market_calendar.py` | **Nuevo** (calendarios bursátiles) | `src\` |
| `src/indicators.py` | **Nuevo** (fórmulas de referencia SMA/RSI para verificar) | `src\` |
| `tests/test_analyst_offline.py` | Reemplaza (o nuevo si no existe) | `tests\` |
| `tests/live_analyst_check.py` | **Nuevo** (pruebas reales con Qwen y Supabase) | `tests\` |
| `requirements_analyst.txt` | **Nuevo** (dependencia `exchange_calendars==4.13.4`) | raíz del proyecto |
| `README_ANALYST_TESTS.md`, `MANIFEST.txt`, informes | Documentación | raíz (opcional) |

No se modifican `supabase_sync.py`, `dashboard_data.py`, `supabase_client.py`, `market_data.py`, `market_sync.py` ni `app.py`.

## Secuencia para esta noche (PowerShell, una línea a la vez)

Descarga `analista_ia_v3_0.zip` en tu carpeta Descargas y abre PowerShell.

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

### 2. Descomprimir en una carpeta aparte y revisar qué archivos ya existen
```powershell
Expand-Archive "$env:USERPROFILE\Downloads\analista_ia_v3_0.zip" -DestinationPath revision_v3_0 -Force
Test-Path src\market_calendar.py
Test-Path src\indicators.py
```
Las dos últimas líneas deben responder `False`. Si alguna responde `True`, **detente y avísame**: ya existe un archivo con ese nombre y no debe sobrescribirse sin revisarlo.

### 3. Instalar la dependencia nueva
```powershell
.\.venv\Scripts\python.exe -m pip install -r revision_v3_0\requirements_analyst.txt
.\.venv\Scripts\python.exe -c "import exchange_calendars as x; print('exchange_calendars', x.__version__)"
```
Debe mostrar `exchange_calendars 4.13.4`. Para dejarla registrada en tu `requirements.txt` (solo la agrega si no está):
```powershell
if (-not (Select-String -Path requirements.txt -Pattern "exchange_calendars" -Quiet)) { Add-Content requirements.txt "exchange_calendars==4.13.4" }
```

### 4. Pruebas offline en la carpeta de revisión (sin tocar tu proyecto)
```powershell
.\.venv\Scripts\python.exe -W error revision_v3_0\tests\test_analyst_offline.py
```
Resultado esperado al final: `GRUPO 1 (aislado): 475 de 475 pruebas correctas`.
La línea `(se esperaba ValueError y se obtuvo KeyError: 'x')` es intencional.

### 5. Copiar los archivos al proyecto
```powershell
New-Item -ItemType Directory -Path tests -Force | Out-Null
Copy-Item revision_v3_0\src\analyst_facts.py, revision_v3_0\src\ai_analyst.py, revision_v3_0\src\market_calendar.py, revision_v3_0\src\indicators.py src\ -Force
Copy-Item revision_v3_0\tests\test_analyst_offline.py, revision_v3_0\tests\live_analyst_check.py tests\ -Force
Copy-Item revision_v3_0\requirements_analyst.txt . -Force
.\.venv\Scripts\python.exe -W error tests\test_analyst_offline.py
```
Debe repetir `475 de 475`.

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

## Qué enviar si algo falla
1. Las líneas que empiezan con `FAIL` o el mensaje `ERROR`/`Traceback` completo.
2. Para la integración: `src\dashboard_data.py` y la parte de `src\supabase_client.py` con `select_rows` (sin `.env` ni claves).
3. Para la verificación de indicadores, si dice `DIFIERE` con tus datos reales: `src\supabase_sync.py` (sin claves), para comprobar qué fórmula usa la ingesta.
4. De la batería real: `analyst_live_results\<fecha>\RESUMEN.txt` y, si hay `CON_ERRORES`, el `*_analisis_qwen.txt` y `*_validacion.json` de ese instrumento.

## Notas de compatibilidad
- Probado en Python 3.14.6 y 3.13.18 con pandas 3.1.2 / 3.0.5 / 2.3.3, numpy 2.5, requests 2.34 y exchange_calendars 4.13.4. Tu PC usa Python 3.14.10 (no disponible en el entorno de prueba).
- Con pandas 2.x y numpy 2.5, `-W error` falla al importar `exchange_calendars` por un aviso interno de pandas (no del analista); en ese caso ejecuta las pruebas sin `-W error`.
- Si `exchange_calendars` no está instalada, el analista sigue funcionando, pero declara la continuidad como NO verificada (días corridos). La suite offline sí la exige.
