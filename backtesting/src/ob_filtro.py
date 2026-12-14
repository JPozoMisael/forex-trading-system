"""
Simulador de la práctica de order block (orden limitada) con y sin el filtro de tendencia de
4 horas. Reglas PRE-REGISTRADAS en config.yaml (sección ob_filtro_h4, 2026-12-14).

Reproduce vela a vela lo que haría strategies/order_block.py en vivo, pero sin volver a
detectar todos los OB en cada vela (tests/test_ob_filtro.py comprueba que las señales son
idénticas a las de la estrategia real). Precios medios: se compra al ask y se vende al bid.
Resultado de cada operación en R y el de la OPUESTA en el mismo momento (test de permutación).
"""
from dataclasses import dataclass
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from retroceso50 import _resolve
from shared.fx import contract_size, get_pip_size, instrument_costs, quote_to_usd_rate
from shared.smc_core import BREAK_LOOKBACK, IMPULSE_ATR, IMPULSE_MAX_BARS, atr_series
from strategies.order_block import h4_trend

HISTORY = 900  # velas que recibe la estrategia en vivo (min_candles_required x 3)


@dataclass
class Params:
    edad_max_velas: int = 48
    buffer_stop_atr: float = 0.1
    rr: float = 2.0
    comision_por_lote: float = 7.0
    financiamiento_anual_pct: float = 3.0

    @classmethod
    def from_config(cls, cfg: Dict[str, Any]) -> "Params":
        ob, sec = cfg["practica_ob"], cfg["ob_filtro_h4"]
        return cls(int(ob["edad_max_velas"]), float(ob["buffer_stop_atr"]), float(ob["rr"]),
                   float(cfg["costes"]["comision_por_lote"]), float(sec["financiamiento_anual_pct"]))


def formed_blocks(df: pd.DataFrame, atr: np.ndarray) -> List[Dict[str, Any]]:
    """Todos los OB de la serie (la definición de shared/smc_core.py) y la vela del primer toque."""
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    n, out = len(df), []
    for i in range(BREAK_LOOKBACK, n - 1):
        bull = c[i] < o[i]
        d = 1 if bull else -1
        if c[i] == o[i] or d * (c[i + 1] - o[i + 1]) <= 0:
            continue
        ref = h[i - BREAK_LOOKBACK:i].max() if bull else l[i - BREAK_LOOKBACK:i].min()
        for m in range(1, IMPULSE_MAX_BARS + 1):
            j = i + m
            if j >= n or d * (c[j] - o[j]) <= 0:
                break
            if d * (c[j] - c[i]) >= IMPULSE_ATR * atr[i] and d * (c[j] - ref) > 0:
                edge, k = (h[i] if bull else l[i]), j + 1
                while k < n and d * ((l[k] if bull else h[k]) - edge) > 0:
                    k += 1
                out.append({"d": d, "idx": i, "fin": j, "toque": k, "top": h[i], "bottom": l[i]})
                break
    return out


def find_signals(df: pd.DataFrame, p: Params, h4_filter: bool) -> List[Dict[str, Any]]:
    """Las señales que emitiría la estrategia en vivo: una por OB, como mucho una por vela."""
    atr, close, n = atr_series(df), df["close"].to_numpy(dtype=float), len(df)
    alive: Dict[int, List[Dict[str, Any]]] = {}
    for ob in formed_blocks(df, atr):
        # Candidato desde que termina el impulso hasta el primer toque o la edad máxima
        for t in range(max(ob["fin"], HISTORY - 1), min(ob["toque"], ob["idx"] + p.edad_max_velas, n)):
            alive.setdefault(t, []).append(ob)
    life = pd.Timedelta(hours=p.edad_max_velas)
    sent, out = set(), []
    for t in sorted(alive):
        born = df.index[t] + pd.Timedelta(hours=1)  # la orden se coloca al cierre de la vela t
        cands = [ob for ob in alive[t] if ob["idx"] not in sent and df.index[ob["idx"]] + life > born]
        if not cands:
            continue
        tf4 = h4_trend(df.iloc[t - HISTORY + 1:t + 1])
        wanted = {"alcista": 1, "bajista": -1}.get(tf4)
        if h4_filter:
            cands = [ob for ob in cands if ob["d"] == wanted]
        if not cands or not atr[t] > 0:
            continue
        ob = max(cands, key=lambda x: x["idx"])
        d = ob["d"]
        entry, far = (ob["top"], ob["bottom"]) if d > 0 else (ob["bottom"], ob["top"])
        if d * (close[t] - entry) <= 0:
            continue
        sl = far - d * p.buffer_stop_atr * atr[t]
        sent.add(ob["idx"])
        out.append({"t": t, "ob": ob["idx"], "d": d, "entry": entry, "sl": sl,
                    "tp": entry + d * p.rr * abs(entry - sl), "tendencia_h4": tf4,
                    "a_favor": ob["d"] == wanted,
                    "vence": df.index[ob["idx"]] + life})
    return out


