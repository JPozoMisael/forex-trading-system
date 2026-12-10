"""
Atraso de los datos: cuánto después de cerrar una vela llega al sistema.

El data-collector anota, por cada vela nueva que publica, los minutos entre su
cierre (apertura + duración) y el momento en que la recibió del proveedor. Se
guardan las últimas MAX_ITEMS por par en Redis (lista state:data_lag:<PAR>). El
balance semanal resume la última semana.

No se anota la primera vela de cada arranque: viene del backfill y su atraso
mide el reinicio del contenedor, no al proveedor.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from shared.config import GRANULARITY_MINUTES, settings

MAX_ITEMS = 1500   # ~2 meses de velas H1 por par
LATE_MINUTES = 30  # desde aquí una vela cuenta como "tardía"


def lag_minutes(candle_open: datetime, granularity: str, now: datetime) -> float:
    if candle_open.tzinfo is None:  # las velas se guardan en UTC
        candle_open = candle_open.replace(tzinfo=timezone.utc)
    close = candle_open + timedelta(minutes=GRANULARITY_MINUTES[granularity.upper()])
    return max(0.0, (now - close).total_seconds() / 60)


def record_lag(bus, pair: str, candle_open: datetime, granularity: str, now: datetime) -> float:
    lag = lag_minutes(candle_open, granularity, now)
    bus.push_json(f"{settings.key_data_lag_prefix}{pair}",
                  {"vela": candle_open.isoformat(), "llego": now.isoformat(), "min": round(lag, 1)}, MAX_ITEMS)
    return lag


def summarize(entries: List[Dict[str, Any]], now: datetime, days: int = 7) -> Optional[Dict[str, Any]]:
    """Mediana, percentil 90, peor y cuántas tardías entre las velas que llegaron en los últimos `days` días."""
    since = now - timedelta(days=days)
    mins = sorted(float(e["min"]) for e in entries
                  if isinstance(e, dict) and "min" in e and datetime.fromisoformat(e["llego"]) >= since)
    if not mins:
        return None
    n = len(mins)
    return {"n": n, "mediana": mins[(n - 1) // 2], "p90": mins[min(n - 1, int(0.9 * n))], "peor": mins[-1],
            "tardias": sum(m > LATE_MINUTES for m in mins)}


def fmt_minutes(m: float) -> str:
    m = int(round(m))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"
