"""
Los 3 objetivos (TP) que acompañan a cada señal y hasta cuál llegó cada operación.

  TP1 = 1 vez el riesgo · TP2 = el objetivo de la estrategia · TP3 = 3 veces el riesgo

El sistema sigue cerrando TODA la operación en TP2 (lo que se validó en el backtest).
TP1 y TP3 son referencias: se miden (balance semanal) antes de decidir si conviene
cerrar por partes. Fijado el 2026-12-14, antes de ver resultados.
"""
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

TP1_R = 1.0
TP3_R = 3.0


def tp_levels(entry: Any, sl: Any, tp: Any) -> List[Tuple[float, float]]:
    """[(precio, R)] de TP1, TP2 y TP3, o [] si faltan datos o no son coherentes."""
    if not all(isinstance(v, (int, float)) for v in (entry, sl, tp)):
        return []
    risk = abs(entry - sl)
    if risk <= 0 or not (sl < entry < tp or tp < entry < sl):
        return []
    r2 = abs(tp - entry) / risk
    r1 = TP1_R if r2 > TP1_R * 1.1 else r2 / 2  # siempre en orden: TP1 < TP2 < TP3
    r3 = TP3_R if r2 < TP3_R * 0.9 else r2 + 1.0
    sign = 1 if tp > entry else -1
    return [(entry + sign * r1 * risk, r1), (float(tp), r2), (entry + sign * r3 * risk, r3)]


def tp_reached(candles: Iterable[Dict[str, Any]], entry: float, sl: float, tp: float,
               fill_candle: Optional[datetime] = None) -> Tuple[int, bool]:
    """
    (cuántos TP tocó antes del stop original, si tocó el stop), siguiendo las velas aunque la
    operación ya se haya cerrado en TP2. Stop y TP en la misma vela = stop, y en la vela en que
    se llenó una orden limitada (`fill_candle`) solo cuenta el stop: como el simulador.
    """
    levels = tp_levels(entry, sl, tp)
    buy = tp > entry
    hit = 0
    for c in candles:
        if (c["low"] <= sl) if buy else (c["high"] >= sl):
            return hit, True
        if fill_candle is not None and c["timestamp"] == fill_candle:
            continue
        while hit < len(levels) and ((c["high"] >= levels[hit][0]) if buy else (c["low"] <= levels[hit][0])):
            hit += 1
        if hit == len(levels):
            break
    return hit, False
