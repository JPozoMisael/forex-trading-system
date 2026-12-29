"""
Fibonacci en cada señal: retrocesos del último movimiento de la ventana del
gráfico, de 4 horas y del diario, y en qué parte de ese movimiento cae la
entrada. Es contexto para entrenar el ojo y se guarda en signal_context para
medir en la revisión del 2027-02-09 si las entradas en la zona 50–61.8 % salen
mejor. El modelo y la práctica OB NO lo usan para decidir: los setups de
Fibonacci se probaron y no tuvieron ventaja (BITACORA, nov. 2026).
"""

from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from charts import FIB_RATIOS, SURFACE, digits, fibonacci_levels

FIB_COLOR = "#b8860b"  # dorado oscuro: no se confunde con soportes, resistencias, OB ni liquidez
CONTEXT_BARS = {"H4": 90, "D": 90}
LABEL_ORDER = (0.618, 0.5, 0.0, 1.0, 0.382, 0.786, 0.236)  # prioridad de las etiquetas en el gráfico  # las mismas ventanas que el reporte diario

# Zonas del retroceso de la entrada: (clave para medir, texto)
ZONES = (
    (0.0, "extremo", "más allá del 0 % (pasó el extremo del movimiento)"),
    (0.382, "poco_profundo", "retroceso poco profundo (0–38.2 %)"),
    (0.5, "medio", "zona media (38.2–50 %)"),
    (0.618, "dorada", "zona clásica 50–61.8 %"),
    (1.0, "profundo", "retroceso profundo (61.8–100 %)"),
)
OUTSIDE = ("fuera", "fuera del movimiento (pasó el 100 %)")


def zone_of(ratio: float) -> Tuple[str, str]:
    for top, key, text in ZONES:
        if ratio < top or (key == "profundo" and ratio <= top):
            return key, text
    return OUTSIDE


def reading(df: Optional[pd.DataFrame], price: float, buy: bool) -> Optional[Dict[str, Any]]:
    """Fibonacci de `df` visto desde `price`: tendencia del movimiento, % de retroceso, zona y si va a favor."""
    if df is None or len(df) < 5:
        return None
    fib = fibonacci_levels(df)
    rng = fib["alto"] - fib["bajo"]
    if rng <= 0:
        return None
    up = fib["tendencia"] == "alcista"
    ratio = (fib["alto"] - price) / rng if up else (price - fib["bajo"]) / rng
    key, text = zone_of(ratio)
    near = min(fib["niveles"], key=lambda rl: abs(rl[1] - price))
    # A favor: comprar en el retroceso de una subida (o vender en el de una bajada), dentro del movimiento
    favor = (up == buy) and 0.0 <= ratio <= 1.0
    return {**fib, "ratio": ratio, "zona": key, "zona_texto": text, "cercano": near, "a_favor": favor}


def signal_readings(sig: Dict[str, Any], candles: Optional[pd.DataFrame], gran: str,
                    frames: Optional[Dict[str, pd.DataFrame]], bars: int) -> List[Tuple[str, Dict[str, Any]]]:
    """[(temporalidad, lectura)] de la del gráfico, 4 horas y diario (las que tengan velas)."""
    entry = sig.get("entry_price")
    if isinstance(entry, (int, float)):
        price = float(entry)
    elif candles is not None and not candles.empty:
        price = float(candles["close"].iloc[-1])
    else:
        return []
    buy = str(sig.get("direction", "")).lower() == "buy"
    out = []
    windows = [(gran.upper(), candles.tail(bars) if candles is not None else None)]
    for g, n in CONTEXT_BARS.items():
        if g != gran.upper():
            df = (frames or {}).get(g)
            windows.append((g, df.tail(n) if df is not None else None))
    for g, df in windows:
        r = reading(df, price, buy)
        if r:
            out.append((g, r))
    return out


