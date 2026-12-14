"""
Detección "smart money" sobre velas (order blocks, estructura, liquidez, FVG, zona y
tendencia), compartida por el monitoring (análisis de cada señal, services/monitoring/
src/smc.py) y el strategy-engine (práctica OB con órdenes limitadas). Funciones puras
sobre un DataFrame con open/high/low/close e índice de fechas en UTC.

La definición (fija, acordada con el usuario el 2026-12-10) está en el docstring de
services/monitoring/src/smc.py. Cambiarla = otra medición.
"""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

IMPULSE_ATR = 2.0
IMPULSE_MAX_BARS = 3
BREAK_LOOKBACK = 20
EQUAL_ATR = 0.1
SWING = 2
SWEEP_BARS = 6      # velas recientes (de 1 hora) en las que se buscan barridos
RANGE_BARS = 50
NEAR_ATR = 0.5      # "en el OB": dentro de la zona o a menos de media vela típica
SHOW_ATR = 3.0      # en el texto solo se mencionan OB y FVG a menos de 3 velas típicas del precio


def atr_series(df: pd.DataFrame, period: int = 14) -> np.ndarray:
    prev = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    return tr.rolling(period, min_periods=1).mean().to_numpy()


def _arrays(df: pd.DataFrame):
    return (df["open"].to_numpy(float), df["high"].to_numpy(float), df["low"].to_numpy(float),
            df["close"].to_numpy(float))


# ------------------------------------------------------------------ order blocks

def order_blocks(df: pd.DataFrame) -> List[Dict[str, Any]]:
    """OB vigentes (no invalidados), del más viejo al más nuevo."""
    o, h, l, c = _arrays(df)
    a = atr_series(df)
    n = len(df)
    out = []
    for i in range(BREAK_LOOKBACK, n - 1):
        prior_hi, prior_lo = h[i - BREAK_LOOKBACK:i].max(), l[i - BREAK_LOOKBACK:i].min()
        for bull in (True, False):
            # La vela OB es de color contrario y la siguiente ya va a favor del impulso (es la ÚLTIMA contraria)
            if bull and not (c[i] < o[i] and c[i + 1] > o[i + 1]):
                continue
            if not bull and not (c[i] > o[i] and c[i + 1] < o[i + 1]):
                continue
            end = None
            for m in range(1, IMPULSE_MAX_BARS + 1):
                if i + m >= n:
                    break
                # Impulso limpio: todas sus velas van en la dirección del impulso
                if (bull and c[i + m] <= o[i + m]) or (not bull and c[i + m] >= o[i + m]):
                    break
                move = c[i + m] - c[i] if bull else c[i] - c[i + m]
                broke = c[i + m] > prior_hi if bull else c[i + m] < prior_lo
                if move >= IMPULSE_ATR * a[i] and broke:
                    end = i + m
                    break
            if end is None:
                continue
            top, bottom = h[i], l[i]
            valid, touched = True, False
            for k in range(end + 1, n):
                if (bull and c[k] < bottom) or (not bull and c[k] > top):
                    valid = False
                    break
                if (bull and l[k] <= top) or (not bull and h[k] >= bottom):
                    touched = True
            if valid:
                out.append({"dir": "alcista" if bull else "bajista", "top": float(top), "bottom": float(bottom), "fin": end,
                            "idx": i, "time": df.index[i], "tocado": touched})
    return out


def impulse_gap(highs, lows, bull: bool, impulse: int) -> Optional[bool]:
    """
    ¿El impulso del OB dejó un hueco (FVG)? `highs` y `lows` empiezan en la vela OB; `impulse` =
    velas del impulso. Hay hueco si la mecha de una vela no toca la de dos velas antes, entre la
    vela OB y la siguiente al fin del impulso. None = aún falta esa última vela para saberlo.
    Solo se mide (fijado el 2026-12-14, antes de ver resultados): no filtra entradas.
    """
    need = impulse + 2
    h, l = list(highs)[:need], list(lows)[:need]
    if any((l[k + 2] > h[k]) if bull else (h[k + 2] < l[k]) for k in range(len(h) - 2)):
        return True
    return False if len(h) == need else None


def nearest_ob(obs: List[Dict[str, Any]], price: float, bull: bool) -> Optional[Dict[str, Any]]:
    """El OB alcista más cercano por debajo (o con el precio dentro); el bajista, por encima."""
    cands = [ob for ob in obs if ob["dir"] == ("alcista" if bull else "bajista")
             and (ob["bottom"] <= price if bull else ob["top"] >= price)]
    if not cands:
        return None
    return min(cands, key=lambda ob: max(0.0, price - ob["top"]) if bull else max(0.0, ob["bottom"] - price))


def ob_distance(ob: Dict[str, Any], price: float) -> float:
    """0 si el precio está dentro de la zona; si no, la distancia al borde más cercano."""
    if ob["bottom"] <= price <= ob["top"]:
        return 0.0
    return min(abs(price - ob["top"]), abs(price - ob["bottom"]))


# ------------------------------------------------------------------ estructura

def swings(df: pd.DataFrame, k: int = SWING):
    _, h, l, _ = _arrays(df)
    highs, lows = [], []
    for i in range(k, len(df) - k):
        if h[i] == h[i - k:i + k + 1].max():
            highs.append(i)
        if l[i] == l[i - k:i + k + 1].min():
            lows.append(i)
    return highs, lows


