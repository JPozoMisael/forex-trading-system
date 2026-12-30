"""
Correo de señal con gráfico explicado: pisos, techos, soportes y resistencias,
la anatomía de la última vela (cuerpo y mechas) y la operación (entrada, SL, TP).

Es una ayuda para aprender a leer el gráfico, NO lo que decide el modelo: el
modelo solo usa sus datos de las últimas velas (ver "POR QUÉ" del correo). Los
niveles se calculan con una regla simple y fija para que siempre se dibujen igual:

- Techo / piso de 24 h: máximo y mínimo de las últimas 24 velas.
- Resistencia / soporte: máximos y mínimos de giro (la vela más alta o más baja
  entre las PIVOT velas de cada lado) de las últimas LOOKBACK velas, agrupando
  los que están a menos de media vela típica (ATR). Cuantos más "toques", más
  gente mira ese precio.
- Temporalidades: tendencia en diario, 4 horas y la del gráfico con la regla del
  reporte (alcista si precio > EMA 50 > EMA 200, bajista al revés, si no mixta) y
  cuántas están a favor de la operación. También es solo contexto: el modelo no
  la usa (se probó en P16 y no mejoró; el filtro está pre-registrado en config.yaml,
  sección filtro_temporalidades).
- Análisis por temporalidad (smc.py): order blocks, liquidez, estructura (BOS/CHoCH), FVG y
  zona premium/descuento en diario, 4 horas, 1 hora y 15 min; reemplaza a la línea de
  tendencias, se dibuja en el gráfico y se guarda (signal_context) para medir.
"""
from datetime import datetime, timezone
from functools import lru_cache
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple

import matplotlib.pyplot as plt
import pandas as pd

from charts import (HEADER_ROOM, PAGE_BG, PAGE_MUTED, PAGE_RULE, PAGE_TEXT, DOWN, GRID, REFERENCE, SURFACE, TEXT_PRIMARY, TEXT_SECONDARY, TIMEFRAMES, UP, digits,
                    display_name, draw_candles, draw_emas, draw_position, fetch_recent, fit_ylim, instrument_band,
                    move_text,
                    new_figure, price_tag, style_axes, time_ticks, timeframe_summary, to_png)
from shared.config import settings
from shared.logger import get_logger
from shared.models import OB_PRACTICE_STRATEGY
from shared.targets import tp_levels
from shared.timefmt import zona

log = get_logger(__name__)

BARS = 72        # velas que se ven en el gráfico (3 días en H1)
LOOKBACK = 120   # velas donde se buscan soportes y resistencias
PIVOT = 3        # velas a cada lado para que un máximo/mínimo cuente como giro
ZONE_COLORS = {"resistencia": "#f23645", "soporte": "#2962ff"}
CONTEXT_TFS = ("D", "H4")  # temporalidades mayores que se leen además de la del gráfico
TF_NAMES = {**{g: n for g, (n, _) in TIMEFRAMES.items()}, "H1": "1 hora", "M5": "5 minutos"}


def atr(df: pd.DataFrame, period: int = 14) -> float:
    """Vela típica: promedio del rango verdadero de las últimas `period` velas."""
    prev = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    return float(tr.tail(period).mean())


def key_levels(df: pd.DataFrame, per_side: int = 2) -> Dict[str, Any]:
    """Techo y piso de 24 h y las `per_side` resistencias (arriba) y soportes (abajo) más cercanos."""
    close, a = float(df["close"].iloc[-1]), atr(df)
    last24 = df.tail(24)
    win = df.tail(LOOKBACK)
    highs, lows = win["high"].to_numpy(), win["low"].to_numpy()
    pivots: List[Tuple[float, str]] = []
    for i in range(PIVOT, len(win) - PIVOT):
        if highs[i] == highs[i - PIVOT:i + PIVOT + 1].max():
            pivots.append((float(highs[i]), "max"))
        if lows[i] == lows[i - PIVOT:i + PIVOT + 1].min():
            pivots.append((float(lows[i]), "min"))
    # Agrupar giros cercanos (menos de media vela típica) en un solo nivel
    zones: List[List[float]] = []
    for price, _ in sorted(pivots):
        if zones and price - zones[-1][0] <= a * 0.5:  # contra el primero: la zona no se estira sin fin
            zones[-1].append(price)
        else:
            zones.append([price])
    levels = [{"precio": sum(z) / len(z), "toques": len(z)} for z in zones]
    min_gap = a * 0.25  # un nivel pegado al precio no sirve de referencia
    def pick(candidates):
        """Los más cercanos al precio, separados al menos una vela típica entre sí (si no, se ven como uno)."""
        out = []
        for lv in candidates:
            if all(abs(lv["precio"] - o["precio"]) >= a for o in out):
                out.append(lv)
            if len(out) == per_side:
                break
        return out

    res = pick(sorted((lv for lv in levels if lv["precio"] > close + min_gap), key=lambda lv: lv["precio"]))
    sup = pick(sorted((lv for lv in levels if lv["precio"] < close - min_gap), key=lambda lv: -lv["precio"]))
    return {"cierre": close, "atr": a, "techo_24h": float(last24["high"].max()),
            "piso_24h": float(last24["low"].min()), "resistencias": res, "soportes": sup}


def candle_anatomy(row: pd.Series, a: float) -> Dict[str, Any]:
    """Cuerpo y mechas de una vela y lo que suelen significar."""
    o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
    body, upper, lower = abs(c - o), h - max(o, c), min(o, c) - l
    rng = (h - l) or 1e-12
    notes = []
    if body <= rng * 0.25:
        notes.append("cuerpo pequeño: compradores y vendedores quedaron casi empatados (indecisión)")
    if upper >= max(body, 1e-12) * 1.5 and upper >= rng * 0.35:
        notes.append("mecha superior larga: el precio subió pero los vendedores lo devolvieron hacia abajo (rechazo arriba)")
    if lower >= max(body, 1e-12) * 1.5 and lower >= rng * 0.35:
        notes.append("mecha inferior larga: el precio bajó pero los compradores lo devolvieron hacia arriba (rechazo abajo)")
    if body >= rng * 0.7 and rng >= a:
        notes.append(f"vela grande y casi sin mechas: un lado ({'compradores' if c >= o else 'vendedores'}) "
                     "dominó toda la hora")
    return {"alcista": c >= o, "cuerpo": body, "mecha_sup": upper, "mecha_inf": lower, "rango": h - l,
            "notas": notes or ["vela normal, sin una señal clara de rechazo"]}


