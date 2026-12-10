"""
AI Investment Agent - Fórmulas de referencia de indicadores (sin red, sin Supabase).

Uso actual: VERIFICAR los indicadores almacenados (fuente de verdad: los valores
que guarda la ingesta en Supabase). Este módulo no reemplaza ni corrige esos
valores; si la verificación no coincide, el analista lo informa.

Definiciones:
  - SMA(n): media aritmética de los últimos n cierres.
  - RSI(14) de Wilder: primera media de ganancias/pérdidas = promedio simple de
    los primeros 14 cambios; después, media suavizada
    avg = (avg_anterior * 13 + valor) / 14. RSI = 100 - 100 / (1 + avg_gan / avg_pérd).
    Si avg_pérd = 0, RSI = 100 (o 50 si tampoco hubo ganancias).

Pendiente (requiere revisar src/supabase_sync.py): confirmar que la ingesta usa
estas mismas definiciones y, si corresponde, que importe este módulo para que
exista una única implementación.
"""

from __future__ import annotations

import math

RSI_PERIOD = 14


def sma(closes, period):
    """SMA de los últimos `period` cierres, o None si no hay suficientes valores finitos."""
    values = [float(c) for c in closes]
    if period <= 0 or len(values) < period:
        return None
    window = values[-period:]
    if not all(math.isfinite(v) for v in window):
        return None
    return sum(window) / period


def rsi_wilder(closes, period=RSI_PERIOD):
    """Último RSI de Wilder, o None si hay menos de period + 1 cierres finitos."""
    values = [float(c) for c in closes]
    if len(values) < period + 1 or not all(math.isfinite(v) for v in values):
        return None
    changes = [b - a for a, b in zip(values[:-1], values[1:])]
    gains = [max(c, 0.0) for c in changes]
    losses = [max(-c, 0.0) for c in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for g, l in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