def fib_lines(pair: str, readings: List[Tuple[str, Dict[str, Any]]], tf_names: Dict[str, str],
              limit: bool = False) -> List[str]:
    if not readings:
        return []
    dg = digits(pair)
    lines = ["", "🌀 FIBONACCI del último movimiento de cada ventana, medido desde la "
                 + ("ENTRADA de la orden limitada" if limit else "entrada")
                 + " (contexto; el modelo no lo usa para decidir):"]
    for g, r in readings:
        a, b = (r["bajo"], r["alto"]) if r["tendencia"] == "alcista" else (r["alto"], r["bajo"])
        move = f"{'subida' if r['tendencia'] == 'alcista' else 'bajada'} {a:.{dg}f} → {b:.{dg}f}"
        if r["zona"] in ("extremo", "fuera"):
            where = r["zona_texto"]
        else:
            nr, npx = r["cercano"]
            where = (f"en el {r['ratio'] * 100:.0f} % del retroceso · {r['zona_texto']} · nivel más cercano "
                     f"{nr * 100:.1f} % ({npx:.{dg}f})")
        side = " · a favor (retroceso dentro del movimiento)" if r["a_favor"] else (
            " · contra el movimiento" if 0.0 <= r["ratio"] <= 1.0 else "")
        lines.append(f"{tf_names.get(g, g)}: {move} · entrada {where}{side}")
    return lines


def fib_flags(readings: List[Tuple[str, Dict[str, Any]]]) -> Dict[str, Any]:
    """Lo que se guarda en signal_context.flags para medir en febrero."""
    flags: Dict[str, Any] = {}
    for g, r in readings:
        flags[f"fib_{g}_ratio"] = round(float(r["ratio"]), 3)
        flags[f"fib_{g}_zona"] = r["zona"]
        flags[f"fib_{g}_a_favor"] = bool(r["a_favor"])
    return flags


def draw_fib(ax, df: pd.DataFrame, r: Dict[str, Any], dg: int, x_end: float):
    """
    Retrocesos sobre el gráfico de la señal, desde el inicio del movimiento hasta
    la última vela: línea diagonal del movimiento, niveles punteados con su %, y
    la franja 50–61.8 % sombreada. Llamarla después de fijar el eje Y.
    """
    pos = {t: i for i, t in enumerate(df.index)}
    i_hi, i_lo = pos.get(r["alto_t"]), pos.get(r["bajo_t"])
    if i_hi is None or i_lo is None:
        return
    x0 = min(i_hi, i_lo)
    up = r["tendencia"] == "alcista"
    start, end = (i_lo, r["bajo"]), (i_hi, r["alto"])
    if not up:
        start, end = (i_hi, r["alto"]), (i_lo, r["bajo"])
    ax.plot([start[0], end[0]], [start[1], end[1]], color=FIB_COLOR, linewidth=1.0, linestyle=(0, (4, 3)),
            alpha=0.8, zorder=3)
    levels = dict(r["niveles"])
    lo, hi = sorted((levels[0.5], levels[0.618]))
    ax.add_patch(plt_rect(x0, lo, x_end - x0, hi - lo))
    for ratio in FIB_RATIOS:
        ax.hlines(levels[ratio], x0, x_end, color=FIB_COLOR, linewidth=0.7, linestyles=(0, (2, 3)), alpha=0.9,
                  zorder=2)
    # Etiquetas al final de las velas (a la izquierda están las de soportes y resistencias). Si dos
    # niveles quedan muy juntos se etiqueta el más importante: 61.8, 50, los extremos y luego el resto.
    lo_y, hi_y = ax.get_ylim()
    gap = (hi_y - lo_y) * 0.024
    placed: List[float] = []
    for ratio in LABEL_ORDER:
        price = levels[ratio]
        if any(abs(price - p) < gap for p in placed):
            continue
        placed.append(price)
        ax.annotate(f"Fib {ratio * 100:g} %", xy=(x_end, price), xytext=(3, 0), textcoords="offset points",
                    ha="left", va="center", fontsize=6.8, color=FIB_COLOR, fontweight="bold", zorder=8,
                    bbox=dict(boxstyle="round,pad=0.1", facecolor=SURFACE, edgecolor="none", alpha=0.75))


def plt_rect(x, y, w, h):
    import matplotlib.pyplot as plt

    return plt.Rectangle((x, y), w, h, facecolor=FIB_COLOR, alpha=0.10, edgecolor="none", zorder=1)
