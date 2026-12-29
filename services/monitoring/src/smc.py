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
from datetime import datetime
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from shared.smc_core import (  # noqa: F401  (se re-exportan: los usan signal_chart y los tests)
    IMPULSE_ATR, IMPULSE_MAX_BARS, BREAK_LOOKBACK, EQUAL_ATR, SWING, SWEEP_BARS, RANGE_BARS,
    NEAR_ATR, SHOW_ATR, atr_series, order_blocks, nearest_ob, ob_distance, swings,
    structure, fvg, zone, trend, liquidity)

TF_ORDER = ("D", "H4", "H1", "M15")
TF_NAMES = {"D": "Diario", "H4": "4 horas", "H1": "1 hora", "M15": "15 min"}
TF_SHORT = {"D": "diario", "H4": "4 h", "H1": "1 h", "M15": "15 min"}
OB_PER_SIDE = 3     # order blocks que se listan a cada lado del precio
OB_DRAW_PER_SIDE = 2  # los que se dibujan a cada lado (más los que contienen la entrada): más tapan el gráfico
TF_DE = {"D": "del diario", "H4": "de 4 horas", "H1": "de 1 hora", "M15": "de 15 min"}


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


def nearby_obs(an: Dict[str, Any], price: float, per_side: int = OB_PER_SIDE) -> List[Dict[str, Any]]:
    """
    Los OB vigentes de todas las temporalidades más cercanos al precio: los que lo contienen
    y hasta OB_PER_SIDE por encima y por debajo, de mayor a menor precio. Cada uno con su "tf".
    """
    obs = [{**ob, "tf": g} for g, t in an["tfs"].items() for ob in t["obs"]]
    inside = [ob for ob in obs if ob_distance(ob, price) == 0]
    above = sorted((ob for ob in obs if ob["bottom"] > price), key=lambda ob: ob["bottom"])[:per_side]
    below = sorted((ob for ob in obs if ob["top"] < price), key=lambda ob: -ob["top"])[:per_side]
    return sorted(inside + above + below, key=lambda ob: -(ob["top"] + ob["bottom"]))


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


def ob_lines(pair: str, an: Dict[str, Any], price: float) -> List[str]:
    """Lista de los order blocks vigentes más cercanos (los mismos que se marcan en el gráfico)."""
    from charts import digits, move_text

    dg = digits(pair)
    obs = nearby_obs(an, price)
    if not obs:
        return ["🧱 ORDER BLOCKS: ninguno vigente ahora en diario, 4 horas, 1 hora ni 15 min."]
    out = ["🧱 ORDER BLOCKS VIGENTES (los más cercanos, de arriba a abajo):"]
    for ob in obs:
        d = ob_distance(ob, price)
        where = "el precio está dentro" if d == 0 else f"{move_text(pair, d)} {'arriba' if ob['bottom'] > price else 'abajo'}"
        out.append(f"• {TF_NAMES[ob['tf']]} {ob['dir']} (zona de {'compra' if ob['dir'] == 'alcista' else 'venta'}): "
                   f"{_px(ob['bottom'], dg)}–{_px(ob['top'], dg)} · {'ya tocado' if ob['tocado'] else 'sin tocar'} · {where}")
    return out


def analysis_lines(pair: str, an: Dict[str, Any], entry: float, model_tf: str = "1 hora",
                   by_rules: bool = False) -> List[str]:
    """`by_rules`: la señal sale de las reglas del order block (práctica OB), no del modelo."""
    from charts import digits, move_text

    dg = digits(pair)
    buy = an["buy"]
    lines = ["", "📐 ANÁLISIS POR TEMPORALIDAD (contexto y medición; el modelo no lo usa para decidir):"]
    for g, t in an["tfs"].items():
        lines.append(tf_line(g, t, entry, pair, buy))
    lines += ob_lines(pair, an, entry)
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
    who = "Deciden las reglas del order block" if by_rules else "Decide el modelo"
    lines.append(f"🤖 {who} con velas de {model_tf} (ver POR QUÉ). Lo de arriba se guarda para medir "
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