def reference_lines(sig: Dict[str, Any], candles: Optional[pd.DataFrame]) -> List[str]:
    """
    De dónde se miden las distancias. En una orden limitada la entrada espera lejos del precio actual:
    se dice explícitamente para que "el precio está dentro" o "35 pips abajo" no se lean desde otro punto.
    """
    entry, pair = sig.get("entry_price"), sig.get("pair", "")
    if candles is None or candles.empty or not isinstance(entry, (int, float)):
        return []
    close = float(candles["close"].iloc[-1])
    dg = digits(pair)
    if str(sig.get("order_type") or "market").lower() != "limit" or abs(close - entry) < 1e-12:
        return []  # orden a mercado: la entrada es el precio actual, no hace falta aclararlo
    return ["", f"📏 Distancias medidas desde la ENTRADA de la orden limitada ({entry:.{dg}f}), no desde el precio "
                f"actual ({close:.{dg}f}, {move_text(pair, abs(close - entry))} "
                f"{'arriba' if close > entry else 'abajo'} de la entrada)."]


def level_lines(pair: str, sig: Dict[str, Any], lv: Dict[str, Any]) -> List[str]:
    """
    Los niveles en palabras, con la distancia a la ENTRADA (la misma referencia que el análisis por
    temporalidad; en una orden limitada la entrada puede estar lejos del precio actual) y si se cruzan
    en el camino al objetivo.
    """
    dg = digits(pair)
    entry = sig.get("entry_price")
    ref = float(entry) if isinstance(entry, (int, float)) else lv["cierre"]

    def dist(p):
        return f"{move_text(pair, abs(p - ref))} {'arriba' if p > ref else 'abajo'}"

    lines = [f"Techo de 24 h: {lv['techo_24h']:.{dg}f} ({dist(lv['techo_24h'])})",
             f"Piso de 24 h: {lv['piso_24h']:.{dg}f} ({dist(lv['piso_24h'])})"]
    for z in lv["resistencias"]:
        lines.append(f"Resistencia: {z['precio']:.{dg}f} ({z['toques']} toque(s), {dist(z['precio'])})")
    for z in lv["soportes"]:
        lines.append(f"Soporte: {z['precio']:.{dg}f} ({z['toques']} toque(s), {dist(z['precio'])})")
    tp, buy = sig.get("take_profit"), str(sig.get("direction", "")).lower() == "buy"
    if isinstance(tp, (int, float)):
        blocking = [z for z in (lv["resistencias"] if buy else lv["soportes"])
                    if (ref < z["precio"] < tp if buy else tp < z["precio"] < ref)]
        if blocking:
            z = blocking[0]
            lines.append(f"Ojo: antes del objetivo hay {'una resistencia' if buy else 'un soporte'} en "
                         f"{z['precio']:.{dg}f}; ahí el precio puede frenar o rebotar.")
        else:
            lines.append(f"Camino al objetivo: {'ninguna resistencia marcada' if buy else 'ningún soporte marcado'} "
                         "entre la entrada y el objetivo.")
    return lines


def timeframe_trends(pair: str, candles: Optional[pd.DataFrame], gran: str,
                     frames: Dict[str, pd.DataFrame]) -> List[Tuple[str, str]]:
    """
    (nombre, tendencia) del diario, 4 horas y la temporalidad del gráfico, de mayor a menor.
    Todas contra el mismo precio: el último cierre del gráfico (en el diario, la vela
    de hoy aún no cerró). Las que no tienen velas suficientes se omiten.
    """
    price = float(candles["close"].iloc[-1]) if candles is not None and len(candles) else None
    out: List[Tuple[str, str]] = []
    for g, df in [(g, frames.get(g)) for g in CONTEXT_TFS if g != gran.upper()] + [(gran.upper(), candles)]:
        if df is None or len(df) < 30:
            continue
        s = timeframe_summary(df, pair, min(len(df), TIMEFRAMES.get(g, (None, 90))[1]), price=price)
        out.append((TF_NAMES.get(g, g), s["tendencia"]))
    return out


def timeframe_lines(sig: Dict[str, Any], trends: List[Tuple[str, str]]) -> List[str]:
    """Las tendencias en palabras y cuántas están a favor de la operación."""
    if not trends:
        return []
    buy = str(sig.get("direction", "")).lower() == "buy"
    favor, contra = ("alcista", "bajista") if buy else ("bajista", "alcista")
    n_fav = sum(t == favor for _, t in trends)
    n_con = sum(t == contra for _, t in trends)
    n_mix = len(trends) - n_fav - n_con
    op = "la compra" if buy else "la venta"
    if n_fav == len(trends):
        resumen = f"Todas a favor de {op}."
    elif n_con == len(trends):
        resumen = f"Todas en contra de {op}: va contra la corriente."
    else:
        partes = [f"{n_fav} a favor", f"{n_con} en contra"] + ([f"{n_mix} mixta(s)"] if n_mix else [])
        resumen = f"De {len(trends)} temporalidades: " + ", ".join(partes) + f" de {op}."
    return (["", "TEMPORALIDADES (contexto; el modelo no las usa para decidir):",
             " · ".join(f"{name}: {t}" for name, t in trends), resumen,
             "Tendencia alcista = precio sobre EMA 50 y EMA 50 sobre EMA 200 (bajista al revés; si no, mixta)."])


def candle_lines(pair: str, an: Dict[str, Any]) -> List[str]:
    return [f"Última vela {'alcista (verde)' if an['alcista'] else 'bajista (roja)'}: "
            f"cuerpo {move_text(pair, an['cuerpo'])}, mecha superior {move_text(pair, an['mecha_sup'])}, "
            f"mecha inferior {move_text(pair, an['mecha_inf'])}."] + [f"  · {n}" for n in an["notas"]]


LIQ_COLOR = "#ba68c8"


