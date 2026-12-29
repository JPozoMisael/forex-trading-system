"""
Gráficos detallados de una operación cerrada, para aprender a leerla (pedido del usuario 2026-12-28):

1. Recorrido: el punto más a favor y el más en contra mientras estuvo abierta, TP1/TP2/TP3 y cuánto faltó.
2. Análisis SMC al entrar, dibujado: order blocks, liquidez pendiente, última ruptura de estructura
   (BOS/CHoCH) y FVG. Se recalcula con las velas cerradas ANTES de la entrada (nada del futuro), con la
   misma definición de smc.py que la señal.
3. Notas numeradas sobre el gráfico (1, 2, 3…) con su explicación debajo: por qué entró, hasta dónde
   llegó, qué había en el camino, qué liquidez barrió y qué pasó después de cerrar.
4. Imagen aparte con 4 temporalidades (diario, 4 h, 1 h, 15 min) y la operación marcada en cada una.

Todo es ayuda visual: el modelo decide solo con velas de 1 hora. Si algo de esto falla, el aviso sale
con el gráfico simple de siempre (trade_report.py).
"""
import textwrap
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

import matplotlib.pyplot as plt
import pandas as pd

from charts import (DOWN, GRID, REFERENCE, SURFACE, TEXT_PRIMARY, TEXT_SECONDARY, UP, bar_index, display_name,
                    digits, draw_candles, draw_emas, fetch_recent, fit_ylim, instrument_band, move_text, new_figure,
                    style_axes, time_ticks, to_png)
from shared.config import GRANULARITY_MINUTES
from shared.dukascopy import only_closed
from shared.logger import get_logger
from shared.models import OB_PRACTICE_STRATEGY, PRACTICE_STRATEGY
from shared.targets import tp_levels
from shared.timefmt import fmt_local, zona

log = get_logger(__name__)

LIQ_COLOR = "#8e44ad"
STRUCT_COLOR = "#2a78d6"
NOTE_COLOR = "#34495e"
# Temporalidades del análisis y de la imagen de 4 paneles: velas que se muestran en cada panel
TF_PANELS = {"D": ("Diario", 60), "H4": ("4 horas", 60), "H1": ("1 hora", 72), "M15": ("15 minutos", 80)}
TF_SHORT = {"D": "diario", "H4": "4 h", "H1": "1 h", "M15": "15 min"}
FETCH_BARS = 140  # velas por temporalidad (+ calentamiento de la EMA 200) para analizar y dibujar


# ------------------------------------------------------------------ datos

def fetch_frames(pair: str, end: datetime, fetch: Optional[Callable] = None) -> Dict[str, pd.DataFrame]:
    """Velas cerradas de cada temporalidad hasta `end`. Una que falla se omite."""
    frames = {}
    for g in TF_PANELS:
        try:
            df = fetch_recent(pair, g, FETCH_BARS, end, fetch=fetch)
            if not df.empty:
                frames[g] = df
        except Exception as e:
            log.warning(f"Operación: no se pudieron bajar velas {g} de {pair}: {e}")
    return frames


def entry_analysis(frames: Dict[str, pd.DataFrame], opened_at: datetime, entry: float,
                   buy: bool) -> Optional[Dict[str, Any]]:
    """Análisis SMC con las velas que ya habían cerrado al entrar (sin mirar el futuro)."""
    from smc import analyze

    before = {g: only_closed(df, g, opened_at) for g, df in frames.items()}
    if "H1" not in before or len(before["H1"]) < 30:
        return None
    try:
        return analyze(before, entry, buy)
    except Exception:
        log.exception("No se pudo recalcular el análisis de entrada de la operación")
        return None


