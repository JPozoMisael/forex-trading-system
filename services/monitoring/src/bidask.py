"""
Bid y Ask en cada señal: qué línea de MetaTrader activa la entrada, el stop y
los objetivos, y a qué precio tienen que llegar las VELAS del gráfico (que en
MT5 muestran el Bid) para que eso pase.

- Compra: entra al Ask y sale al Bid. La compra limitada se activa cuando el
  Ask baja hasta la entrada, o sea cuando las velas llegan a entrada − spread.
  El stop y los TP se tocan con el Bid: se ven tal cual en las velas.
- Venta: entra al Bid (se ve en las velas) y sale al Ask. El stop salta cuando
  el Ask lo toca: las velas todavía están `spread` por debajo. El TP se cobra
  cuando el Ask baja hasta él: las velas tienen que pasar `spread` más abajo.

El sistema no ve el Ask de XM: usa el spread de Dukascopy del último minuto y el
típico configurado (shared/fx.py), el mayor de los dos. Es una ayuda para leer
el gráfico; no cambia la señal ni lo que hace el simulador.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from charts import digits, move_text
from shared.fx import get_pip_size, instrument_costs
from shared.logger import get_logger
from shared.targets import tp_levels

log = get_logger(__name__)

WIDE_FACTOR = 2.0  # spread actual ≥ 2× el típico: se avisa (noticias, feriados, apertura del domingo)


def live_spread_pips(pair: str, quote: Optional[Callable] = None) -> Optional[float]:
    """Spread del último minuto en pips (Dukascopy). None si no se pudo leer: la señal sale igual."""
    try:
        if quote is None:
            from shared.dukascopy import DukascopyClient

            quote = DukascopyClient().get_price
        q = quote(pair)
        if not q:
            return None
        spread = float(q.get("spread", q["ask"] - q["bid"]))
        return spread / get_pip_size(pair) if spread >= 0 else None
    except Exception as e:
        log.warning(f"No se pudo leer el spread actual de {pair}: {e}")
        return None


def mt5_expiry(expires_at: Any) -> Optional[str]:
    """
    Vencimiento de la orden limitada en HORA DEL SERVIDOR DE XM, listo para el campo "Vencimiento →
    Especificado" de MT5 ('30.12.2026 17:00'). None si no hay vencimiento o no se entiende.
    """
    from shared.mt5_client import server_utc_offset_seconds

    if expires_at in (None, ""):
        return None
    try:
        dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00")) if isinstance(expires_at, str) else expires_at
        if hasattr(dt, "to_pydatetime"):
            dt = dt.to_pydatetime()
        dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except Exception:
        return None
    server = dt + timedelta(seconds=server_utc_offset_seconds(dt))
    return f"{server:%d.%m.%Y %H:%M}"


def mt5_levels(sig: Dict[str, Any], live_pips: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """
    Niveles de la señal vistos en MetaTrader. Para cada uno: el precio de la
    orden, la línea que lo dispara (bid/ask) y dónde tienen que estar las velas
    (Bid). None si a la señal le faltan precios.
    """
    pair = sig.get("pair") or ""
    entry, sl, tp = sig.get("entry_price"), sig.get("stop_loss"), sig.get("take_profit")
    if not isinstance(entry, (int, float)) or not pair:
        return None
    pip = get_pip_size(pair)
    typical = float(instrument_costs(pair)["spread_pips"])
    used = max(typical, live_pips or 0.0)
    spread = used * pip
    buy = str(sig.get("direction", "")).lower() == "buy"
    limit = str(sig.get("order_type") or "market").lower() == "limit"

    def level(name, price, line):
        price = float(price)
        return {"nombre": name, "precio": price, "linea": line,
                "velas": price - spread if line == "ask" else price}

    levels = [level("Entrada", entry, "ask" if buy else "bid")]
    if isinstance(sl, (int, float)):
        levels.append(level("Stop", sl, "bid" if buy else "ask"))
    targets = tp_levels(entry, sl, tp)
    for i, (p, _) in enumerate(targets, 1):
        levels.append(level(f"TP{i}" + (" (cierra)" if i == 2 else ""), p, "bid" if buy else "ask"))
    if not targets and isinstance(tp, (int, float)):
        levels.append(level("Objetivo", tp, "bid" if buy else "ask"))
    return {"pair": pair, "buy": buy, "limit": limit,
            "vence_mt5": mt5_expiry(sig.get("expires_at")) if limit else None, "tipico": typical, "actual": live_pips, "usado": used,
            "spread": spread, "ancho": live_pips is not None and live_pips >= WIDE_FACTOR * typical,
            "niveles": levels}


def bid_ask_lines(ba: Optional[Dict[str, Any]]) -> List[str]:
    """Bloque de texto "EN METATRADER" para el correo y Telegram."""
    if not ba:
        return []
    pair, dg = ba["pair"], digits(ba["pair"])
    sp = lambda pips: move_text(pair, pips * get_pip_size(pair))  # noqa: E731
    now = f"ahora {sp(ba['actual'])} (Dukascopy) · " if ba["actual"] is not None else ""
    lines = ["", "👁 EN METATRADER (las velas muestran el Bid; activa la línea Ask para verlo)",
             f"Spread: {now}típico {sp(ba['tipico'])} · se calcula con {sp(ba['usado'])}; en XM puede ser mayor."]
    if ba["ancho"]:
        lines.append(f"⚠️ El spread está {ba['actual'] / ba['tipico']:.1f} veces el normal (poco volumen o noticia): "
                     "la entrada y el stop quedan más lejos de lo que parece. Mejor esperar a que baje.")
    entry, *rest = ba["niveles"]
    e = f"{entry['precio']:.{dg}f}"
    v = f"{entry['velas']:.{dg}f}"
    if ba["buy"] and ba["limit"]:
        lines.append(f"Entrada {e}: se activa cuando la línea ASK la toca, con las velas en ≈ {v}. Si las velas "
                     f"llegan a {e} y no bajan {sp(ba['usado'])} más, la orden no se activa.")
    elif ba["buy"]:
        lines.append(f"Entrada: compras al ASK, ≈ {sp(ba['usado'])} por encima de las velas.")
    elif ba["limit"]:
        lines.append(f"Entrada {e}: se activa con el Bid, cuando las velas la tocan.")
    else:
        lines.append("Entrada: vendes al Bid, el precio que ves en las velas.")
    if ba["buy"]:
        if rest:
            names = ", ".join(f"{x['nombre'].split(' ')[0]} {x['precio']:.{dg}f}" for x in rest)
            lines.append(f"{names}: se tocan con el Bid, los ves tal cual en las velas.")
    else:
        for x in rest:
            p, vv = f"{x['precio']:.{dg}f}", f"{x['velas']:.{dg}f}"
            if x["nombre"] == "Stop":
                lines.append(f"Stop {p}: salta cuando la línea ASK lo toca, con las velas todavía en ≈ {vv} "
                             f"({sp(ba['usado'])} antes).")
            else:
                lines.append(f"{x['nombre']} {p}: se cobra con la línea ASK, las velas tienen que bajar a ≈ {vv}.")
    if ba.get("vence_mt5"):
        lines.append(f"⌛ Vencimiento en MT5: Especificado → {ba['vence_mt5']} (hora del servidor de XM). Ponlo al "
                     "crear la orden: si no, MT5 la deja abierta para siempre y podría activarse cuando el OB ya "
                     "no vale.")
    return lines


def chart_marks(ba: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Líneas a dibujar en el gráfico de la señal: dónde tienen que estar las velas en los casos que engañan."""
    if not ba or ba["spread"] <= 0:
        return []
    marks = []
    for x in ba["niveles"]:
        if x["linea"] != "ask":
            continue
        if x["nombre"] == "Entrada" and ba["limit"]:
            marks.append({"precio": x["velas"], "texto": "velas (Bid) ≈ {p}: aquí se activa"})
        elif x["nombre"] == "Stop":
            marks.append({"precio": x["velas"], "texto": "velas (Bid) ≈ {p}: aquí ya salta el stop"})
    return marks