def draw_smc(ax, an: Dict[str, Any], index: pd.DatetimeIndex, entry: float, lo: float, hi: float, dg: int) -> int:
    """
    Marca los order blocks vigentes de todas las temporalidades (rectángulos desde la vela que los
    formó) que caen entre los precios `lo` y `hi`, y la liquidez pendiente más cercana (líneas).
    Devuelve cuántos order blocks dibujó.
    """
    from smc import OB_DRAW_PER_SIDE, TF_SHORT, nearby_obs

    n = len(index)
    obs = [ob for ob in nearby_obs(an, entry, OB_DRAW_PER_SIDE) if ob["top"] >= lo and ob["bottom"] <= hi]
    gap, last_y = (hi - lo) * 0.036, float("inf")
    for ob in obs:  # de arriba a abajo: las etiquetas se separan para que no se tapen
        color = UP if ob["dir"] == "alcista" else DOWN
        x0 = max(int(index.searchsorted(ob["time"], side="right")) - 1, 0) - 0.5
        bottom, top = max(ob["bottom"], lo), min(ob["top"], hi)
        # Relleno y borde marcados: en la captura del celular un OB tenue no se distingue del fondo
        ax.add_patch(plt.Rectangle((x0, bottom), n - 0.5 - x0, top - bottom, facecolor=color, alpha=0.28,
                                   edgecolor="none", zorder=1))
        ax.add_patch(plt.Rectangle((x0, bottom), n - 0.5 - x0, top - bottom, facecolor="none",
                                   edgecolor=color, linewidth=1.6, zorder=2))
        y = last_y = min((top + bottom) / 2, last_y - gap)
        ax.annotate(f"OB {TF_SHORT[ob['tf']]} {ob['dir']}{'' if ob['tocado'] else ' · sin tocar'} "
                    f"{ob['bottom']:.{dg}f}–{ob['top']:.{dg}f}",
                    xy=(n * 0.42, y) if x0 < n * 0.33 else (min(x0 - 0.6, n - 12.5), y), ha="center" if x0 < n * 0.33 else "right", va="center", fontsize=7.2, color=color, fontweight="bold", zorder=9,
                    bbox=dict(boxstyle="round,pad=0.2", facecolor=SURFACE, edgecolor=color, linewidth=0.6, alpha=0.92))
    pending = [x for x in an["liquidez"] if x["estado"] == "pendiente"]
    up = min((x for x in pending if x["precio"] > entry), key=lambda x: x["precio"], default=None)
    down = max((x for x in pending if x["precio"] < entry), key=lambda x: x["precio"], default=None)
    for x in (up, down):
        if x is None:
            continue
        ax.hlines(x["precio"], -0.5, n - 0.5, color=LIQ_COLOR, linewidth=1.1, linestyles=(0, (1, 2)), zorder=2)
        ax.annotate(f"Liquidez: {x['nombre']} {x['precio']:.{dg}f}", xy=(n - 0.5, x["precio"]), xytext=(-2, 3),
                    textcoords="offset points", ha="right", va="bottom", fontsize=7, color=LIQ_COLOR, zorder=9,
                    annotation_clip=True)
    return len(obs)


def signal_analysis(sig: Dict[str, Any], candles: Optional[pd.DataFrame], gran: str,
                    frames: Dict[str, pd.DataFrame]) -> Optional[Dict[str, Any]]:
    """Análisis por temporalidad (smc.py) de la señal, o None si no hay velas o falla."""
    from smc import analyze

    if candles is None or len(candles) < 30:
        return None
    try:
        entry = sig.get("entry_price")
        price = float(entry) if isinstance(entry, (int, float)) else float(candles["close"].iloc[-1])
        return analyze({**frames, gran.upper(): candles}, price, str(sig.get("direction", "")).lower() == "buy")
    except Exception:
        log.exception("No se pudo hacer el análisis por temporalidad de la señal")
        return None


def plot_signal(pair: str, full: pd.DataFrame, sig: Dict[str, Any], lv: Dict[str, Any], gran: str,
                smc_an: Optional[Dict[str, Any]] = None, marks: Optional[List[Dict[str, Any]]] = None,
                fib: Optional[Dict[str, Any]] = None) -> bytes:
    df = full.tail(BARS)
    dg = digits(pair)
    buy = str(sig.get("direction", "")).lower() == "buy"
    entry = float(sig.get("entry_price") or lv["cierre"])
    sl, tp = sig.get("stop_loss"), sig.get("take_profit")
    n = len(df)
    future = 14  # espacio a la derecha para la operación y las etiquetas

    fig, ax = new_figure(size=(11, 6.6))
    # Techo y piso de 24 h: franja suave de las últimas 24 velas
    x24 = max(n - 24, 0) - 0.5
    for price, name in ((lv["techo_24h"], "Techo 24 h"), (lv["piso_24h"], "Piso 24 h")):
        ax.hlines(price, x24, n - 0.5, color=REFERENCE, linewidth=1.1, linestyles=(0, (6, 3)), zorder=2)
        ax.annotate(f"{name} {price:.{dg}f}", xy=(x24, price), xytext=(2, 3 if name.startswith("Techo") else -3),
                    textcoords="offset points", va="bottom" if name.startswith("Techo") else "top",
                    fontsize=7.5, color=TEXT_SECONDARY, zorder=9)
    # Soportes y resistencias: líneas a todo el ancho, más gruesas cuantos más toques
    for kind, zs in (("resistencia", lv["resistencias"]), ("soporte", lv["soportes"])):
        for z in zs:
            ax.axhline(z["precio"], color=ZONE_COLORS[kind], linewidth=0.8 + 0.4 * min(z["toques"], 4), alpha=0.75,
                       zorder=1)
            ax.annotate(f"{kind.capitalize()} {z['precio']:.{dg}f} · {z['toques']} toque(s)", xy=(0, z["precio"]),
                        xytext=(2, 3 if kind == "resistencia" else -3), textcoords="offset points",
                        va="bottom" if kind == "resistencia" else "top", fontsize=7.5,
                        color=ZONE_COLORS[kind], fontweight="bold", zorder=9,
                        bbox=dict(boxstyle="round,pad=0.15", facecolor=SURFACE, edgecolor="none", alpha=0.8))
    draw_candles(ax, df)
    draw_emas(ax, full, n)
    targets = tp_levels(entry, sl, tp)
    draw_position(ax, n - 0.5, n - 0.5 + future, pair, buy, entry,
                  float(sl) if isinstance(sl, (int, float)) else None,
                  float(tp) if isinstance(tp, (int, float)) else None,
                  tp_name=f"TP2 ({targets[1][1]:.1f}R, cierra)" if targets else "Objetivo (TP)", show_rr=not targets)
    for k in (0, 2) if targets else ():  # TP2 lo dibuja draw_position
        p, r = targets[k]
        ax.hlines(p, n - 0.5, n - 0.5 + future, color=UP, linewidth=1.3, linestyles=(0, (4, 2)), zorder=5)
        ax.annotate(f"TP{k + 1} {p:.{dg}f} · {r:.1f}R", xy=(n - 0.5 + future, p), xytext=(0, 3 if buy else -3),
                    textcoords="offset points", ha="right", va="bottom" if buy else "top", fontsize=7.5, color=UP,
                    fontweight="bold", zorder=9,
                    bbox=dict(boxstyle="round,pad=0.2", facecolor=SURFACE, edgecolor=UP, linewidth=0.6))

    extra = [entry, lv["techo_24h"], lv["piso_24h"]] + [z["precio"] for z in lv["resistencias"] + lv["soportes"]]
    extra += [float(v) for v in (sl, tp) if isinstance(v, (int, float))] + [p for p, _ in targets]
    extra += [m["precio"] for m in marks or []]
    fit_ylim(ax, df, extra, top_room=HEADER_ROOM)
    if fib:
        from fib_signal import draw_fib

        draw_fib(ax, df, fib, dg, n - 0.5)
    # Bid/Ask: dónde tienen que estar las velas (Bid) para que se active la entrada o salte el stop
    for m in marks or []:
        ax.hlines(m["precio"], n - 0.5, n - 0.5 + future, color=TEXT_SECONDARY, linewidth=1.0,
                  linestyles=(0, (1, 1.5)), zorder=6)
        ax.annotate(m["texto"].format(p=f"{m['precio']:.{dg}f}"), xy=(n - 0.5, m["precio"]), xytext=(-3, 0),
                    textcoords="offset points", ha="right", va="center", fontsize=7.5, color=TEXT_PRIMARY, zorder=9,
                    bbox=dict(boxstyle="round,pad=0.2", facecolor=SURFACE, edgecolor=TEXT_SECONDARY, linewidth=0.6))
    n_obs = draw_smc(ax, smc_an, df.index, entry, *ax.get_ylim(), dg) if smc_an else 0
    # Anatomía de la última vela: cuerpo y mechas señalados
    last = df.iloc[-1]
    o, h, l, c = (float(last[k]) for k in ("open", "high", "low", "close"))
    i = n - 1
    lo, hi = ax.get_ylim()
    gap = (hi - lo) * 0.032  # separación mínima entre etiquetas
    mid = (o + c) / 2
    for y, ty, text in ((h, max(h, mid + gap), "mecha superior"), (mid, mid, "cuerpo"), (l, min(l, mid - gap), "mecha inferior")):
        ax.annotate(text, xy=(i, y), xytext=(i - 4, ty), textcoords="data", ha="right", va="center", fontsize=7.5,
                    color=TEXT_PRIMARY, zorder=9, arrowprops=dict(arrowstyle="-|>", color=TEXT_SECONDARY, lw=0.8),
                    bbox=dict(boxstyle="round,pad=0.2", facecolor=SURFACE, edgecolor=GRID))
    ax.set_xlim(-1, n + future + 1)
    time_ticks(ax, df.index, gran)
    style_axes(ax)
    price_tag(ax, df, pair)
    instrument_band(fig, pair)
    kind = {"practica": " · práctica", "practica_ob": " · práctica OB (orden limitada)"}.get(
        sig.get("strategy_name") or "", "")
    tf = TF_NAMES.get(gran.upper(), gran)
    ax.set_title(f"{display_name(pair)} · velas de {tf} · señal de {'COMPRA' if buy else 'VENTA'}{kind}", loc="left",
                 fontsize=11.5, color=TEXT_PRIMARY, pad=10)
    fig.text(0.01, 0.01, f"Horas: {zona()}. Rojo: resistencias (techos donde el precio giró a la baja). Azul: "
             "soportes (pisos donde giró al alza). Gris: techo y piso de 24 h. Verde/rojo: hasta el TP2 "
             "(donde cierra el sistema) y hasta el stop." + ((" Rectángulos: order blocks vigentes (verde: compra; rojo: venta)." if n_obs else
                                " Sin order blocks vigentes en este rango de precios.")
                               + " Morado punteado: liquidez." if smc_an else "")
             + (" Dorado: Fibonacci del último movimiento (franja: 50–61.8 %)." if fib else ""), fontsize=7.2, color=TEXT_SECONDARY, wrap=True)
    fig.subplots_adjust(left=0.03, right=0.9, top=0.92, bottom=0.1)
    return to_png(fig)