def structure(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """Última ruptura de estructura: {"tipo": BOS|CHoCH, "dir", "nivel", "idx", "time"} o None."""
    _, h, l, c = _arrays(df)
    highs, lows = swings(df)
    hi_i = lo_i = None
    broken_hi = broken_lo = True
    trend, last = None, None
    hs, ls = list(highs), list(lows)
    for j in range(len(df)):
        # giros confirmados hasta la vela j (necesitan SWING velas después)
        while hs and hs[0] + SWING <= j:
            hi_i, broken_hi = hs.pop(0), False
        while ls and ls[0] + SWING <= j:
            lo_i, broken_lo = ls.pop(0), False
        if hi_i is not None and not broken_hi and c[j] > h[hi_i]:
            broken_hi = True
            last = {"tipo": "BOS" if trend in (None, "alcista") else "CHoCH", "dir": "alcista",
                    "nivel": float(h[hi_i]), "idx": j, "time": df.index[j]}
            trend = "alcista"
        if lo_i is not None and not broken_lo and c[j] < l[lo_i]:
            broken_lo = True
            last = {"tipo": "BOS" if trend in (None, "bajista") else "CHoCH", "dir": "bajista",
                    "nivel": float(l[lo_i]), "idx": j, "time": df.index[j]}
            trend = "bajista"
    return last


def fvg(df: pd.DataFrame, price: float, lookback: int = RANGE_BARS) -> Optional[Dict[str, Any]]:
    """El FVG sin llenar más cercano al precio entre las últimas `lookback` velas."""
    _, h, l, _ = _arrays(df)
    n = len(df)
    found = []
    for i in range(max(2, n - lookback), n):
        if l[i] > h[i - 2]:  # hueco alcista
            bottom, top = h[i - 2], l[i]
            if i + 1 >= n or l[i + 1:].min() > bottom:
                found.append({"dir": "alcista", "top": float(top), "bottom": float(bottom), "idx": i - 1})
        if h[i] < l[i - 2]:  # hueco bajista
            bottom, top = h[i], l[i - 2]
            if i + 1 >= n or h[i + 1:].max() < top:
                found.append({"dir": "bajista", "top": float(top), "bottom": float(bottom), "idx": i - 1})
    if not found:
        return None
    return min(found, key=lambda g: ob_distance(g, price))


def zone(df: pd.DataFrame, price: float) -> Optional[str]:
    win = df.tail(RANGE_BARS)
    hi, lo = float(win["high"].max()), float(win["low"].min())
    if hi <= lo:
        return None
    return "premium" if (price - lo) / (hi - lo) > 0.5 else "descuento"


def trend(df: pd.DataFrame, price: float) -> str:
    """La regla del reporte: alcista si precio > EMA 50 > EMA 200; bajista al revés; si no, mixta."""
    e50 = float(df["close"].ewm(span=50, adjust=False).mean().iloc[-1])
    e200 = float(df["close"].ewm(span=200, adjust=False).mean().iloc[-1])
    if price > e50 > e200:
        return "alcista"
    if price < e50 < e200:
        return "bajista"
    return "mixta"


# ------------------------------------------------------------------ liquidez

def liquidity(df: pd.DataFrame, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """
    Niveles de liquidez en `df` (velas de 1 hora): {"nombre", "precio", "lado": arriba|abajo,
    "estado": pendiente|barrida, "reciente": barrida en las últimas SWEEP_BARS velas}.
    """
    _, h, l, c = _arrays(df)
    a = atr_series(df)
    n = len(df)
    levels: List[Dict[str, Any]] = []

    def add(nombre: str, precio: float, above: bool, after: int):
        state, when = "pendiente", None
        for k in range(after + 1, n):
            if above and h[k] > precio:
                state, when = ("rota" if c[k] > precio else "barrida"), k
                break
            if not above and l[k] < precio:
                state, when = ("rota" if c[k] < precio else "barrida"), k
                break
        if state == "rota":
            return
        if any(x["lado"] == ("arriba" if above else "abajo") and abs(x["precio"] - precio) <= EQUAL_ATR * a[-1]
               for x in levels):
            return  # el mismo nivel con otro nombre (p. ej. mínimos iguales = mínimo de Asia)
        levels.append({"nombre": nombre, "precio": float(precio), "lado": "arriba" if above else "abajo",
                       "estado": state, "reciente": when is not None and when >= n - SWEEP_BARS})

    highs, lows = swings(df)
    for idxs, arr, above, name in ((highs, h, True, "máximos iguales"), (lows, l, False, "mínimos iguales")):
        used = set()
        for p in range(len(idxs)):
            if idxs[p] in used:
                continue
            group = [q for q in idxs[p:] if abs(arr[q] - arr[idxs[p]]) <= EQUAL_ATR * a[idxs[p]]]
            if len(group) >= 2:
                used.update(group)
                lvl = max(arr[q] for q in group) if above else min(arr[q] for q in group)
                add(name, lvl, above, max(group))

    if n and isinstance(df.index, pd.DatetimeIndex):
        last_day = df.index[-1].normalize()
        prev = df[(df.index >= last_day - timedelta(days=1)) & (df.index < last_day)]
        # Si ayer fue fin de semana, el último día con velas
        if prev.empty:
            older = df[df.index < last_day]
            if not older.empty:
                d0 = older.index[-1].normalize()
                prev = older[older.index >= d0]
        if not prev.empty:
            after = df.index.get_indexer([prev.index[-1]])[0]
            add("máximo de ayer", float(prev["high"].max()), True, after)
            add("mínimo de ayer", float(prev["low"].min()), False, after)
        asia = df[(df.index >= last_day) & (df.index < last_day + timedelta(hours=7))]
        if len(asia) >= 7:
            after = df.index.get_indexer([asia.index[-1]])[0]
            add("máximo de Asia", float(asia["high"].max()), True, after)
            add("mínimo de Asia", float(asia["low"].min()), False, after)
    return levels
