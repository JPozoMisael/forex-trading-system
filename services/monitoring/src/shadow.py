"""
Seguimiento "en sombra" de las señales rechazadas por el cupo: qué habría pasado
si se hubieran abierto. Responde a la pregunta del usuario (2026-12-29): ¿el
límite de posiciones nos hace perder buenas operaciones?

- El risk-manager guarda cada rechazo en risk_events con la señal y su SL/TP.
- Aquí se resuelve con las velas guardadas y las MISMAS reglas del simulador
  (execution-engine/brokers.py): a mercado se entra al precio de la señal ±
  medio spread; la limitada se llena cuando el ask (compra) o el bid (venta)
  llega al límite antes de vencer; SL y TP con el precio medio, el stop si los
  dos caen en la misma vela, y en la vela en que se llena una limitada solo
  cuenta el stop.
- El balance semanal compara su R con el de las operaciones que sí se abrieron.

Es solo medición: no cambia el límite ni la prioridad. Si en la revisión del
2027-02-09 las rechazadas rinden más, o alguna medida (confianza, Fibonacci, OB
a favor) separa las buenas de las malas, se pre-registra una regla de prioridad.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

import pandas as pd

from shared.config import settings
from shared.fx import get_pip_size, instrument_costs
from shared.logger import get_logger
from shared.models import OB_PRACTICE_STRATEGY, PRACTICE_STRATEGY

log = get_logger(__name__)

# Rechazos por cupo: la señal era válida y solo faltó lugar
KINDS = {"limite": "Límite de posiciones abiertas", "par_ocupado": "Ya existe una posición activa"}
KIND_NAMES = {"limite": "por el límite de posiciones", "par_ocupado": "por tener ya ese par abierto"}
SHADOW_DAYS = 7     # días que se sigue cada señal; sin SL ni TP en ese plazo queda "abierta"
LOOKBACK_DAYS = 120  # rechazos que entran en el balance
TIPOS = {PRACTICE_STRATEGY: "práctica", OB_PRACTICE_STRATEGY: "práctica OB"}

QUERY = ("SELECT timestamp, pair, strategy_name, reason, metadata FROM risk_events "
         "WHERE type = 'signal_rejected' AND timestamp >= %s ORDER BY timestamp")


def kind_of(reason: Optional[str]) -> Optional[str]:
    """'limite' / 'par_ocupado' si el rechazo fue por cupo; None si fue por otra cosa (spread, vencida…)."""
    for kind, text in KINDS.items():
        if reason and reason.startswith(text):
            return kind
    return None


def shadow_note(reason: Optional[str]) -> str:
    """Frase para el aviso de rechazo: si fue por cupo, se sigue en sombra."""
    if kind_of(reason) is None:
        return ""
    return ("\nLa seguimos en sombra: el balance semanal dirá si habría ganado, para saber si el límite nos "
            "hace perder buenas operaciones.")


def _ts(v) -> Optional[pd.Timestamp]:
    if v is None or v == "":
        return None
    t = pd.Timestamp(v)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def shadow_outcome(sig: Dict[str, Any], sl: Optional[float], tp: Optional[float],
                   candles: Iterable[Dict[str, Any]], now: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Qué habría pasado con la señal. `candles`: velas POSTERIORES a la de la señal
    (timestamp, high, low), en orden. Devuelve {"res": tp | sl | abierta | no_llenó | sin_datos, "r", "fin"}.
    """
    entry, pair = sig.get("entry_price"), sig.get("pair") or ""
    if not isinstance(entry, (int, float)) or sl is None or tp is None or entry == sl:
        return {"res": "sin_datos", "r": None, "fin": None}
    buy = str(sig.get("direction", "")).lower() == "buy"
    limit = str(sig.get("order_type") or "market").lower() == "limit"
    hs = instrument_costs(pair)["spread_pips"] * get_pip_size(pair) / 2
    expires = _ts(sig.get("expires_at"))
    start = _ts(sig.get("timestamp"))
    now = pd.Timestamp(now or datetime.now(timezone.utc))

    fill, fill_t = (None, None) if limit else (entry + hs if buy else entry - hs, None)
    for c in candles:
        t = _ts(c["timestamp"])
        hi, lo = float(c["high"]), float(c["low"])
        first = False
        if fill is None:
            if expires is not None and t >= expires:
                return {"res": "no_llenó", "r": None, "fin": expires}
            if (buy and lo + hs <= entry) or (not buy and hi - hs >= entry):
                fill, fill_t, first = float(entry), t, True
            else:
                continue
        opened = fill_t if fill_t is not None else start
        if opened is not None and t >= opened + timedelta(days=SHADOW_DAYS):
            break  # siete días sin tocar SL ni TP: queda abierta
        risk = abs(fill - sl)
        if (buy and lo <= sl) or (not buy and hi >= sl):
            return {"res": "sl", "r": -1.0, "fin": t}
        if not first and ((buy and hi >= tp) or (not buy and lo <= tp)):
            return {"res": "tp", "r": abs(tp - fill) / risk, "fin": t}
    if fill is None:
        if expires is not None and now >= expires:
            return {"res": "no_llenó", "r": None, "fin": expires}
    return {"res": "abierta", "r": None, "fin": None}  # sigue abierta, o la limitada aún espera