def signal_ob(sig: Dict[str, Any], smc_an: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """
    El order block de la señal: el de la práctica OB (metadata) o, para el modelo, el OB a favor donde entra
    (smc_an["ob_favor"]). {dir, top, bottom, time, tf} o None.
    """
    meta = sig.get("metadata") or {}
    ob = meta.get("ob") if isinstance(meta, dict) else None
    if ob and all(k in ob for k in ("top", "bottom")):
        return {"dir": ob.get("dir", ""), "top": float(ob["top"]), "bottom": float(ob["bottom"]),
                "time": pd.Timestamp(ob["vela"]) if ob.get("vela") else None, "tf": "H1"}
    if smc_an and smc_an.get("ob_favor"):
        g, o = smc_an["ob_favor"]
        return {"dir": o["dir"], "top": float(o["top"]), "bottom": float(o["bottom"]), "time": o.get("time"), "tf": g}
    return None


def nearest_zones(lv: Dict[str, Any], entry: float) -> List[Tuple[str, Dict[str, Any]]]:
    """
    El nivel más cercano por encima de la entrada (se llama resistencia: frena las subidas) y el más cercano
    por debajo (soporte: frena las bajadas), vengan de la lista que vengan: un techo viejo que quedó por debajo
    del precio ya funciona como piso.
    """
    zones = lv["resistencias"] + lv["soportes"]
    above = min((z for z in zones if z["precio"] > entry), key=lambda z: z["precio"], default=None)
    below = max((z for z in zones if z["precio"] < entry), key=lambda z: z["precio"], default=None)
    return [x for x in (("resistencia", above), ("soporte", below)) if x[1]]


def plot_signal_clean(pair: str, full: pd.DataFrame, sig: Dict[str, Any], lv: Dict[str, Any], gran: str,
                      smc_an: Optional[Dict[str, Any]] = None, marks: Optional[List[Dict[str, Any]]] = None) -> bytes:
    """
    Gráfico LIMPIO de la señal (pedido del usuario el 2026-12-29: "solo quiero poder entender bien los gráficos"):
    velas, EMA, entrada / stop / TP1-TP3, dónde se activa con el Ask, el order block de la señal y la resistencia
    y el soporte más cercanos. Lo demás (Fibonacci, liquidez, todos los OB, anatomía de la vela) queda en el
    gráfico de estudio del correo (plot_signal).
    """
    from smc import TF_SHORT

    df = full.tail(BARS)
    dg = digits(pair)
    buy = str(sig.get("direction", "")).lower() == "buy"
    entry = float(sig.get("entry_price") or lv["cierre"])
    sl, tp = sig.get("stop_loss"), sig.get("take_profit")
    n = len(df)
    future = 14

    fig, ax = new_figure(size=(11, 6.6))
    zones = nearest_zones(lv, entry)
    for kind, z in zones:
        ax.axhline(z["precio"], color=ZONE_COLORS[kind], linewidth=1.2, alpha=0.7, zorder=1)
        ax.annotate(f"{kind.capitalize()} {z['precio']:.{dg}f}", xy=(0, z["precio"]),
                    xytext=(2, 3 if kind == "resistencia" else -3), textcoords="offset points",
                    va="bottom" if kind == "resistencia" else "top", fontsize=8, color=ZONE_COLORS[kind],
                    fontweight="bold", zorder=9,
                    bbox=dict(boxstyle="round,pad=0.15", facecolor=SURFACE, edgecolor="none", alpha=0.8))
    draw_candles(ax, df)
    draw_emas(ax, full, n)
    targets = tp_levels(entry, sl, tp)
    draw_position(ax, n - 0.5, n - 0.5 + future, pair, buy, entry,
                  float(sl) if isinstance(sl, (int, float)) else None,
                  float(tp) if isinstance(tp, (int, float)) else None,
                  tp_name=f"TP2 ({targets[1][1]:.1f}R, cierra)" if targets else "Objetivo (TP)", show_rr=not targets)
    for k in (0, 2) if targets else ():
        p, r = targets[k]
        ax.hlines(p, n - 0.5, n - 0.5 + future, color=UP, linewidth=1.3, linestyles=(0, (4, 2)), zorder=5)
        ax.annotate(f"TP{k + 1} {p:.{dg}f} · {r:.1f}R", xy=(n - 0.5 + future, p), xytext=(0, 3 if buy else -3),
                    textcoords="offset points", ha="right", va="bottom" if buy else "top", fontsize=8, color=UP,
                    fontweight="bold", zorder=9,
                    bbox=dict(boxstyle="round,pad=0.2", facecolor=SURFACE, edgecolor=UP, linewidth=0.6))
    ob = signal_ob(sig, smc_an)
    extra = [entry] + [z["precio"] for _, z in zones]
    extra += [float(v) for v in (sl, tp) if isinstance(v, (int, float))] + [p for p, _ in targets]
    extra += [m["precio"] for m in marks or []]
    if ob:
        extra += [ob["top"], ob["bottom"]]
    fit_ylim(ax, df, extra, top_room=HEADER_ROOM)
    if ob:
        color = UP if ob["dir"] == "alcista" else DOWN
        x0 = (max(int(df.index.searchsorted(ob["time"], side="right")) - 1, 0) if ob["time"] is not None else 0) - 0.5
        ax.add_patch(plt.Rectangle((x0, ob["bottom"]), n - 0.5 - x0, ob["top"] - ob["bottom"], facecolor=color,
                                   alpha=0.25, edgecolor=color, linewidth=1.6, zorder=1))
        ax.annotate(f"Order block {TF_SHORT.get(ob['tf'], ob['tf'])} {ob['dir']} (la zona de la señal)",
                    xy=(max(x0, 0) + 0.5, ob["top"] if buy else ob["bottom"]), xytext=(2, 4 if buy else -4),
                    textcoords="offset points", va="bottom" if buy else "top", fontsize=8, color=color,
                    fontweight="bold", zorder=9,
                    bbox=dict(boxstyle="round,pad=0.2", facecolor=SURFACE, edgecolor=color, linewidth=0.6, alpha=0.92))
    for m in marks or []:
        ax.hlines(m["precio"], n - 0.5, n - 0.5 + future, color=TEXT_SECONDARY, linewidth=1.0,
                  linestyles=(0, (1, 1.5)), zorder=6)
        ax.annotate(m["texto"].format(p=f"{m['precio']:.{dg}f}"), xy=(n - 0.5, m["precio"]), xytext=(-3, 0),
                    textcoords="offset points", ha="right", va="center", fontsize=8, color=TEXT_PRIMARY, zorder=9,
                    bbox=dict(boxstyle="round,pad=0.2", facecolor=SURFACE, edgecolor=TEXT_SECONDARY, linewidth=0.6))
    ax.set_xlim(-1, n + future + 1)
    time_ticks(ax, df.index, gran)
    style_axes(ax)
    price_tag(ax, df, pair)
    instrument_band(fig, pair)
    kind = {"practica": " · práctica", "practica_ob": " · práctica OB (orden limitada)"}.get(
        sig.get("strategy_name") or "", "")
    tf = TF_NAMES.get(gran.upper(), gran)
    ax.set_title(f"{display_name(pair)} · velas de {tf} · señal de {'COMPRA' if buy else 'VENTA'}{kind}", loc="left",
                 fontsize=11.5, color=TEXT_PRIMARY, pad=10)
    fig.text(0.01, 0.015, f"Horas: {zona()}. Verde: hasta el TP2 (donde cierra el sistema); rojo: hasta el stop. "
             "Rectángulo: el order block de la señal. Rojo/azul: resistencia y soporte más cercanos. "
             "El gráfico de estudio (Fibonacci, liquidez, todos los order blocks) va en el correo.",
             fontsize=7.6, color=TEXT_SECONDARY, wrap=True)
    fig.subplots_adjust(left=0.03, right=0.9, top=0.92, bottom=0.09)
    return to_png(fig)


GUIDE = [
    ("Vela", "cada vela es 1 hora. Verde: cerró más arriba de donde abrió (subió). Naranja: cerró más abajo (bajó)."),
    ("Cuerpo", "la parte gruesa: de la apertura al cierre. Cuerpo grande = un lado dominó la hora."),
    ("Mechas", "las líneas finas: hasta dónde llegó el precio y fue devuelto. Mecha larga arriba = rechazo de "
               "precios altos; mecha larga abajo = rechazo de precios bajos."),
    ("Resistencia (techo)", "precio donde antes el precio giró a la baja. Suele costar pasarlo; si lo rompe, "
                            "a veces se convierte en soporte."),
    ("Soporte (piso)", "precio donde antes el precio giró al alza. Si lo rompe, a veces se convierte en resistencia."),
    ("EMA 50 / 200", "promedios del precio. Por encima = tendencia alcista; por debajo = bajista."),
    ("Order block (rectángulo)", "la última vela de color contrario antes de un impulso fuerte que rompió el máximo o "
                                 "mínimo de las 20 velas anteriores. Verde = alcista (zona de compra), rojo = "
                                 "bajista (zona de venta). Deja de valer cuando una vela cierra al otro lado."),
    ("Liquidez (línea morada)", "máximos o mínimos iguales, el máximo/mínimo de ayer o de la sesión asiática: ahí "
                                "se acumulan stops. Barrido = el precio los cruza con la mecha y vuelve."),
    ("BOS / CHoCH", "ruptura de estructura: un cierre más allá del último giro. BOS confirma la dirección que traía; "
                    "CHoCH la cambia."),
    ("FVG", "hueco entre la mecha de una vela y la de dos velas después: el precio suele volver a llenarlo."),
]


def _guide_candle(ax, x, o, h, l, c, width=0.5):
    color = UP if c >= o else DOWN
    ax.vlines(x, l, h, color=color, linewidth=2.2, zorder=2)
    lo, hi = sorted((o, c))
    ax.add_patch(plt.Rectangle((x - width / 2, lo), width, max(hi - lo, 0.04), facecolor=color, edgecolor=color,
                               zorder=3))


def _note(ax, text, xy, xytext, ha="left"):
    ax.annotate(text, xy=xy, xytext=xytext, ha=ha, va="center", fontsize=8.5, color=TEXT_PRIMARY,
                arrowprops=dict(arrowstyle="-|>", color=TEXT_SECONDARY, lw=0.8))


def _clean(ax, title):
    ax.set_title(title, loc="left", fontsize=11, color=TEXT_PRIMARY, pad=8)
    ax.set_xticks([])
    ax.set_yticks([])
    for side in ax.spines.values():
        side.set_visible(False)


@lru_cache(maxsize=1)
def plot_guide() -> bytes:
    """Imagen fija de la guía: partes de una vela, velas de rechazo y soporte/resistencia."""
    fig, axes = new_figure(1, 3, size=(12, 4.6))
    # 1) Partes de una vela
    ax = axes[0]
    _guide_candle(ax, 1, o=2, h=5, l=0.6, c=4)
    _guide_candle(ax, 3.6, o=4, h=4.7, l=1, c=2)
    _note(ax, "máximo", (1, 5), (1.6, 5.3))
    _note(ax, "cierre", (1.25, 4), (1.9, 4.2))
    _note(ax, "cuerpo", (1.25, 3), (1.9, 3.1))
    _note(ax, "apertura", (1.25, 2), (1.9, 2.0))
    _note(ax, "mínimo", (1, 0.6), (1.6, 0.4))
    _note(ax, "mecha\nsuperior", (3.6, 4.35), (4.2, 5.2))
    _note(ax, "mecha\ninferior", (3.6, 1.5), (4.2, 0.8))
    ax.text(1, -0.6, "Verde: subió\n(cierre arriba\nde la apertura)", ha="center", fontsize=8, color=UP)
    ax.text(3.6, -0.6, "Naranja: bajó\n(cierre abajo\nde la apertura)", ha="center", fontsize=8, color=DOWN)
    ax.set_xlim(0, 5.4)
    ax.set_ylim(-1.5, 6)
    _clean(ax, "1. Partes de una vela")
    # 2) Velas que cuentan algo
    ax = axes[1]
    _guide_candle(ax, 0.9, o=3.6, h=4.0, l=0.6, c=3.9)
    _guide_candle(ax, 2.7, o=1.7, h=4.9, l=1.4, c=1.5)
    _guide_candle(ax, 4.5, o=2.75, h=4.2, l=1.3, c=2.8)
    _guide_candle(ax, 6.3, o=0.8, h=4.8, l=0.7, c=4.7)
    for x, title, body in ((0.9, "Rechazo\nabajo", "mecha inferior\nlarga: los\ncompradores\nempujaron\narriba"),
                           (2.7, "Rechazo\narriba", "mecha superior\nlarga: los\nvendedores\nempujaron\nabajo"),
                           (4.5, "Indecisión", "cuerpo\nmínimo:\nnadie ganó"),
                           (6.3, "Dominio", "cuerpo\ngrande sin\nmechas: un\nlado mandó")):
        ax.text(x, 5.2, title, ha="center", va="bottom", fontsize=8.5, fontweight="bold", color=TEXT_PRIMARY)
        ax.text(x, -0.2, body, ha="center", va="top", fontsize=7.5, color=TEXT_SECONDARY)
    ax.set_xlim(0, 7.2)
    ax.set_ylim(-2.6, 6)
    _clean(ax, "2. Velas que cuentan algo")
    # 3) Soporte y resistencia
    ax = axes[2]
    xs = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    ys = [1.5, 3.9, 2.2, 3.95, 1.6, 3.4, 1.55, 3.0, 4.8, 4.05, 5.3]
    ax.plot(xs, ys, color=TEXT_PRIMARY, linewidth=1.6)
    ax.axhline(4.0, color=ZONE_COLORS["resistencia"], linewidth=2)
    ax.axhline(1.5, color=ZONE_COLORS["soporte"], linewidth=2)
    for x in (1, 3):
        ax.scatter([x], [ys[x]], s=40, color=ZONE_COLORS["resistencia"], zorder=4)
    for x in (0, 4, 6):
        ax.scatter([x], [ys[x]], s=40, color=ZONE_COLORS["soporte"], zorder=4)
    ax.text(0.1, 4.15, "Resistencia (techo): aquí giró a la baja", fontsize=8, color=ZONE_COLORS["resistencia"],
            fontweight="bold")
    ax.text(0.1, 1.1, "Soporte (piso): aquí giró al alza", fontsize=8, color=ZONE_COLORS["soporte"],
            fontweight="bold")
    _note(ax, "rompe el techo", (7.6, 4.0), (5.2, 5.4), ha="right")
    _note(ax, "el techo viejo\nahora es piso", (9, 4.05), (9.6, 2.6), ha="center")
    ax.set_xlim(-0.3, 10.5)
    ax.set_ylim(0.6, 6)
    _clean(ax, "3. Soporte y resistencia")
    fig.subplots_adjust(left=0.02, right=0.98, top=0.88, bottom=0.04, wspace=0.12)
    return to_png(fig)


DETAIL_MARK = "━━━━━━━━ DETALLE ━━━━━━━━"  # separa la tarjeta corta del detalle (Telegram los manda aparte)


def card_lines(sig, ba, smc_an, candles, marks, public: bool = False) -> List[str]:
    """
    Tarjeta corta (signal_card.py) con la cuenta recomendada y el lote del usuario si tiene saldo configurado.
    `public`: para el canal de compañeros (channel.py): sin lote ni saldo, sin mencionar el correo y con el aviso
    de práctica.
    """
    from email_alerts import account_advice
    from shared.fx import lot_for_risk
    from signal_card import DETAIL_HINT, signal_card

    lot = None
    entry, sl = sig.get("entry_price"), sig.get("stop_loss")
    if not public and settings.my_balance_usd > 0 and all(isinstance(v, (int, float)) for v in (entry, sl)):
        lot = lot_for_risk(sig.get("pair", ""), settings.my_balance_usd, settings.my_risk_pct, float(entry), float(sl))
    lines = signal_card(sig, ba, smc_an, candles, marks, account_advice(sig)[0], lot)
    if public:
        from channel import DISCLAIMER

        return lines + ["", DISCLAIMER]
    return lines + ["", DETAIL_HINT]


def split_card(text: str) -> Tuple[str, Optional[str]]:
    """(tarjeta, detalle) del texto de la señal; sin separador, todo es tarjeta."""
    if DETAIL_MARK not in text:
        return text, None
    card, detail = text.split(DETAIL_MARK, 1)
    return card.strip(), "📚 DETALLE\n" + detail.strip()


HD_CAPTION = "🔍 Gráfico en 4K sin compresión: ábrelo para hacer zoom (la foto de arriba Telegram la comprime)."


def send_hd(telegram, png: bytes, filename: str, reply_to: Optional[int]) -> None:
    """El gráfico como ARCHIVO (sin la compresión de las fotos de Telegram). Si falla, se sigue."""
    send_doc = getattr(telegram, "send_document", None)
    if not send_doc:
        return
    try:
        send_doc(png, filename, HD_CAPTION, reply_to=reply_to)
    except Exception:
        log.exception("No se pudo enviar el gráfico en 4K por Telegram")


def build_signal_email(sig: Dict[str, Any], candles: Optional[pd.DataFrame], gran: str,
                       frames: Optional[Dict[str, pd.DataFrame]] = None,
                       smc_an: Optional[Dict[str, Any]] = None,
                       smc_lines: Optional[List[str]] = None,
                       live_spread: Optional[float] = None,
                       fib: Optional[List[Tuple[str, Dict[str, Any]]]] = None,
                       marks: Optional[Dict[str, Any]] = None) -> Tuple[str, str, str, Dict[str, bytes]]:
    """
    (asunto, html, texto, imágenes) del correo de señal. Sin velas: el texto de siempre sin gráfico.
    `frames`: velas de las temporalidades mayores (CONTEXT_TFS) para la línea de tendencias.
    `smc_an` / `smc_lines`: análisis por temporalidad (signal_analysis); si está, reemplaza a la
    línea de tendencias y se dibuja en el gráfico.
    `live_spread`: spread del último minuto en pips, para el bloque Bid/Ask (bidask.py).
    `fib`: lecturas de Fibonacci (fib_signal.signal_readings); sin ellas se calculan aquí.
    `marks`: alarmas de mercado o noticias vigentes (live_alerts.active_marks).
    """
    from bidask import bid_ask_lines, chart_marks, mt5_levels
    from email_alerts import signal_message

    subject, text = signal_message(sig)
    pair = sig.get("pair", "UNKNOWN")
    images: Dict[str, bytes] = {}
    extra: List[str] = []
    if marks:
        from live_alerts import mark_lines

        extra += mark_lines(marks)  # arriba: es lo primero que hay que ver
    ba = None
    try:
        ba = mt5_levels(sig, live_spread)
        extra += bid_ask_lines(ba)
    except Exception:
        log.exception("No se pudo armar el bloque Bid/Ask; se envía sin él")
    extra += reference_lines(sig, candles)
    if smc_lines:
        extra += smc_lines
    else:
        try:
            extra += timeframe_lines(sig, timeframe_trends(pair, candles, gran, frames or {}))
        except Exception:
            log.exception("No se pudieron leer las tendencias por temporalidad; se envía sin ellas")
    try:
        from fib_signal import fib_lines, signal_readings

        if fib is None:
            fib = signal_readings(sig, candles, gran, frames, BARS)
        extra += fib_lines(pair, fib, TF_NAMES, str(sig.get("order_type") or "").lower() == "limit")
    except Exception:
        log.exception("No se pudo leer el Fibonacci; se envía sin él")
        fib = []
    chart_fib = fib[0][1] if fib and fib[0][0] == gran.upper() else None
    if candles is not None and len(candles) >= 30:
        lv = key_levels(candles)
        an = candle_anatomy(candles.iloc[-1], lv["atr"])
        extra += (["", "GRÁFICO (ayuda para leerlo; el modelo no usa estos niveles):"]
                  + level_lines(pair, sig, lv) + candle_lines(pair, an))
        try:  # el limpio va a Telegram, al canal y arriba del correo
            images["senal"] = plot_signal_clean(pair, candles, sig, lv, gran, smc_an, chart_marks(ba))
        except Exception:
            log.exception("No se pudo dibujar el gráfico limpio de la señal")
        try:  # el de estudio (todo lo de antes) solo en el correo, con el detalle
            images["estudio"] = plot_signal(pair, candles, sig, lv, gran, smc_an, chart_marks(ba), chart_fib)
        except Exception:
            log.exception("No se pudo dibujar el gráfico de estudio de la señal")
        if "senal" not in images and "estudio" in images:
            images["senal"] = images.pop("estudio")
    try:
        images["guia"] = plot_guide()
    except Exception:
        log.exception("No se pudo dibujar la guía; se envía solo en texto")
    text_full = text + ("\n" + "\n".join(extra) if extra else "")
    try:
        text_full = "\n".join(card_lines(sig, ba, smc_an, candles, marks)) + "\n\n" + DETAIL_MARK + "\n" + text_full
    except Exception:
        log.exception("No se pudo armar la tarjeta corta de la señal; se envía solo el detalle")
    guide_html = "".join(f"<li><b>{escape(k)}:</b> {escape(v)}</li>" for k, v in GUIDE)
    img = ('<img src="cid:senal" alt="Gráfico de la señal" style="width:100%;max-width:900px">'
           if "senal" in images else "")
    guide_img = ('<img src="cid:guia" alt="Guía: partes de una vela, velas de rechazo, soporte y resistencia" '
                 'style="width:100%;max-width:900px">' if "guia" in images else "")
    # Correo: tarjeta + gráfico limpio arriba; detalle + gráfico de estudio abajo
    card_txt, detail_txt = split_card(text_full)
    study = ('<img src="cid:estudio" alt="Gráfico de estudio: Fibonacci, liquidez y order blocks" '
             'style="width:100%;max-width:900px">' if "estudio" in images else "")
    pre = '<pre style="font-family:Arial,sans-serif;white-space:pre-wrap;font-size:14px">{}</pre>'
    body = pre.format(escape(card_txt)) + "\n" + img
    if detail_txt:
        body += ('\n<h3 style="font-size:15px">Detalle y gráfico de estudio</h3>\n' + pre.format(escape(detail_txt))
                 + "\n" + study)
    else:
        body += "\n" + study
    html = f"""<html><body style="font-family:Arial,sans-serif;background:{PAGE_BG};color:{PAGE_TEXT}">
{body}
<h3 style="font-size:15px">Cómo leer el gráfico</h3>
{guide_img}
<ul style="font-size:13px;color:{PAGE_MUTED}">{guide_html}</ul>
<p style="font-size:12px;color:{PAGE_MUTED}">Las temporalidades, order blocks, liquidez, soportes, resistencias y
mechas son una ayuda para entrenar el ojo y se guardan para medir si ayudan: el modelo no los usa para decidir. Lo
que sí pesó está en "POR QUÉ".</p>
</body></html>"""
    return subject, html, text_full, images


def send_signal_report(email, sig: Dict[str, Any], now: Optional[datetime] = None,
                       fetch: Optional[Callable] = None, telegram=None, quote: Optional[Callable] = None,
                       channel=None) -> bool:
    """
    Señal con gráfico por correo y, si se pasa `telegram`, también por Telegram
    (el gráfico de la señal con la misma explicación; la guía de velas solo va
    por correo). Si algo falla, el aviso en texto de siempre. Un canal que falla
    no impide el otro. Devuelve si salió el correo.
    `quote(pair)` da el bid/ask actual; por defecto Dukascopy, salvo que se
    inyecten las velas (`fetch`, en tests): ahí sin spread actual.
    """
    want_email = email is not None and settings.enable_email_signals
    want_tg = telegram is not None and settings.enable_telegram_signals
    want_ch = channel is not None and settings.enable_telegram_signals
    if not (want_email or want_tg):
        return False
    now = now or datetime.now(timezone.utc)
    try:
        candles = None
        gran = settings.candle_granularity
        try:
            candles = fetch_recent(sig["pair"], gran, max(BARS, LOOKBACK), now, fetch=fetch)
        except Exception:
            log.exception("No se pudieron leer las velas para el gráfico de la señal")
        frames: Dict[str, pd.DataFrame] = {}
        for g in CONTEXT_TFS + ("M15",):
            if g == gran.upper():
                continue
            try:
                frames[g] = fetch_recent(sig["pair"], g, TIMEFRAMES[g][1], now, fetch=fetch)
            except Exception as e:
                log.warning(f"Señal: no se pudieron bajar velas {g} de {sig['pair']}: {e}")
        smc_an = signal_analysis(sig, candles, gran, frames)
        fib = None
        try:
            from fib_signal import fib_flags, signal_readings

            fib = signal_readings(sig, candles, gran, frames, BARS)
            if smc_an is not None:
                smc_an["flags"].update(fib_flags(fib))  # se guarda con el análisis para medir en febrero
        except Exception:
            log.exception("No se pudo leer el Fibonacci de la señal")
        # Alarmas en tiempo real vigentes para este instrumento (live_alerts.py): se avisan y se guardan
        marks = {}
        try:
            from live_alerts import active_marks, mark_flags

            marks = active_marks(getattr(telegram, "links", None), sig["pair"])
            if smc_an is not None:
                smc_an["flags"].update(mark_flags(marks))
        except Exception:
            log.exception("No se pudieron leer las alarmas activas de la señal")
        smc_lines = None
        if smc_an is not None:
            from smc import analysis_lines, save_context

            entry = smc_an["precio"]
            smc_lines = analysis_lines(sig["pair"], smc_an, entry, TF_NAMES.get(gran.upper(), gran),
                                       by_rules=sig.get("strategy_name") == OB_PRACTICE_STRATEGY)
            save_context(sig, smc_an, smc_lines)
        from bidask import live_spread_pips

        live = live_spread_pips(sig["pair"], quote) if (quote or fetch is None) else None
        subject, html, text, images = build_signal_email(sig, candles, gran, frames, smc_an, smc_lines, live, fib, marks)
    except Exception:
        log.exception("No se pudo armar el aviso de la señal; se envía el aviso en texto")
        for target in ([email] if want_email else []) + ([telegram] if want_tg else []):
            try:
                target.send_signal_alert(sig)
            except Exception:
                log.exception("No se pudo enviar el aviso en texto de la señal")
        return False
    # Telegram primero: es inmediato, y el correo puede tardar si hay que reintentarlo
    if want_tg:
        try:
            card, detail = split_card(text)
            if "senal" in images:
                telegram.send_photo(images["senal"], card)
            else:
                telegram.send_message(card, markdown=False)
            card_id = getattr(telegram, "last_message_id", None)
            if "senal" in images:
                send_hd(telegram, images["senal"], f"{sig.get('pair', 'senal')}_senal_4k.png", card_id)
            from msg_links import remember, signal_key

            remember(getattr(telegram, "links", None), signal_key(sig.get("pair"), sig.get("strategy_name"),
                                                                  sig.get("timestamp")), card_id)
            # Segundo mensaje, como respuesta a la tarjeta: el contexto corto (el detalle largo solo va al correo)
            try:
                from bidask import mt5_levels
                from signal_card import context_lines

                short = "\n".join(context_lines(sig, smc_an, mt5_levels(sig, live), fib))
            except Exception:
                log.exception("No se pudo armar el contexto corto; va el detalle completo")
                short = detail
            if short:
                send_long = getattr(telegram, "send_long", None)
                if send_long:
                    send_long(short, reply_to=card_id)
                else:
                    telegram.send_message(short, markdown=False, reply_to=card_id)
        except Exception:
            log.exception("No se pudo enviar la señal por Telegram")
    if want_ch:
        publish_to_channel(channel, sig, images, candles, smc_an, marks, live, fib)
    sent = False
    if want_email:
        try:
            sent = email.send_html(subject, html, text, images=images)
        except Exception:
            log.exception("No se pudo enviar el correo de la señal")
    return sent


def publish_to_channel(channel, sig, images, candles, smc_an, marks, live, fib) -> None:
    """La señal en el canal de compañeros: tarjeta sin datos personales, archivo 4K y contexto. Nunca lanza."""
    from bidask import mt5_levels
    from msg_links import remember, signal_key
    from signal_card import context_lines

    try:
        ba = mt5_levels(sig, live)
        card = "\n".join(card_lines(sig, ba, smc_an, candles, marks, public=True))
        if "senal" in images:
            ok = channel.send_photo(images["senal"], card)
        else:
            ok = channel.send_message(card, markdown=False)
        if not ok:
            log.error(f"La señal de {sig.get('pair')} NO se publicó en el canal (el motivo de Telegram está arriba)")
            return
        log.info(f"Señal de {sig.get('pair')} publicada en el canal de compañeros")
        card_id = getattr(channel, "last_message_id", None)
        remember(getattr(channel, "links", None),
                 signal_key(sig.get("pair"), sig.get("strategy_name"), sig.get("timestamp")), card_id)
        if "senal" in images:
            send_hd(channel, images["senal"], f"{sig.get('pair', 'senal')}_senal_4k.png", card_id)
        ctx = context_lines(sig, smc_an, ba, fib)
        ctx = [x for x in ctx if not x.startswith("📧")]  # los compañeros no reciben el correo
        if len(ctx) > 1:
            channel.send_message("\n".join(ctx), markdown=False, reply_to=card_id)
    except Exception:
        log.exception("No se pudo publicar la señal en el canal")
