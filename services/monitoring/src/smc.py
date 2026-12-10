"""
Análisis por temporalidad al estilo "smart money" (order blocks, liquidez y
estructura) para explicar cada señal. Es CONTEXTO y MEDICIÓN: el modelo no lo
usa para decidir. Cada señal guarda qué tenía a favor y en contra (tabla
signal_context) y el balance semanal compara cómo rinden unas y otras; así se
mide con datos propios si el order block ayuda antes de dejar que decida.

Definición fija (acordada con el usuario el 2026-12-10; cambiarla = otra medición):

- Order block (OB): la última vela de color contrario antes de un impulso de al
  menos IMPULSE_ATR ATR en IMPULSE_MAX_BARS velas o menos (todas del color del impulso), que cierra más allá del
  máximo (o mínimo) de las BREAK_LOOKBACK velas anteriores. Zona = rango de esa vela
  (máximo a mínimo). Deja de valer cuando una vela CIERRA al otro lado de la zona.
  "Sin tocar" = el precio no volvió a la zona después del impulso.
- Liquidez: máximos o mínimos iguales (2 o más giros a menos de EQUAL_ATR ATR), el
  máximo y mínimo del día anterior y de la sesión asiática (00:00-07:00 UTC).
  Barrido = una vela cruza el nivel con la mecha y cierra de vuelta.
- Estructura: un giro (máximo/mínimo con SWING velas a cada lado) que se rompe con
  un cierre. BOS si confirma la dirección que traía; CHoCH si la cambia.
- FVG: hueco entre la mecha de la vela 1 y la de la vela 3 (la 2 es el impulso).
- Zona premium / descuento: mitad alta / baja del rango de las últimas RANGE_BARS velas.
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
TF_ORDER = ("D", "H4", "H1", "M15")
TF_NAMES = {"D": "Diario", "H4": "4 horas", "H1": "1 hora", "M15": "15 min"}
TF_DE = {"D": "del diario", "H4": "de 4 horas", "H1": "de 1 hora", "M15": "de 15 min"}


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
                out.append({"dir": "alcista" if bull else "bajista", "top": float(top), "bottom": float(bottom),
                            "idx": i, "time": df.index[i], "tocado": touched})
    return out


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


# ------------------------------------------------------------------ análisis

def analyze_tf(df: pd.DataFrame, price: float) -> Dict[str, Any]:
    obs = order_blocks(df)
    return {"tendencia": trend(df, price), "estructura": structure(df), "atr": float(atr_series(df)[-1]),
            "ob_alcista": nearest_ob(obs, price, True), "ob_bajista": nearest_ob(obs, price, False),
            "fvg": fvg(df, price), "zona": zone(df, price), "obs": obs}


def analyze(frames: Dict[str, pd.DataFrame], price: float, buy: bool) -> Dict[str, Any]:
    """
    Análisis de todas las temporalidades disponibles (D, H4, H1, M15) para una operación
    al precio `price`. Devuelve por temporalidad, la liquidez (de 1 hora), lo que está a
    favor y en contra, y `flags` (lo que se guarda para medir).
    """
    tfs = {g: analyze_tf(frames[g], price) for g in TF_ORDER
           if frames.get(g) is not None and len(frames[g]) >= BREAK_LOOKBACK + 5}
    favor_dir, contra_dir = ("alcista", "bajista") if buy else ("bajista", "alcista")
    liq = liquidity(frames["H1"]) if "H1" in tfs else []
    favor: List[str] = []
    contra: List[str] = []
    flags: Dict[str, Any] = {}

    for g, t in tfs.items():
        flags[f"tend_{g}"] = t["tendencia"]
        if t["tendencia"] == favor_dir:
            favor.append(f"tendencia {TF_DE[g]}")
        elif t["tendencia"] == contra_dir:
            contra.append(f"tendencia {TF_DE[g]} {t['tendencia']}")
    for g in ("H1", "M15"):
        s = (tfs.get(g) or {}).get("estructura")
        if s:
            flags[f"estructura_{g}"] = s["dir"]
            (favor if s["dir"] == favor_dir else contra).append(f"{s['tipo']} {s['dir']} {TF_DE[g]}")

    ob_favor = ob_contra = None
    for g in ("H4", "H1"):
        t = tfs.get(g)
        if not t:
            continue
        mine, theirs = (t["ob_alcista"], t["ob_bajista"]) if buy else (t["ob_bajista"], t["ob_alcista"])
        if mine and ob_favor is None and ob_distance(mine, price) <= NEAR_ATR * t["atr"]:
            ob_favor = (g, mine)
            favor.append(f"entra en un OB {favor_dir} {TF_DE[g]}" + ("" if mine["tocado"] else " sin tocar"))
        if theirs and ob_contra is None and ob_distance(theirs, price) <= NEAR_ATR * t["atr"]:
            ob_contra = (g, theirs)
            contra.append(f"está sobre un OB {contra_dir} {TF_DE[g]}")
    flags["ob_favor"] = ob_favor is not None
    flags["ob_favor_sin_tocar"] = bool(ob_favor and not ob_favor[1]["tocado"])
    flags["ob_contra"] = ob_contra is not None

    # Barrido a favor: para comprar, se barrió liquidez de abajo (stops de los compradores) y volvió
    swept_favor = [x for x in liq if x["reciente"] and x["estado"] == "barrida" and x["lado"] == ("abajo" if buy else "arriba")]
    swept_contra = [x for x in liq if x["reciente"] and x["estado"] == "barrida" and x["lado"] == ("arriba" if buy else "abajo")]
    if swept_favor:
        favor.append(f"barrió {_the(swept_favor[0]['nombre'])} y regresó")
    if swept_contra:
        contra.append(f"barrió {_the(swept_contra[0]['nombre'])} (liquidez del otro lado)")
    flags["barrido_favor"], flags["barrido_contra"] = bool(swept_favor), bool(swept_contra)

    z = (tfs.get("H4") or tfs.get("H1") or {}).get("zona")
    if z:
        flags["zona"] = z
        if (buy and z == "descuento") or (not buy and z == "premium"):
            favor.append(_zone_text(z))
        else:
            contra.append(_zone_text(z))

    pending = [x for x in liq if x["estado"] == "pendiente"]
    target = (min([x for x in pending if x["lado"] == "arriba" and x["precio"] > price], key=lambda x: x["precio"], default=None)
              if buy else
              max([x for x in pending if x["lado"] == "abajo" and x["precio"] < price], key=lambda x: x["precio"], default=None))
    flags["a_favor"], flags["en_contra"] = len(favor), len(contra)
    return {"tfs": tfs, "liquidez": liq, "objetivo_liquidez": target, "favor": favor, "contra": contra,
            "ob_favor": ob_favor, "flags": flags, "buy": buy, "precio": price}


# ------------------------------------------------------------------ texto

def _the(nombre: str) -> str:
    return ("los " if nombre.split()[0].endswith("s") else "el ") + nombre


def _zone_text(z: str, short: bool = False) -> str:
    txt = "zona de descuento" if z == "descuento" else "zona premium"
    return txt if short else f"precio en {txt}"

def _px(v: float, dg: int) -> str:
    return f"{v:.{dg}f}"


def tf_line(g: str, t: Dict[str, Any], price: float, pair: str, buy: bool) -> str:
    from charts import digits, move_text

    dg = digits(pair)
    parts = [t["tendencia"]]
    s = t["estructura"]
    if s:
        parts.append(f"{s['tipo']} {s['dir']} en {_px(s['nivel'], dg)}")
    for key in (("ob_alcista", "ob_bajista") if buy else ("ob_bajista", "ob_alcista")):
        ob = t[key]
        if ob and ob_distance(ob, price) <= SHOW_ATR * t["atr"]:
            d = ob_distance(ob, price)
            where = "precio dentro" if d == 0 else f"a {move_text(pair, d)}"
            parts.append(f"OB {ob['dir']} {'tocado' if ob['tocado'] else 'sin tocar'} en "
                         f"{_px(ob['bottom'], dg)}–{_px(ob['top'], dg)} ({where})")
            break
    g_ = t["fvg"]
    if g_ and ob_distance(g_, price) <= SHOW_ATR * t["atr"]:
        parts.append(f"FVG {g_['dir']} sin llenar en {_px(g_['bottom'], dg)}–{_px(g_['top'], dg)}")
    if t["zona"]:
        parts.append(_zone_text(t["zona"], short=True))
    return f"{TF_NAMES[g]}: " + " · ".join(parts)


def analysis_lines(pair: str, an: Dict[str, Any], entry: float, model_tf: str = "1 hora") -> List[str]:
    from charts import digits, move_text

    dg = digits(pair)
    buy = an["buy"]
    lines = ["", "📐 ANÁLISIS POR TEMPORALIDAD (contexto y medición; el modelo no lo usa para decidir):"]
    for g, t in an["tfs"].items():
        lines.append(tf_line(g, t, entry, pair, buy))
    liq = [x for x in an["liquidez"] if x["estado"] == "pendiente"]
    up = sorted([x for x in liq if x["precio"] > entry], key=lambda x: x["precio"])[:2]
    down = sorted([x for x in liq if x["precio"] < entry], key=lambda x: -x["precio"])[:2]
    swept = [x for x in an["liquidez"] if x["reciente"] and x["estado"] == "barrida"]
    liq_parts = [f"{x['nombre']} en {_px(x['precio'], dg)} ({'arriba' if x['precio'] > entry else 'abajo'})"
                 for x in up + down]
    if liq_parts:
        lines.append("Liquidez pendiente: " + " · ".join(liq_parts))
    if swept:
        lines.append("Barridos recientes (1 hora): " + " · ".join(f"{x['nombre']} en {_px(x['precio'], dg)}"
                                                              for x in swept))
    if an.get("objetivo_liquidez"):
        x = an["objetivo_liquidez"]
        lines.append(f"Objetivo natural por liquidez: {x['nombre']} en {_px(x['precio'], dg)} "
                     f"(a {move_text(pair, abs(x['precio'] - entry))}).")
    where = ""
    if an.get("ob_favor"):
        g, ob = an["ob_favor"]
        where = f", dentro o junto al OB {ob['dir']} {TF_DE[g]} ({_px(ob['bottom'], dg)}–{_px(ob['top'], dg)})"
    lines.append(f"🎯 ENTRADA: {_px(entry, dg)}{where}.")
    lines.append("✅ A favor: " + (", ".join(an["favor"]) if an["favor"] else "nada claro"))
    lines.append("⚠️ En contra: " + (", ".join(an["contra"]) if an["contra"] else "nada claro"))
    lines.append(f"🤖 Decide el modelo con velas de {model_tf} (ver POR QUÉ). Lo de arriba se guarda para medir "
                 "si las operaciones con OB y liquidez a favor rinden más.")
    return lines


def storable(an: Dict[str, Any], lines: List[str]) -> Dict[str, Any]:
    """Lo que se guarda en signal_context.analisis: el texto y los niveles principales (sin DataFrames)."""
    def clean(v):
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if k != "obs"}
        if isinstance(v, (list, tuple)):
            return [clean(x) for x in v]
        if isinstance(v, (pd.Timestamp, datetime)):
            return v.isoformat()
        if isinstance(v, (np.floating, np.integer)):
            return v.item()
        if isinstance(v, np.bool_):
            return bool(v)
        return v

    return {"lineas": lines, "tfs": clean(an["tfs"]), "favor": an["favor"], "contra": an["contra"],
            "objetivo_liquidez": clean(an.get("objetivo_liquidez"))}


# ------------------------------------------------------------------ guardar / leer (tabla signal_context)

def save_context(sig: Dict[str, Any], an: Dict[str, Any], lines: List[str]) -> bool:
    """Guarda el análisis de la señal. Si la BD falla se avisa en el log y se sigue (es solo medición)."""
    import psycopg2
    from psycopg2.extras import Json

    from shared.config import settings
    from shared.logger import get_logger

    try:
        conn = psycopg2.connect(settings.postgres_dsn, connect_timeout=3)
        try:
            with conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO signal_context (pair, strategy_name, signal_ts, direction, entry_price, flags, analisis) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (pair, strategy_name, signal_ts) DO NOTHING",
                    (sig.get("pair"), sig.get("strategy_name") or "", sig.get("timestamp"),
                     str(sig.get("direction", "")).lower(), an.get("precio"), Json(an["flags"]),
                     Json(storable(an, lines))))
            return True
        finally:
            conn.close()
    except Exception as e:
        get_logger(__name__).warning(f"No se pudo guardar el análisis de la señal de {sig.get('pair')}: {e}")
        return False


def load_context(order: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """El análisis guardado de la señal que abrió `order` (fila de orders), o None."""
    if not order:
        return None
    meta = order.get("metadata") or {}
    if isinstance(meta, str):
        import json

        try:
            meta = json.loads(meta)
        except ValueError:
            return None
    ts = ((meta or {}).get("signal") or {}).get("timestamp")
    if not ts:
        return None
    import psycopg2
    import psycopg2.extras

    from shared.config import settings
    from shared.logger import get_logger

    try:
        conn = psycopg2.connect(settings.postgres_dsn, connect_timeout=3)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT flags, analisis FROM signal_context WHERE pair = %s AND strategy_name = %s "
                            "AND signal_ts = %s", (order.get("pair"), order.get("strategy_name") or "", ts))
                row = cur.fetchone()
                return dict(row) if row else None
        finally:
            conn.close()
    except Exception as e:
        get_logger(__name__).warning(f"No se pudo leer el análisis de entrada de la orden #{order.get('id')}: {e}")
        return None