def simulate(df: pd.DataFrame, pair: str, p: Params, h4_filter: bool) -> pd.DataFrame:
    """Operaciones llenadas de una variante, con su R neto. `attrs`: señales, órdenes y vencidas."""
    costs, pip = instrument_costs(pair), get_pip_size(pair)
    hs, slip = costs["spread_pips"] * pip / 2, costs["slippage_pips"] * pip
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    idx, n = df.index, len(df)
    signals = find_signals(df, p, h4_filter)

    def net_r(d: int, fill: float, exit_px: float, risk: float, i0: int, i1: int) -> float:
        rate_in, rate_out = quote_to_usd_rate(pair, fill), quote_to_usd_rate(pair, exit_px)
        days = (idx[i1] - idx[i0]).total_seconds() / 86400
        cost = p.comision_por_lote / contract_size(pair) \
            + fill * rate_in * p.financiamiento_anual_pct / 100 * days / 365
        return (d * (exit_px - fill) * rate_out - cost) / (risk * rate_in)

    trades: List[Dict[str, Any]] = []
    orders = expired = 0
    free = 0  # primera vela en cuyo cierre ya no hay orden ni operación activa
    for s in signals:
        t, d, E, SL, TP = s["t"], s["d"], s["entry"], s["sl"], s["tp"]
        if t < free:
            continue  # ya hay una orden u operación activa en el instrumento
        orders += 1
        fi, i = None, t + 1
        while i < n and idx[i] < s["vence"]:
            if d * (E - ((l[i] if d > 0 else h[i]) + d * hs)) >= 0:
                fi = i
                break
            i += 1
        if fi is None:
            expired += i < n
            free = i - 1 if i < n and idx[i - 1] + pd.Timedelta(hours=1) >= s["vence"] else i
            continue
        risk = abs(E - SL)
        exit_px, xi, reason = _resolve(d, E, SL, TP, fi, o, h, l, c, hs, slip, n)
        opp = E - 2 * d * hs  # en el mismo momento, al precio contrario y con las mismas distancias
        opp_exit, oi, _ = _resolve(-d, opp, opp + d * risk, opp - d * abs(TP - E), fi, o, h, l, c, hs, slip, n)
        trades.append({"pair": pair, "side": "buy" if d > 0 else "sell", "signal_time": idx[t],
                       "entry_time": idx[fi], "exit_time": idx[xi], "entry_price": E, "stop_loss": SL,
                       "take_profit": TP, "exit_price": exit_px, "exit_reason": reason,
                       "tendencia_h4": s["tendencia_h4"], "a_favor": s["a_favor"],
                       "dias": (idx[xi] - idx[fi]).total_seconds() / 86400,
                       "r": net_r(d, E, exit_px, risk, fi, xi), "r_opposite": net_r(-d, opp, opp_exit, risk, fi, oi)})
        free = xi
    out = pd.DataFrame(trades, columns=COLUMNS)
    out.attrs = {"señales": len(signals), "ordenes": orders, "vencidas": int(expired)}
    return out


COLUMNS = ["pair", "side", "signal_time", "entry_time", "exit_time", "entry_price", "stop_loss", "take_profit",
           "exit_price", "exit_reason", "tendencia_h4", "a_favor", "dias", "r", "r_opposite"]