def shadow_rows(events: List[Dict[str, Any]], candles_after: Callable[[str, Any], List[Dict[str, Any]]],
                now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Un dict por rechazo por cupo: tipo (modelo / práctica / práctica OB), motivo, resultado y R."""
    out = []
    for ev in events:
        kind = kind_of(ev.get("reason"))
        meta = ev.get("metadata") or {}
        sig = meta.get("signal") or {}
        if kind is None or not sig:
            continue
        res = shadow_outcome(sig, meta.get("stop_loss"), meta.get("take_profit"),
                             candles_after(sig.get("pair") or ev.get("pair"), sig.get("timestamp")), now)
        out.append({"tipo": TIPOS.get(ev.get("strategy_name"), "modelo"), "motivo": kind, "pair": ev.get("pair"),
                    "confianza": sig.get("confidence"), "cuando": ev.get("timestamp"), **res})
    return out


def _stats(rs: List[float]) -> str:
    return (f"{len(rs)} cerradas · acierta {sum(r > 0 for r in rs) / len(rs) * 100:.0f} % · "
            f"{sum(rs) / len(rs):+.2f} R por operación")


def shadow_lines(rows: List[Dict[str, Any]], abiertas_r: Optional[Dict[str, List[float]]] = None) -> List[str]:
    """
    Bloque del balance semanal. `abiertas_r`: R de las que SÍ se abrieron por tipo, para comparar.
    """
    out = ["¿El límite nos hace perder buenas operaciones? (rechazadas por cupo, seguidas en sombra)"]
    if not rows:
        return out + ["Aún no hay señales rechazadas por cupo desde que se registran (2026-12-29)."]
    for tipo, nombre in (("modelo", "Modelo"), ("práctica", "Práctica"), ("práctica OB", "Práctica OB")):
        group = [x for x in rows if x["tipo"] == tipo]
        if not group:
            continue
        rs = [float(x["r"]) for x in group if x["r"] is not None]
        pend = sum(x["res"] == "abierta" for x in group)
        nofill = sum(x["res"] == "no_llenó" for x in group)
        motivos = ", ".join(f"{sum(x['motivo'] == k for x in group)} {KIND_NAMES[k]}" for k in KINDS
                            if any(x["motivo"] == k for x in group))
        line = f"• {nombre}: {len(group)} rechazadas ({motivos}). En sombra: " + (_stats(rs) if rs else "ninguna cerrada aún")
        extra = [f"{pend} siguen abiertas"] if pend else []
        extra += [f"{nofill} no se habrían llenado"] if nofill else []
        if extra:
            line += " · " + ", ".join(extra)
        out.append(line)
        real = (abiertas_r or {}).get(tipo) or []
        if real and rs:
            out.append(f"   Las que sí se abrieron: {_stats(real)}.")
    out.append("Si las rechazadas rinden igual o menos que las abiertas, el límite no nos cuesta. Con menos de 30 en "
               "cada grupo la diferencia puede ser suerte. Se decide en la revisión del 2027-02-09.")
    return out


def load_shadow(now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Rechazos por cupo de los últimos LOOKBACK_DAYS, resueltos con las velas de la BD. [] si falla."""
    import psycopg2
    from psycopg2.extras import RealDictCursor

    now = now or datetime.now(timezone.utc)
    max_bars = int(SHADOW_DAYS * 24 * 60 / settings.granularity_minutes) + 50
    try:
        conn = psycopg2.connect(settings.postgres_dsn, connect_timeout=5)
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(QUERY, (now - timedelta(days=LOOKBACK_DAYS),))
                events = cur.fetchall()

                def candles_after(pair, ts):
                    cur.execute("SELECT timestamp, high, low FROM candles WHERE pair = %s AND granularity = %s "
                                "AND timestamp > %s ORDER BY timestamp LIMIT %s",
                                (pair, settings.candle_granularity, ts, max_bars))
                    return cur.fetchall()

                return shadow_rows(events, candles_after, now)
        finally:
            conn.close()
    except Exception:
        log.exception("No se pudo seguir en sombra las señales rechazadas")
        return []