def trade_path(t: Dict[str, Any], candles: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """
    Recorrido mientras estuvo abierta: punto más a favor y más en contra (precio, vela, pips, R),
    qué TP tocó y qué pasó en las velas después del cierre.
    """
    idx = candles.index
    i_in, i_out = bar_index(idx, t["opened_at"]), bar_index(idx, t["closed_at"])
    if i_in is None:
        return None
    i_out = len(idx) - 1 if i_out is None else i_out
    buy, entry, sl = t["direction"] == "buy", t["entry_price"], t.get("stop_loss")
    win = candles.iloc[i_in:i_out + 1]
    sign = 1 if buy else -1
    fav_col, adv_col = ("high", "low") if buy else ("low", "high")
    i_fav = i_in + int((win[fav_col] * sign).to_numpy().argmax())
    i_adv = i_in + int((win[adv_col] * sign).to_numpy().argmin())
    fav, adv = float(candles[fav_col].iloc[i_fav]), float(candles[adv_col].iloc[i_adv])
    risk = abs(entry - sl) if sl is not None and sl != entry else None
    out = {"i_in": i_in, "i_out": i_out, "i_fav": i_fav, "i_adv": i_adv, "fav": fav, "adv": adv,
           "fav_move": (fav - entry) * sign, "adv_move": (adv - entry) * sign,
           "fav_r": (fav - entry) * sign / risk if risk else None,
           "adv_r": (adv - entry) * sign / risk if risk else None, "tps": [], "despues": None}
    for k, (p, r) in enumerate(tp_levels(entry, sl, t.get("take_profit")), 1):
        out["tps"].append({"n": k, "precio": p, "r": r, "tocado": (fav - p) * sign >= 0, "falta": (p - fav) * sign})
    after = candles.iloc[i_out + 1:]
    if len(after) and t.get("exit_price") is not None:
        a_fav = float((after[fav_col] * sign).max() * sign)
        a_adv = float((after[adv_col] * sign).min() * sign)
        out["despues"] = {"velas": len(after), "fav": a_fav, "adv": a_adv,
                          "fav_move": (a_fav - entry) * sign, "adv_move": (a_adv - entry) * sign}
    return out


# ------------------------------------------------------------------ notas (texto)

def _who(t: Dict[str, Any]) -> str:
    conf = t.get("confidence")
    conf_txt = f" con {conf * 100:.0f} % de confianza" if isinstance(conf, (int, float)) else ""
    if t.get("strategy") == PRACTICE_STRATEGY:
        return f"práctica del reporte (la mejor del momento{conf_txt}, sin llegar al umbral del modelo)"
    if t.get("strategy") == OB_PRACTICE_STRATEGY:
        return "práctica OB: orden limitada en el borde de un order block"
    return f"señal del modelo{conf_txt}"


def obstacles(an: Dict[str, Any], t: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Lo que había entre la entrada y el TP2 en contra de la operación: liquidez pendiente y OB contrarios."""
    from smc import nearby_obs

    buy, entry, tp = t["direction"] == "buy", t["entry_price"], t.get("take_profit")
    if tp is None:
        return []
    lo, hi = sorted((entry, tp))
    found = [{"tipo": "liquidez", "nombre": x["nombre"], "precio": x["precio"]}
             for x in an.get("liquidez", []) if x["estado"] == "pendiente" and lo < x["precio"] < hi]
    contra = "bajista" if buy else "alcista"
    for ob in nearby_obs(an, entry):
        edge = ob["bottom"] if buy else ob["top"]
        if ob["dir"] == contra and lo < edge < hi:
            found.append({"tipo": "ob", "nombre": f"OB {TF_SHORT.get(ob['tf'], ob['tf'])} {ob['dir']}",
                          "precio": edge, "ob": ob})
    return sorted(found, key=lambda x: abs(x["precio"] - entry))


def swept_during(an: Dict[str, Any], t: Dict[str, Any], path: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Liquidez pendiente al entrar que el precio cruzó mientras la operación estuvo abierta."""
    lo, hi = sorted((path["fav"], path["adv"]))
    return [x for x in an.get("liquidez", []) if x["estado"] == "pendiente" and lo <= x["precio"] <= hi]


def build_notes(t: Dict[str, Any], path: Optional[Dict[str, Any]],
                an: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Notas numeradas: {"n", "texto", "x", "y"} (x, y = dónde va el número en el gráfico; None = solo texto).
    """
    pair, buy, entry = t["pair"], t["direction"] == "buy", t["entry_price"]
    side = "COMPRA" if buy else "VENTA"
    notes: List[Dict[str, Any]] = []

    def add(texto, x=None, y=None):
        notes.append({"n": len(notes) + 1, "texto": texto, "x": x, "y": y})

    why = f"Entrada: {side} a {entry:.{digits(pair)}f} ({fmt_local(t['opened_at'])}), {_who(t)}."
    if an:
        if an.get("favor"):
            why += " A favor: " + ", ".join(an["favor"]) + "."
        if an.get("contra"):
            why += " En contra: " + ", ".join(an["contra"]) + "."
    add(why, path["i_in"] if path else None, entry)

    if path:
        tps = path["tps"]
        fav = f"Lo más a favor: {move_text(pair, path['fav_move'], signed=True)}"
        if path["fav_r"] is not None:
            fav += f" ({path['fav_r']:.1f}R)"
        fav += f" el {_when(candle_time(t, path['i_fav']))}."
        if tps:
            hit = [tp for tp in tps if tp["tocado"]]
            miss = next((tp for tp in tps if not tp["tocado"]), None)
            if hit:
                fav += " Tocó " + ", ".join(f"TP{tp['n']}" for tp in hit) + "."
            if miss:
                fav += f" Para TP{miss['n']} le faltaron {move_text(pair, miss['falta'])}."
        add(fav, path["i_fav"], path["fav"])
        if t.get("exit_reason") != "sl" and path["adv_move"] < 0:
            adv = f"Lo más en contra: {move_text(pair, path['adv_move'], signed=True)}"
            if path["adv_r"] is not None:
                adv += f" ({path['adv_r']:.1f}R; el stop estaba a −1R)"
            add(adv + ".", path["i_adv"], path["adv"])

    if an and path:
        obs_ = obstacles(an, t)
        if obs_:
            o = obs_[0]
            reached = (path["fav"] - o["precio"]) * (1 if buy else -1) >= 0
            add(f"En el camino al objetivo había {o['nombre']} en {o['precio']:.{digits(pair)}f} "
                f"({move_text(pair, o['precio'] - entry)} de la entrada): "
                + ("el precio llegó ahí" + (" y se dio vuelta." if t.get("exit_reason") == "sl" else ".")
                   if reached else "el precio no llegó a él."), None, o["precio"])
        sw = swept_during(an, t, path)
        if sw:
            add("Barrió liquidez mientras estuvo abierta: " + ", ".join(
                f"{x['nombre']} en {x['precio']:.{digits(pair)}f}" for x in sw[:2])
                + ". Ahí se acumulan stops: el precio suele acelerar o darse vuelta al tocarla.", None, sw[0]["precio"])

    reason = {"tp": "llegó al objetivo (TP2)", "sl": "tocó el Stop Loss"}.get(t.get("exit_reason"), "se cerró")
    out = f"Salida: {reason} el {_when(t['closed_at'])}."
    d = (path or {}).get("despues")
    if d:
        tp2 = path["tps"][1]["precio"] if len(path["tps"]) > 1 else t.get("take_profit")
        if t.get("exit_reason") == "sl" and tp2 is not None and (d["fav"] - tp2) * (1 if buy else -1) >= 0:
            out += (f" En las {d['velas']} velas siguientes el precio SÍ llegó al TP2: la idea no era mala, la "
                    "entrada fue temprana o el stop quedó corto. Mirar dónde estaba el stop frente a la liquidez.")
        elif t.get("exit_reason") == "sl":
            out += (f" En las {d['velas']} velas siguientes siguió en contra hasta "
                    f"{move_text(pair, d['adv_move'], signed=True)} de la entrada: el stop evitó una pérdida mayor.")
        elif t.get("exit_reason") == "tp" and d["fav_move"] > 0:
            out += f" Después siguió hasta {move_text(pair, d['fav_move'], signed=True)} de la entrada."
    add(out, path["i_out"] if path else None, t.get("exit_price"))
    return notes


def _when(ts) -> str:
    """Fecha y hora local sin el punto final de "a. m." (para no dejar dos puntos seguidos)."""
    return fmt_local(ts).rstrip(".")


def candle_time(t: Dict[str, Any], i: int):
    return t["_index"][i] if t.get("_index") is not None else t["opened_at"]


def notes_text(notes: List[Dict[str, Any]]) -> List[str]:
    return [f"{x['n']}. {x['texto']}" for x in notes]


# ------------------------------------------------------------------ dibujo

def _badge(ax, x, y, n, color=NOTE_COLOR, dy=14):
    ax.annotate(str(n), xy=(x, y), xytext=(0, dy), textcoords="offset points", ha="center", va="center",
                fontsize=8, color="white", fontweight="bold", zorder=12,
                arrowprops=dict(arrowstyle="-", color=color, lw=0.8),
                bbox=dict(boxstyle="circle,pad=0.25", facecolor=color, edgecolor="none"))


def decorate_trade(ax, df: pd.DataFrame, t: Dict[str, Any], path: Optional[Dict[str, Any]],
                   an: Optional[Dict[str, Any]], notes: List[Dict[str, Any]]):
    """Lo que se agrega al gráfico simple: SMC al entrar, TP1/TP3, recorrido y números de las notas."""
    pair, dg, buy, entry = t["pair"], digits(t["pair"]), t["direction"] == "buy", t["entry_price"]
    lo, hi = ax.get_ylim()
    n = len(df)
    i_in = path["i_in"] if path else 0
    if an:
        from smc import nearby_obs

        from smc import OB_DRAW_PER_SIDE

        for ob in nearby_obs(an, entry, OB_DRAW_PER_SIDE):
            top, bottom = min(ob["top"], hi), max(ob["bottom"], lo)
            if top <= bottom:
                continue
            color = UP if ob["dir"] == "alcista" else DOWN
            ax.add_patch(plt.Rectangle((-0.5, bottom), n, top - bottom, facecolor=color, alpha=0.22,
                                       edgecolor="none", zorder=0))
            ax.add_patch(plt.Rectangle((-0.5, bottom), n, top - bottom, facecolor="none",
                                       edgecolor=color, linewidth=1.4, zorder=1))
            ax.annotate(f"OB {TF_SHORT.get(ob['tf'], ob['tf'])} {ob['dir']}{'' if ob['tocado'] else ' · sin tocar'} "
                        f"{ob['bottom']:.{dg}f}–{ob['top']:.{dg}f}",
                        xy=(0, (top + bottom) / 2), xytext=(2, 0), textcoords="offset points", va="center",
                        fontsize=7, color=color, fontweight="bold", zorder=9,
                        bbox=dict(boxstyle="round,pad=0.15", facecolor=SURFACE, edgecolor="none", alpha=0.85))
        labeled: List[float] = []
        for x in sorted(an.get("liquidez", []), key=lambda x: -x["precio"]):
            if x["estado"] != "pendiente" or not lo < x["precio"] < hi:
                continue
            ax.hlines(x["precio"], -0.5, n - 0.5, color=LIQ_COLOR, linewidth=1.0, linestyles=(0, (1, 2)), zorder=2)
            if any(abs(x["precio"] - y) < (hi - lo) * 0.03 for y in labeled):
                continue  # dos niveles casi iguales: una sola etiqueta
            labeled.append(x["precio"])
            ax.annotate(f"Liquidez: {x['nombre']} {x['precio']:.{dg}f}", xy=(i_in, x["precio"]), xytext=(-4, 2),
                        textcoords="offset points", ha="right", va="bottom", fontsize=6.8, color=LIQ_COLOR, zorder=9)
        for g in ("H1", "M15"):
            s = (an["tfs"].get(g) or {}).get("estructura")
            if s and lo < s["nivel"] < hi:
                ax.hlines(s["nivel"], -0.5, i_in, color=STRUCT_COLOR, linewidth=0.9, linestyles=(0, (6, 2)), zorder=2)
                ax.annotate(f"{s['tipo']} {s['dir']} {TF_SHORT[g]} {s['nivel']:.{dg}f}", xy=(i_in, s["nivel"]),
                            xytext=(-4, -2), textcoords="offset points", ha="right", va="top", fontsize=6.8,
                            color=STRUCT_COLOR, zorder=9)
        g = (an["tfs"].get("M15") or an["tfs"].get("H1") or {}).get("fvg")
        if g:
            top, bottom = min(g["top"], hi), max(g["bottom"], lo)
            if top > bottom:
                ax.add_patch(plt.Rectangle((max(i_in - 12, -0.5), bottom), 12, top - bottom, facecolor=REFERENCE,
                                           alpha=0.18, edgecolor="none", hatch="///", zorder=0))
                ax.annotate(f"FVG {g['dir']}", xy=(max(i_in - 12, -0.5), top), xytext=(1, 1),
                            textcoords="offset points", fontsize=6.5, color=TEXT_SECONDARY, va="bottom", zorder=9)
    if path:
        end = path["i_out"]
        for tp in path["tps"]:
            if tp["n"] == 2 or not lo < tp["precio"] < hi:
                continue  # TP2 es el objetivo que ya dibuja la herramienta de posición
            ax.hlines(tp["precio"], i_in - 0.5, end + 0.5, color=UP, linewidth=1.0, linestyles=(0, (4, 2)), zorder=5)
            mark = "✓" if tp["tocado"] else f"faltó {move_text(pair, tp['falta'])}"
            ax.annotate(f"TP{tp['n']} {tp['r']:.1f}R · {mark}", xy=(end + 0.5, tp["precio"]), xytext=(2, 0),
                        textcoords="offset points", va="center", fontsize=7, color=UP, fontweight="bold", zorder=9,
                        bbox=dict(boxstyle="round,pad=0.15", facecolor=SURFACE, edgecolor=UP, linewidth=0.5))
        ax.scatter([path["i_fav"]], [path["fav"]], marker="*", s=120, color=UP, edgecolors=SURFACE, zorder=10)
        if t.get("exit_reason") != "sl":
            ax.scatter([path["i_adv"]], [path["adv"]], marker="*", s=120, color=DOWN, edgecolors=SURFACE, zorder=10)
    for x in notes:
        if x["x"] is not None and x["y"] is not None:
            above = (x["y"] >= entry) == buy
            _badge(ax, x["x"], x["y"], x["n"], dy=14 if above else -14)
        elif x["y"] is not None and lo < x["y"] < hi:
            _badge(ax, n - 1, x["y"], x["n"], dy=0)


def plot_trade_detailed(pair: str, candles: pd.DataFrame, gran: str, t: Dict[str, Any],
                        path: Optional[Dict[str, Any]], an: Optional[Dict[str, Any]],
                        notes: List[Dict[str, Any]]) -> bytes:
    """El gráfico de siempre (charts.plot_trade) con el análisis, el recorrido y las notas numeradas."""
    from charts import plot_trade

    wrapped = []
    for line in notes_text(notes):
        wrapped += textwrap.wrap(line, 165, subsequent_indent="    ")
    return plot_trade(pair, candles, gran, t,
                      decorate=lambda ax, df: decorate_trade(ax, df, t, path, an, notes), notes=wrapped)


def plot_trade_timeframes(pair: str, frames: Dict[str, pd.DataFrame], t: Dict[str, Any],
                          an: Optional[Dict[str, Any]]) -> bytes:
    """4 paneles (diario, 4 h, 1 h, 15 min) con la operación marcada y la tendencia que había al entrar."""
    grans = [g for g in TF_PANELS if g in frames and len(frames[g]) >= 10]
    if not grans:
        raise ValueError(f"Sin velas para las temporalidades de {pair}")
    buy, entry = t["direction"] == "buy", t["entry_price"]
    dg = digits(pair)
    fig, axes = new_figure(2, 2, size=(11, 7.6))
    for ax, g in zip(axes.flat, grans):
        name, bars = TF_PANELS[g]
        full = frames[g]
        df = full.iloc[-bars:]
        draw_candles(ax, df)
        draw_emas(ax, full, len(df), legend=False)
        i_in, i_out = bar_index(df.index, t["opened_at"]), bar_index(df.index, t["closed_at"])
        if i_in is not None:
            i_out = i_out if i_out is not None else len(df) - 1
            ax.axvspan(i_in - 0.5, i_out + 0.5, color=UP if (t.get("pnl") or 0) >= 0 else DOWN, alpha=0.14, zorder=0)
            ax.scatter([i_in], [entry], marker="^" if buy else "v", s=60, color=TEXT_PRIMARY, zorder=8)
        for price, color in ((t.get("stop_loss"), DOWN), (t.get("take_profit"), UP), (entry, TEXT_PRIMARY)):
            if price is not None:
                ax.axhline(price, color=color, linewidth=0.8, linestyle=(0, (4, 3)), zorder=1)
        ax.set_xlim(-1, len(df) + 1)
        fit_ylim(ax, df, [entry] + [p for p in (t.get("stop_loss"), t.get("take_profit")) if p is not None])
        time_ticks(ax, df.index, g, max_ticks=5)
        style_axes(ax)
        ax.tick_params(labelsize=7)
        info = (an or {}).get("tfs", {}).get(g) if an else None
        title = name
        if info:
            title += f" · al entrar: {info['tendencia']}"
            s = info.get("estructura")
            if s:
                title += f" · {s['tipo']} {s['dir']}"
            if info.get("zona"):
                title += f" · {info['zona']}"
        ax.set_title(title, loc="left", fontsize=9, color=TEXT_PRIMARY, pad=6)
    for ax in list(axes.flat)[len(grans):]:
        ax.set_visible(False)
    instrument_band(fig, pair)
    fig.suptitle(f"{display_name(pair)} · {'COMPRA' if buy else 'VENTA'} {entry:.{dg}f} en varias temporalidades",
                 x=0.01, ha="left", fontsize=12, color=TEXT_PRIMARY)
    fig.text(0.01, 0.008, f"Horas: {zona()}. Franja: el tiempo que estuvo abierta (verde ganó, naranja perdió). "
             "Líneas: entrada (negra), stop (naranja), objetivo (verde); EMA 50 (azul) y 200 (gris).\n"
             "Tendencia al entrar: alcista si precio > EMA 50 > EMA 200, bajista al revés, si no mixta. "
             "El modelo decide solo con velas de 1 hora.", fontsize=7, color=TEXT_SECONDARY)
    fig.subplots_adjust(left=0.07, right=0.97, top=0.9, bottom=0.1, hspace=0.4, wspace=0.22)
    return to_png(fig)


def detailed_images(t: Dict[str, Any], candles: pd.DataFrame, gran: str, now: datetime,
                    fetch: Optional[Callable] = None) -> Dict[str, Any]:
    """
    {"operacion": png, "temporalidades": png (si hay velas), "notas": [líneas]}. Lanza si el gráfico
    principal falla (quien llama vuelve al gráfico simple); la imagen de temporalidades es opcional.
    """
    t["_index"] = candles.index
    end = min(now, t["closed_at"] + timedelta(minutes=GRANULARITY_MINUTES[gran] * 12))
    frames = fetch_frames(t["pair"], end, fetch)
    an = entry_analysis(frames, t["opened_at"], t["entry_price"], t["direction"] == "buy") if frames else None
    path = trade_path(t, candles)
    notes = build_notes(t, path, an)
    out: Dict[str, Any] = {"operacion": plot_trade_detailed(t["pair"], candles, gran, t, path, an, notes),
                           "notas": notes_text(notes)}
    try:
        if frames:
            out["temporalidades"] = plot_trade_timeframes(t["pair"], frames, t, an)
    except Exception:
        log.exception("No se pudo dibujar la operación en varias temporalidades; se envía sin esa imagen")
    return out
