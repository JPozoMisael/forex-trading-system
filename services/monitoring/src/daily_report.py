"""
Reportes por email antes de cada sesión (lunes a viernes, REPORT_TIMES en hora local;
por defecto 01:30 y 08:00 en Ecuador). Todas las horas se muestran en hora local.

Contenido: estado del sistema, qué ve el modelo en la última vela, cuenta
simulada, operaciones de las últimas 24 h, acumulado desde el inicio y un
gráfico de las últimas velas con EMAs, retrocesos de Fibonacci, sesiones de
Londres y Nueva York y la posición abierta (SL/TP).

Fibonacci, EMAs y sesiones son contexto visual para leer el gráfico: el
modelo NO los usa para decidir.

    python services/monitoring/src/daily_report.py --guardar reports/diario   # genera HTML + PNG, no envía
    python services/monitoring/src/daily_report.py --enviar                   # envía ahora por email
"""
import argparse
import json
import io
import math
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from charts import (DOWN, DPI, EMA_COLORS, GRID, REFERENCE, SURFACE, TEXT_PRIMARY, TEXT_SECONDARY, TIMEFRAMES, UP,
                    bar_index as _bar_index, digits as _digits, display_name, draw_fibonacci, draw_position,
                    duration_text, fetch_recent, fibonacci_levels, move_text, plot_timeframes, price_tag,
                    timeframe_summary)

from review import hour_rows, last_hours, live_calibration, resolve_all, summary_text
from shared.config import GRANULARITY_MINUTES, settings
from shared.logger import get_logger
from shared.models import PRACTICE_STRATEGY, SIDE_STRATEGIES, TEST_STRATEGY
from shared.timefmt import fmt_fecha, fmt_hora, fmt_local, local_tz, to_local, zona

log = get_logger(__name__)

# Cada sesión va de 8:00 a 17:00 en su propia ciudad. En UTC (y en hora de Ecuador) cambia
# con el horario de verano de Londres y Nueva York, que no cambian el mismo día.
SESSIONS = {"Londres": "Europe/London", "Nueva York": "America/New_York"}
SESSION_HOURS = (8, 17)
CHART_BARS = 120  # 5 días de H1

# Referencia de la prueba final (2023-10 a 2026-10, 76 operaciones en 36 meses)
def backtest_refs() -> Dict[str, Dict[str, float]]:
    """Resultado de la prueba final por instrumento (config.yaml, produccion.referencia_backtest)."""
    try:
        from shared.config import load_trading_config

        return (load_trading_config().get("produccion") or {}).get("referencia_backtest") or {}
    except Exception:
        return {}

@dataclass
class ReportData:
    pair: str
    granularity: str
    now: datetime
    candles: pd.DataFrame                       # open/high/low/close, índice UTC
    health: Dict[str, Any] = field(default_factory=dict)
    strategy_state: Optional[Dict[str, Any]] = None
    account: Optional[Dict[str, Any]] = None
    open_orders: pd.DataFrame = field(default_factory=pd.DataFrame)
    closed_orders: pd.DataFrame = field(default_factory=pd.DataFrame)  # todas, por closed_at
    initial_balance: float = 10000.0
    timeframes: Dict[str, pd.DataFrame] = field(default_factory=dict)  # otras temporalidades (contexto)
    # Repaso "qué habría pasado": evaluaciones guardadas del modelo y las velas desde la primera
    review: bool = False
    evaluations: pd.DataFrame = field(default_factory=pd.DataFrame)
    review_candles: pd.DataFrame = field(default_factory=pd.DataFrame)
    practice_closed: pd.DataFrame = field(default_factory=pd.DataFrame)  # operaciones de práctica cerradas


# ---------------------------------------------------------------- cálculos

CATCH_UP = timedelta(hours=2)  # si el servicio estuvo caído a la hora, se envía si no pasaron más de 2 h


def due_slot(now: datetime, last_sent: Optional[str], times_local: List[str]) -> Optional[str]:
    """
    Turno de reporte pendiente ("2026-10-27 01:30", hora local) o None. Lunes a
    viernes (hora local), una vez por horario. Un turno vencido hace más de 2 h
    ya no se envía: el reporte de Londres no sirve a mediodía.
    """
    local = to_local(now)
    if local.weekday() >= 5:
        return None
    for hhmm in sorted(times_local, reverse=True):
        h, m = (int(x) for x in hhmm.split(":"))
        start = local.replace(hour=h, minute=m, second=0, microsecond=0)
        if start <= local < start + CATCH_UP:
            slot = f"{local.date().isoformat()} {h:02d}:{m:02d}"
            return slot if slot != last_sent else None
    return None


def review_due(now: datetime, times_local: Optional[List[str]] = None) -> bool:
    """¿El turno de ahora es uno de los que llevan el repaso de las últimas 24 h (REPORT_REVIEW_TIMES)?"""
    local = to_local(now)
    for hhmm in (settings.report_review_times if times_local is None else times_local):
        h, m = (int(x) for x in hhmm.split(":"))
        start = local.replace(hour=h, minute=m, second=0, microsecond=0)
        if start <= local < start + CATCH_UP:
            return True
    return False


def session_bounds(name: str, when: datetime) -> Tuple[datetime, datetime]:
    """Apertura y cierre (UTC) de la sesión `name` el día de `when` en su ciudad."""
    tz = ZoneInfo(SESSIONS[name])
    day = when.astimezone(tz).date()
    a, b = (datetime(day.year, day.month, day.day, h, tzinfo=tz).astimezone(timezone.utc) for h in SESSION_HOURS)
    return a, b


def in_session(name: str, when) -> bool:
    """¿La sesión `name` está abierta en `when`? (lunes a viernes, de 8:00 a 17:00 en su ciudad)"""
    ts = pd.Timestamp(when)
    local = (ts if ts.tzinfo else ts.tz_localize("UTC")).tz_convert(SESSIONS[name])
    return local.weekday() < 5 and SESSION_HOURS[0] <= local.hour < SESSION_HOURS[1]


def sessions_local_text(now: Optional[datetime] = None) -> str:
    """'Londres abre 3:00 a. m. y cierra 12:00 p. m.; Nueva York ...' en hora local, con el horario vigente."""
    now = now or datetime.now(timezone.utc)
    parts = []
    for name in SESSIONS:
        a, b = session_bounds(name, now)
        parts.append(f"{name} abre {fmt_hora(a)} y cierra {fmt_hora(b)}")
    return "; ".join(parts)


def upcoming_sessions(now: datetime) -> List[str]:
    """Sesiones que abren en las próximas 2 horas o abrieron hace menos de 2 (para titular el reporte)."""
    return [name for name in SESSIONS if abs(session_bounds(name, now)[0] - now) <= timedelta(hours=2)]


def active_sessions(now: datetime) -> List[str]:
    return [name for name in SESSIONS if in_session(name, now)]


def trade_stats(closed: pd.DataFrame, initial_balance: float) -> Dict[str, Any]:
    if closed.empty:
        return {"operaciones": 0}
    pnl = closed["pnl"].astype(float)
    wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
    equity = initial_balance + pnl.cumsum()
    peak = pd.concat([pd.Series([initial_balance]), equity]).cummax().iloc[1:].to_numpy()
    dd = float(((peak - equity.to_numpy()) / peak).max() * 100)
    r = closed["r_multiple"].dropna().astype(float) if "r_multiple" in closed else pd.Series(dtype=float)
    return {
        "operaciones": len(closed),
        "ganadas": len(wins),
        "win_rate": len(wins) / len(closed) * 100,
        "pnl": float(pnl.sum()),
        "retorno_pct": float(pnl.sum() / initial_balance * 100),
        "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else float("inf"),
        "expectativa_r": float(r.mean()) if len(r) else None,
        "max_dd_pct": dd,
    }


# ---------------------------------------------------------------- gráfico

def plot_chart(data: ReportData) -> bytes:
    full = data.candles
    emas = {p: full["close"].ewm(span=p, adjust=False).mean() for p in EMA_COLORS}
    df = full.iloc[-CHART_BARS:]
    x = range(len(df))
    fib = fibonacci_levels(df)
    dg = _digits(data.pair)

    fig, (ax, ax_s) = plt.subplots(2, 1, figsize=(11, 6.2), dpi=DPI, sharex=True,
                                   gridspec_kw={"height_ratios": [12, 1.4], "hspace": 0.05})
    fig.patch.set_facecolor(SURFACE)
    for a in (ax, ax_s):
        a.set_facecolor(SURFACE)

    # Velas
    for i, (_, r) in zip(x, df.iterrows()):
        color = UP if r["close"] >= r["open"] else DOWN
        ax.vlines(i, r["low"], r["high"], color=color, linewidth=0.9, zorder=2)
        body_lo, body_hi = sorted((r["open"], r["close"]))
        ax.add_patch(plt.Rectangle((i - 0.35, body_lo), 0.7, max(body_hi - body_lo, 1e-6),
                                   facecolor=color, edgecolor=color, linewidth=0.6, zorder=3))

    # EMAs (calculadas con toda la historia cargada para que converjan)
    for p, color in EMA_COLORS.items():
        ax.plot(list(x), emas[p].iloc[-CHART_BARS:].to_numpy(), color=color, linewidth=1.6,
                label=f"EMA {p}", zorder=4)

    draw_fibonacci(ax, df, data.pair)

    # Posición abierta: herramienta "Posición larga/corta" desde la vela de entrada hasta ahora
    for _, o in data.open_orders.iterrows():
        entry = o.get("entry_price")
        if entry is None or pd.isna(entry):
            continue
        i_in = _bar_index(df.index, o.get("opened_at")) if o.get("opened_at") is not None else None
        sl, tp = (float(o[k]) if o.get(k) is not None and not pd.isna(o.get(k)) else None
                  for k in ("stop_loss", "take_profit"))
        draw_position(ax, (i_in if i_in is not None else len(df) - 6) - 0.5, len(df) - 0.5, data.pair,
                      str(o["direction"]).lower() == "buy", float(entry), sl, tp, _money_per_unit(o, data.pair, entry))

    # Sin posición abierta: la operación que haría el modelo ahora (la de mayor probabilidad), proyectada
    # sobre las velas que mira hacia adelante. Es lo que evalúa aunque no llegue al umbral.
    plan = _model_plan(data.strategy_state) if data.open_orders.empty else None
    plan_end, plan_levels = len(df) - 0.5, []
    if plan:
        buy = plan["p_long"] >= plan["p_short"]
        entry = float(df["close"].iloc[-1])
        sl, tp = _plan_levels(plan, entry, buy)
        plan_end += int(plan.get("horizonte_velas") or 24)
        ax.axvline(len(df) - 0.5, color=REFERENCE, linewidth=0.8, linestyle=(0, (1, 2)), zorder=1)
        draw_position(ax, len(df) - 0.5, plan_end, data.pair, buy, entry, sl, tp,
                      _risk_money(data) / abs(entry - sl), label=_plan_side_label(plan, buy), alpha=0.08)
        plan_levels = [sl, tp]

    # Operaciones cerradas dentro de la ventana
    for _, t in data.closed_orders.iterrows():
        if pd.isna(t.get("opened_at")) or pd.isna(t.get("closed_at")):
            continue
        i_in, i_out = _bar_index(df.index, t["opened_at"]), _bar_index(df.index, t["closed_at"])
        buy = str(t["direction"]) == "buy"
        if i_in is not None:
            ax.scatter([i_in], [t["entry_price"]], marker="^" if buy else "v", s=70, color=TEXT_PRIMARY,
                       edgecolors=SURFACE, linewidths=1.5, zorder=7)
        if i_out is not None and t.get("exit_price") is not None:
            ax.scatter([i_out], [t["exit_price"]], marker="X", s=60, color=TEXT_PRIMARY,
                       edgecolors=SURFACE, linewidths=1.5, zorder=7)

    # Franja de sesiones (Londres arriba, Nueva York abajo)
    for row, name in enumerate(SESSIONS):
        y = 1 - row
        active = [in_session(name, ts) for ts in df.index]
        for i, on in zip(x, active):
            if on:
                ax_s.add_patch(plt.Rectangle((i - 0.5, y - 0.4), 1.0, 0.8, facecolor=GRID, edgecolor="none"))
    if plan:  # la franja está vacía en el futuro: ahí se explica la zona del plan
        ax_s.annotate(f"← ahora · el modelo mira\n{int(plan.get('horizonte_velas') or 24)} velas adelante →",
                      xy=((len(df) - 0.5 + plan_end) / 2, 0.5), ha="center", va="center", fontsize=7.5,
                      color=TEXT_SECONDARY)
    ax_s.set_ylim(-0.6, 1.6)
    ax_s.set_yticks([1, 0])
    ax_s.set_yticklabels(list(SESSIONS), fontsize=8, color=TEXT_SECONDARY)

    # Ejes
    # Días marcados a la medianoche LOCAL (hora del usuario)
    local_index = df.index.tz_convert(local_tz())
    ticks = [i for i, ts in zip(x, local_index) if ts.hour == 0]
    ax_s.set_xticks(ticks)
    dias = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")
    ax_s.set_xticklabels([f"{dias[local_index[i].weekday()]} {local_index[i].day}" for i in ticks],
                         fontsize=8, color=TEXT_SECONDARY)
    ax.set_xlim(-1, max(len(df), plan_end + 0.5))
    # El eje incluye SL y TP de la posición abierta (o del plan) aunque estén fuera del rango de las velas
    prices = [float(df["low"].min()), float(df["high"].max())] + plan_levels
    for col in ("stop_loss", "take_profit"):
        if col in data.open_orders:
            prices += [float(v) for v in data.open_orders[col].dropna()]
    lo, hi = min(prices), max(prices)
    pad = (hi - lo) * 0.05
    ax.set_ylim(lo - pad, hi + pad)
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    for a in (ax, ax_s):
        for side in ("top", "right"):
            a.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            a.spines[side].set_color(GRID)
        a.tick_params(colors=TEXT_SECONDARY, labelsize=8)
    ax_s.tick_params(axis="y", length=0)

    price_tag(ax, df, data.pair)
    close = float(df["close"].iloc[-1])
    ax.set_title(f"{display_name(data.pair)} {data.granularity} · últimos {len(df)} periodos · cierre {close:.{dg}f} · "
                 f"Fibonacci del movimiento {fib['tendencia']}", loc="left", fontsize=11, color=TEXT_PRIMARY, pad=10)
    legend = ax.legend(loc="upper left", frameon=False, fontsize=8)
    for t in legend.get_texts():
        t.set_color(TEXT_PRIMARY)
    fig.text(0.01, 0.005, f"Días y horas en {zona()}. {sessions_local_text(data.now)}\n"
             "Fibonacci, EMAs y sesiones son contexto visual: el modelo no los usa. ▲/▼ entrada de una operación "
             "cerrada, X salida." + (" Zona clara a la derecha: la operación que haría el modelo si entrara ahora."
                                    if plan else ""), fontsize=7.5, color=TEXT_SECONDARY)
    fig.subplots_adjust(left=0.08, right=0.84, top=0.93, bottom=0.11)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=SURFACE)
    plt.close(fig)
    return buf.getvalue()


# ---------------------------------------------------------------- texto

def _money_per_unit(o, pair: str, price) -> Optional[float]:
    """USD por cada unidad de precio que se mueve la posición (para mostrar dinero en el gráfico)."""
    from shared.fx import quote_to_usd_rate

    units = o.get("units")
    rate = quote_to_usd_rate(pair, float(price))
    if units is None or pd.isna(units) or rate is None:
        return None
    return float(units) * rate


def _fmt_money(v: float) -> str:
    return f"{'+' if v >= 0 else '-'}${abs(v):,.2f}"


_SIDE = {"buy": "COMPRA", "sell": "VENTA"}


def _model_view(state: Optional[Dict[str, Any]], gran_minutes: int = 60) -> Tuple[str, str]:
    """(resumen corto, explicación en palabras) de lo que vio el modelo en la última vela, en hora local."""
    if not state:
        return "sin evaluaciones todavía", "El modelo todavía no ha analizado ninguna vela."
    start = to_local(state["vela"])
    end = start + timedelta(minutes=gran_minutes)
    text = f"Última vela analizada: de {fmt_hora(start)} a {fmt_hora(end)} del {fmt_fecha(start)}."
    short = "sin señal"
    for s in (state.get("estrategias") or {}).values():
        if s.get("error"):
            return "ERROR", text + " El modelo tuvo un ERROR al analizarla (revisar logs)."
        if "p_long" in s:
            umbral = s["umbral"] * 100
            text += (f" Probabilidad de que una COMPRA llegue a su objetivo: {s['p_long'] * 100:.0f} %; "
                     f"una VENTA: {s['p_short'] * 100:.0f} %. El modelo solo opera si alguna llega al {umbral:.0f} %.")
        if s.get("senal"):
            side = _SIDE.get(str(s["senal"]).lower(), str(s["senal"]).upper())
            short = f"SEÑAL {side}"
            text += f" → Señal de {side}."
        elif "p_long" in s:
            text += " → Sin señal: ninguna llega, así que no hace nada."
    if not any("p_long" in s or s.get("error") for s in (state.get("estrategias") or {}).values()):
        text += (" Este instrumento NO pasó la prueba del modelo: se muestra el gráfico para que lo sigas, "
                 "pero el sistema no opera aquí.")
        short = "no opera"
    return short, text


def _model_plan(state: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Estado del modelo con lo necesario para dibujar su plan (p, ATR, SL/TP, horizonte), o None."""
    for s in ((state or {}).get("estrategias") or {}).values():
        if "p_long" in s and s.get("atr") and s.get("sl_atr") and s.get("tp_atr"):
            return s
    return None


def _plan_levels(plan: Dict[str, Any], entry: float, buy: bool) -> Tuple[float, float]:
    """(SL, TP) que pondría el modelo: los mismos múltiplos de ATR que una señal real."""
    sign = 1 if buy else -1
    return entry - sign * plan["sl_atr"] * plan["atr"], entry + sign * plan["tp_atr"] * plan["atr"]


def _risk_money(data: ReportData) -> float:
    """Dólares que arriesgaría una operación: RISK_PER_TRADE_PCT del balance."""
    balance = float((data.account or {}).get("balance") or data.initial_balance)
    return balance * settings.risk_per_trade_pct / 100


def _plan_side_label(plan: Dict[str, Any], buy: bool) -> str:
    p = plan["p_long" if buy else "p_short"]
    if p >= plan["umbral"]:
        return f"SEÑAL DE {'COMPRA' if buy else 'VENTA'} · {p * 100:.0f} %"
    return f"SI {'COMPRARA' if buy else 'VENDIERA'} AHORA · {p * 100:.0f} % (necesita {plan['umbral'] * 100:.0f} %)"


def _plan_text(plan: Dict[str, Any], pair: str, entry: float, risk: float, gran_minutes: int) -> str:
    """Las dos operaciones posibles en palabras, con stop, objetivo y dinero."""
    dg = _digits(pair)
    gain = risk * plan["tp_atr"] / plan["sl_atr"]
    parts = []
    for buy in (True, False):
        sl, tp = _plan_levels(plan, entry, buy)
        p = plan["p_long" if buy else "p_short"]
        parts.append(f"si {'COMPRARA' if buy else 'VENDIERA'} ({p * 100:.0f} %): stop en {sl:.{dg}f} "
                     f"({move_text(pair, sl - entry)}) y objetivo en {tp:.{dg}f} ({move_text(pair, tp - entry)})")
    horizon = int(plan.get("horizonte_velas") or 0)
    look = f" Mira hasta {horizon} velas adelante (~{duration_text(horizon * gran_minutes)})." if horizon else ""
    return (f"Lo que haría con el precio de ahora ({entry:.{dg}f}): {parts[0]}; {parts[1]}. En cualquiera de las dos "
            f"arriesgaría ~${risk:,.0f} ({settings.risk_per_trade_pct:g} % de la cuenta) para ganar ~${gain:,.0f}.{look} "
            f"En el gráfico va la de mayor probabilidad.")


_DIAS_SEMANA = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def _factor_text(dato: str, v: float, gran_minutes: int) -> str:
    """Un dato del modelo explicado como lo diría un trader. 'Vela típica' = ATR de 14 velas."""
    def periodo(n):
        """'la última hora', 'las últimas 24 horas', 'los últimos 5 días'."""
        m = n * gran_minutes
        if m >= 2880 and m % 1440 == 0:
            return f"los últimos {m // 1440} días"
        if m % 60 == 0:
            return "la última hora" if m == 60 else f"las últimas {m // 60} horas"
        return f"los últimos {m} minutos"

    def lado(x):
        return "encima" if x >= 0 else "debajo"

    if dato.startswith("ret_"):
        pct = (math.exp(v) - 1) * 100
        return f"en {periodo(int(dato.split('_')[1]))} el precio {'subió' if pct >= 0 else 'bajó'} {abs(pct):.2f} %"
    if dato.startswith("dist_ema_"):
        return f"el precio está {abs(v):.1f} velas típicas {lado(v)} de la EMA {dato.split('_')[-1]}"
    if dato.startswith("pendiente_ema_"):
        return (f"la EMA {dato.split('_')[-1]} {'subió' if v >= 0 else 'bajó'} {abs(v):.1f} velas típicas "
                f"en {periodo(24)}")
    texts = {
        "atr_pct": lambda: f"la vela típica mueve el {v * 100:.2f} % del precio (volatilidad)",
        "rsi_14": lambda: f"RSI 14 en {v:.0f}",
        "vol_24": lambda: f"la volatilidad de {periodo(24)} (el precio se mueve ~{v * 100:.2f} % por vela)",
        "vol_120": lambda: f"la volatilidad de {periodo(120)} (el precio se mueve ~{v * 100:.2f} % por vela)",
        "vol_ratio": lambda: f"la volatilidad de {periodo(24)} es {v:.1f} veces la de {periodo(120)}",
        "range_atr": lambda: f"la última vela midió {v:.1f} velas típicas de mínimo a máximo",
        "body_atr": lambda: f"la última vela fue {'alcista' if v >= 0 else 'bajista'}, con cuerpo de {abs(v):.1f} "
                            f"velas típicas",
        "pos_rango_24": lambda: f"el precio está al {v * 100:.0f} % del rango de {periodo(24)} "
                                f"(0 % = mínimo, 100 % = máximo)",
        "hora_sin": lambda: "la hora del día",
        "hora_cos": lambda: "la hora del día",
        "dia_semana": lambda: f"el día de la semana ({_DIAS_SEMANA[int(v) % 7]})",
        "dist_max_120": lambda: f"el precio está {abs(v):.1f} velas típicas debajo del máximo de {periodo(120)}",
        "dist_min_120": lambda: f"el precio está {abs(v):.1f} velas típicas encima del mínimo de {periodo(120)}",
        "regimen_atr": lambda: f"la volatilidad está a {v:.1f} veces su promedio",
        "pos_rango_dia_anterior": lambda: f"el precio está al {v * 100:.0f} % del rango de ayer",
        "dist_max_dia_anterior": lambda: f"el precio está {abs(v):.1f} velas típicas {lado(v)} del máximo de ayer",
        "dist_min_dia_anterior": lambda: f"el precio está {abs(v):.1f} velas típicas {lado(v)} del mínimo de ayer",
    }
    return texts[dato]() if dato in texts else dato


def _why_rows(plan: Dict[str, Any], gran_minutes: int) -> List[List[str]]:
    """Por lado, los datos que más movieron la probabilidad: [lado, efecto, dato en palabras]."""
    rows = []
    for side, name in (("long", "Compra"), ("short", "Venta")):
        seen = set()
        for f in (plan.get("factores") or {}).get(side, []):
            text = (f"{f['dato']}: sin dato todavía" if f.get("valor") is None
                    else _factor_text(f["dato"], float(f["valor"]), gran_minutes))
            if text in seen:  # hora_sin y hora_cos son el mismo dato para el usuario
                continue
            seen.add(text)
            rows.append([f"{name} ({plan['p_' + side] * 100:.0f} %)", "↑ la sube" if f["aporte"] > 0 else "↓ la baja",
                         text])
    return rows


def _ref_text(pair: str, refs: Dict[str, Dict[str, float]]) -> str:
    r = refs.get(pair.upper())
    if not r:
        return ""
    return (f"Lo que dio la prueba (oct 2023 - oct 2026): ~{r['operaciones_mes']} operaciones al mes, "
            f"{r['retorno_pct']:+.1f} % en 3 años (comprar y mantener: {r['buy_hold_pct']:+.1f} %).")


def _position_text(o, pair: str, price: float, digits: int) -> str:
    """Una posición abierta explicada en palabras: qué pasa si toca el SL o el TP y cómo va ahora."""
    from shared.fx import quote_to_usd_rate

    side = _SIDE.get(str(o["direction"]).lower(), str(o["direction"]).upper())
    entry, sl, tp = (float(o[k]) if o.get(k) is not None and not pd.isna(o.get(k)) else None
                     for k in ("entry_price", "stop_loss", "take_profit"))
    text = f"{side} abierta el {fmt_local(o.get('opened_at'))} a {entry:.{digits}f}."
    units = o.get("units")
    rate = quote_to_usd_rate(pair, price)
    if entry is None or sl is None or tp is None or units is None or pd.isna(units) or rate is None:
        return text
    buy = str(o["direction"]).lower() == "buy"
    loss = abs(entry - sl) * float(units) * rate
    gain = abs(tp - entry) * float(units) * rate
    now_pnl = ((price - entry) if buy else (entry - price)) * float(units) * rate
    hacia_sl, hacia_tp = ("baja", "sube") if buy else ("sube", "baja")
    return (f"{text} Si el precio {hacia_sl} a {sl:.{digits}f} (Stop Loss) se cierra perdiendo ~${loss:,.0f}; "
            f"si {hacia_tp} a {tp:.{digits}f} (Take Profit) se cierra ganando ~${gain:,.0f}. "
            f"Ahora va {_fmt_money(now_pnl)}. No tienes que hacer nada: el sistema la cierra solo.")


def _instrument_section(data: ReportData, refs: Optional[Dict] = None) -> Dict[str, Any]:
    """Lo de un instrumento: qué ve el modelo, posiciones y operaciones de 24 h."""
    d = _digits(data.pair)
    gran_minutes = GRANULARITY_MINUTES.get(data.granularity.upper(), 60)
    model_short, model_detail = _model_view(data.strategy_state, gran_minutes)
    closed = data.closed_orders
    since = data.now - timedelta(hours=24)
    last24 = closed[pd.to_datetime(closed["closed_at"], utc=True) >= since] if not closed.empty else closed
    price = float(data.candles["close"].iloc[-1])

    def px(v):
        return f"{float(v):.{d}f}" if v is not None and not pd.isna(v) else "-"

    open_rows = [[_SIDE.get(str(o["direction"]).lower(), str(o["direction"]).upper()), px(o.get("entry_price")),
                  px(o.get("stop_loss")), px(o.get("take_profit")), fmt_local(o.get("opened_at"))]
                 for _, o in data.open_orders.iterrows()]
    open_texts = [_position_text(o, data.pair, price, d) for _, o in data.open_orders.iterrows()]
    reasons = {"tp": "Take Profit (ganancia)", "sl": "Stop Loss (pérdida)"}
    closed_rows = []
    for _, o in last24.iterrows():
        r = o.get("r_multiple")
        closed_rows.append([_SIDE.get(str(o["direction"]).lower(), str(o["direction"]).upper()),
                            px(o.get("entry_price")), px(o.get("exit_price")), fmt_local(o.get("closed_at")),
                            reasons.get(str(o.get("exit_reason") or "").lower(), str(o.get("exit_reason") or "")),
                            _fmt_money(float(o.get("pnl") or 0)),
                            f"{float(r):+.2f} R" if r is not None and not pd.isna(r) else "-"])
    if model_short.startswith("SEÑAL") and open_rows:
        model_detail += " Como ya hay una posición abierta en este instrumento, no se abre otra."
    ref = _ref_text(data.pair, refs if refs is not None else backtest_refs())
    plan = _model_plan(data.strategy_state)
    plan_text = _plan_text(plan, data.pair, price, _risk_money(data), gran_minutes) if plan else ""
    why_rows = _why_rows(plan, gran_minutes) if plan else []
    review = {}
    if data.review:
        resolved = resolve_all(data.evaluations, data.review_candles if not data.review_candles.empty else data.candles,
                               data.pair)
        recent = last_hours(resolved, data.now)
        review = {"summary": summary_text(recent) if not data.evaluations.empty else
                  "Todavía no hay evaluaciones guardadas: el repaso empieza a llenarse desde que el strategy-engine "
                  "guarda cada hora (versión del 03/11).",
                  "rows": hour_rows(recent, d, fmt_hora, gran_minutes), "resolved": resolved}
    return {"pair": data.pair, "name": display_name(data.pair), "short": model_short, "detail": model_detail, "ref": ref,
            "plan_text": plan_text, "why_rows": why_rows, "review": review,
            "close": px(price), "tf_rows": timeframe_rows(data), "has_tf_chart": bool(data.timeframes),
            "open_rows": open_rows, "open_texts": open_texts, "closed_rows": closed_rows}


def timeframe_rows(data: ReportData) -> List[List[str]]:
    """Una fila por temporalidad: tendencia, vela típica, rango y el Fibonacci más cercano al precio."""
    d = _digits(data.pair)
    frames = {data.granularity.upper(): data.candles, **data.timeframes}
    order = ["D", "H4", data.granularity.upper(), "M30", "M15"]
    names = {**{g: n for g, (n, _) in TIMEFRAMES.items()}, "H1": "1 hora"}
    price = float(data.candles["close"].iloc[-1])  # el mismo precio del título de la sección
    rows = []
    for gran in dict.fromkeys(order):
        df = frames.get(gran)
        if df is None or len(df) < 30:
            continue
        bars = TIMEFRAMES.get(gran, (None, CHART_BARS))[1]
        s = timeframe_summary(df, data.pair, bars, price=price)
        where = "justo en" if abs(s["fib_dist"]) < s["atr"] * 0.1 else             f"{move_text(data.pair, s['fib_dist'])} {'encima' if s['fib_dist'] > 0 else 'debajo'} de"
        label = names.get(gran, gran) + (" (la del modelo)" if gran == data.granularity.upper() else "")
        rows.append([label, s["tendencia"], move_text(data.pair, s["atr"]), move_text(data.pair, s["rango"]),
                     f"{where} Fib {s['fib_ratio'] * 100:.1f} % ({s['fib_precio']:.{d}f})"])
    return rows


def _practice_section(practice, datas: List[ReportData]) -> Tuple[str, List[str]]:
    """(texto de la operación de práctica de este turno, líneas del acumulado de la práctica)."""
    if practice is None:
        text = ("Esta vez no se abre operación de práctica: ningún instrumento tiene el análisis al día o todos tienen "
                "ya una posición abierta.")
    else:
        dg = _digits(practice.pair)
        side = "COMPRA" if practice.buy else "VENTA"
        text = (f"Se abre ahora una {side} de {display_name(practice.pair)}: es la probabilidad más alta de este reporte "
                f"({practice.prob * 100:.0f} %; el modelo pide {practice.umbral * 100:.0f} % para operar de verdad). "
                f"Entrada ~{practice.entry:.{dg}f}, stop en {practice.stop_loss:.{dg}f} "
                f"({move_text(practice.pair, practice.stop_loss - practice.entry)}) y objetivo en "
                f"{practice.take_profit:.{dg}f} ({move_text(practice.pair, practice.take_profit - practice.entry)}). "
                f"En unos segundos te llegan los correos de señal y de orden, y al cerrarse el del resultado con su "
                f"gráfico. Es práctica: se cuenta aparte del modelo y no mueve el balance simulado.")
    parts = [d.practice_closed for d in datas if not d.practice_closed.empty]
    closed = pd.concat(parts, ignore_index=True).sort_values("closed_at") if parts else pd.DataFrame()
    st = trade_stats(closed, datas[0].initial_balance)
    if not st["operaciones"]:
        return text, ["Práctica acumulada: ninguna cerrada todavía."]
    exp = f", expectativa {st['expectativa_r']:+.2f} R" if st.get("expectativa_r") is not None else ""
    return text, [f"Práctica acumulada: {st['operaciones']} cerradas, {st['ganadas']} ganadas ({st['win_rate']:.0f} %), "
                  f"resultado {_fmt_money(st['pnl'])}{exp}. Para empatar con los costos hace falta acertar ~45 % "
                  f"(el objetivo es 1.5 veces el stop)."]


def _confidence(meta: Any) -> Optional[float]:
    """Probabilidad con la que se abrió la orden (metadata.signal.confidence), o None."""
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            return None
    try:
        return float(meta["signal"]["confidence"])
    except (TypeError, KeyError, ValueError):
        return None


def trade_history_rows(datas: List[ReportData], limit: int = 20) -> List[List[str]]:
    """Operaciones cerradas del modelo y de la práctica, la más reciente primero."""
    rows = []
    for d in datas:
        for kind, df in (("Modelo", d.closed_orders), ("Práctica", d.practice_closed)):
            for _, o in df.iterrows():
                if pd.isna(o.get("closed_at")):
                    continue
                conf = _confidence(o.get("metadata"))
                pnl = float(o["pnl"]) if pd.notna(o.get("pnl")) else None
                r = o.get("r_multiple")
                rows.append((pd.Timestamp(o["closed_at"]), [
                    fmt_local(o["opened_at"]), display_name(str(o.get("pair") or d.pair)), kind,
                    _SIDE.get(str(o.get("direction", "")).lower(), str(o.get("direction", "")).upper()),
                    f"{conf * 100:.0f} %" if conf is not None else "-",
                    f"{float(o['volume_lots']):.2f}" if pd.notna(o.get("volume_lots")) else "-",
                    ("✓ " if (pnl or 0) > 0 else "✗ ") + (_fmt_money(pnl) if pnl is not None else "-"),
                    f"{float(r):+.2f} R" if r is not None and pd.notna(r) else "-",
                ]))
    rows.sort(key=lambda x: x[0], reverse=True)
    return [r for _, r in rows[:limit]]


def _challenge_section(datas: List[ReportData]) -> Tuple[List[str], List[List[str]]]:
    """(líneas de resumen, filas por operación) del desafío de cuenta pequeña."""
    from challenge import MIN_STANDARD_LOT, challenge_progress, challenge_trades

    start, target, risk = (settings.challenge_start_balance, settings.challenge_target, settings.challenge_risk_pct)
    res = challenge_progress(challenge_trades(datas), start, target, risk)
    head = (f"Si una cuenta de ${start:,.0f} hubiera copiado las operaciones cerradas del sistema (modelo y práctica) "
            f"arriesgando el {risk:g} % de su saldo en cada una:")
    if not res["filas"]:
        return [head, "todavía no hay operaciones cerradas que copiar."], []
    nxt = next((h for h in res["hitos"] if h > res["saldo"]), None)
    if res["quemada"]:
        status = "la cuenta se quemó: hay que volver a empezar y revisar qué falló."
    elif res["saldo"] >= target:
        status = f"¡llegó a la meta de ${target:,.0f}!"
    else:
        status = (f"va en ${res['saldo']:,.2f} ({res['progreso_pct']:+.0f} % del camino a ${target:,.0f}); "
                  f"próximo hito ${nxt:,.0f}.")
    lines = [head, f"{len(res['filas'])} operación(es): {status}",
             f"Hitos: {' → '.join(f'${h:,.0f}' for h in [start] + res['hitos'])}. Un lote por debajo de "
             f"{MIN_STANDARD_LOT} no existe en una cuenta estándar: hace falta una cuenta Micro (lotes 100 veces más "
             f"pequeños)."]
    rows = []
    for f in reversed(res["filas"]):
        t = f["trade"]
        lote = f["lote"]
        lote_txt = "-" if lote is None else (f"{lote:.4f} (Micro)" if lote < MIN_STANDARD_LOT else f"{lote:.2f}")
        rows.append([fmt_local(t["opened_at"]) if pd.notna(t.get("opened_at")) else "-",
                     display_name(str(t.get("pair"))), str(t.get("kind", "")), f"{f['r']:+.2f} R",
                     f"${f['riesgo']:,.2f}", lote_txt, f"${f['saldo']:,.2f}"])
    return lines, rows


def _news_section(news: Optional[Dict[str, Any]]) -> Tuple[List[str], str]:
    """(líneas de texto, html) de "Lo que está moviendo el mundo". El texto viene de Claude: se escapa."""
    from html import escape

    arrows = {"sube": "↑", "baja": "↓", "incierto": "↕"}
    note = ("Resumen de titulares de las últimas 24 h hecho por IA (Claude): es contexto para entender el mercado, "
            "no una señal. El modelo no usa noticias.")
    if not news:
        msg = "No se pudo preparar el resumen de noticias esta vez."
        return [msg], f"<p style='font-size:13px;margin:0 0 8px'>{msg}</p>"
    lines, rows = [], []
    for n in news.get("noticias", []):
        effects = ", ".join(f"{display_name(e['instrumento'])} {arrows.get(e['direccion'], '?')}"
                            for e in n.get("efectos", []))
        lines.append(f"{n['titulo']} — {n['explicacion']}" + (f" [{effects}]" if effects else ""))
        rows.append(f"<li style='margin-bottom:6px'><b>{escape(n['titulo'])}</b>"
                    + (f" <span style='color:{TEXT_SECONDARY}'>· {escape(effects)}</span>" if effects else "")
                    + f"<br>{escape(n['explicacion'])}</li>")
    summary = news.get("resumen", "")
    lines += [f"En resumen: {summary}", note]
    html = (f"<p style='font-size:13px;margin:0 0 8px'><b>En resumen:</b> {escape(summary)}</p>"
            f"<ul style='font-size:13px;margin:0 0 8px;padding-left:18px'>{''.join(rows)}</ul>"
            f"<p style='font-size:12px;color:{TEXT_SECONDARY};margin:0'>{note} ↑ suele subir · ↓ suele bajar · "
            f"↕ incierto. Se leyeron {news.get('titulares', 0)} titulares.</p>")
    return lines, html


def build_report(datas, events: Optional[List[Dict[str, Any]]] = (), practice=None,
                 practice_on: bool = False, news: Optional[Dict[str, Any]] = None,
                 news_on: bool = False) -> Tuple[str, str, str]:
    """
    (asunto, html, texto plano) para uno o varios instrumentos. El HTML
    referencia cada gráfico como cid:grafico_<PAR>. Estado del sistema, cuenta
    y acumulado salen del primero (son comunes a todos).
    `events`: noticias de econ_calendar.upcoming (None = no se pudo leer el calendario).
    `practice`: la operación de práctica de este turno (practice.Practice) o None; la sección
    solo sale con `practice_on`.
    `news`: resumen de news_digest (None = falló); la sección solo sale con `news_on`.
    """
    world_news = news  # `news` se usa más abajo para la noticia del asunto
    datas = [datas] if isinstance(datas, ReportData) else list(datas)
    first = datas[0]
    ok = first.health.get("overall_status", "UP") == "UP"
    refs = backtest_refs()
    sections = [_instrument_section(d, refs) for d in datas]
    closed_parts = [d.closed_orders for d in datas if not d.closed_orders.empty]
    closed_all = pd.concat(closed_parts, ignore_index=True).sort_values("closed_at") if closed_parts else pd.DataFrame()
    stats = trade_stats(closed_all, first.initial_balance)
    sessions = active_sessions(first.now)
    n_open = sum(len(d.open_orders) for d in datas)

    upcoming = upcoming_sessions(first.now)
    title = f"Sesión de {' y '.join(upcoming)}" if upcoming else "Reporte"
    signals = [f"{s['name']} {s['short']}" for s in sections if s["short"].startswith("SEÑAL")]
    soon = [e for e in (events or []) if e["cuando"] <= first.now + timedelta(hours=12)]
    news = f" · 📰 {soon[0]['titulo']} {fmt_hora(soon[0]['cuando'])}" if soon else ""
    practice_tag = (f" · 🎯 práctica: {'COMPRA' if practice.buy else 'VENTA'} {display_name(practice.pair)} "
                    f"{practice.prob * 100:.0f} %" if practice_on and practice is not None else "")
    subject = (f"[{title}] {fmt_local(first.now)} · {'✅ sistema OK' if ok else '⚠️ revisar sistema'} · "
               f"{', '.join(signals) if signals else 'sin señales'}{practice_tag} · {n_open} posición(es) abierta(s){news}")
    when = f"Reporte del {fmt_local(first.now)} ({zona()}). Todas las horas de este correo están en {zona()}."
    sessions_now = (f"Sesiones abiertas ahora: {', '.join(sessions) or 'ninguna (sesión de Asia)'}. "
                    f"{sessions_local_text(first.now)} ({zona()}).")

    names = {"postgres": "Base de datos", "redis": "Redis", "broker": "Cuenta / execution-engine",
             "datos": "Velas (data-collector)", "estrategia": "Modelo (strategy-engine)"}
    status_icon = {"healthy": "✅", "unhealthy": "❌", "n/a": "➖"}
    health_rows = [(names[k], status_icon.get(v.get("status"), "?"), v.get("detail") or v.get("error") or "")
                   for k, v in first.health.items() if k in names]

    acc = first.account or {}
    account_line = (f"Balance {acc.get('balance', 0):,.2f} · Equity {acc.get('equity', 0):,.2f} {acc.get('currency', 'USD')}"
                    if acc else "sin datos de la cuenta")

    if stats["operaciones"]:
        pf = "∞" if stats["profit_factor"] == float("inf") else f"{stats['profit_factor']:.2f}"
        exp = f"{stats['expectativa_r']:+.2f} R" if stats.get("expectativa_r") is not None else "-"
        stats_rows = [("Operaciones", f"{stats['operaciones']} ({stats['ganadas']} ganadas, {stats['win_rate']:.0f} %)"),
                      ("Resultado", f"{_fmt_money(stats['pnl'])} ({stats['retorno_pct']:+.2f} %)"),
                      ("Profit factor", pf), ("Expectativa", exp), ("Máx. drawdown", f"{stats['max_dd_pct']:.1f} %")]
    else:
        stats_rows = [("Operaciones", "ninguna todavía")]
    ref = ("Cada instrumento muestra lo que dio su prueba con datos de 2023 a 2026; estas semanas sirven para "
           "comprobar si en vivo se parece.")

    # Calendario económico
    news_rows = [[fmt_local(e["cuando"]), e["moneda"], e["titulo"], e["prevision"], e["anterior"],
                  ", ".join(display_name(p) for p in e["afecta"])] for e in (events or [])]
    if events is None:
        news_note = "No se pudo leer el calendario económico esta vez (revisa el calendario de XM)."
    elif not events:
        news_note = "Sin noticias de impacto alto en las próximas 24 horas para los instrumentos que sigues."
    else:
        news_note = ("En los minutos alrededor de cada noticia el precio puede saltar varios pips de golpe. El modelo "
                     "no lee noticias; sus operaciones siguen protegidas por el Stop Loss, pero en dinero real un salto "
                     "puede cerrar la operación algo peor que el SL.")

    # Texto plano
    lines = [subject, "", when, "", f"SISTEMA: {'todo OK' if ok else 'HAY COMPONENTES CON FALLO'}"]
    lines += [f"  {icon} {name}: {detail}" for name, icon, detail in health_rows]
    lines += ["", "NOTICIAS DE IMPACTO ALTO (próximas 24 h):"]
    lines += [f"  {r[0]} · {r[1]} · {r[2]} (previsión {r[3]}, anterior {r[4]}) → {r[5]}" for r in news_rows]
    lines += [f"  {news_note}"]
    world_html = ""
    if news_on:
        world_lines, world_body = _news_section(world_news)
        lines += ["", "🌍 LO QUE ESTÁ MOVIENDO EL MUNDO:"] + [f"  {t}" for t in world_lines]
        world_html = (f"<h2 style='font-size:15px;margin:22px 0 8px;color:{TEXT_PRIMARY}'>🌍 Lo que está moviendo el "
                      f"mundo</h2>{world_body}")
    practice_html = ""
    if practice_on:
        practice_text, practice_stats = _practice_section(practice, datas)
        lines += ["", "🎯 OPERACIÓN DE PRÁCTICA:", f"  {practice_text}"] + [f"  {t}" for t in practice_stats]
        practice_html = (f"<h2 style='font-size:15px;margin:22px 0 8px;color:{TEXT_PRIMARY}'>🎯 Operación de práctica</h2>"
                         + "".join(f"<p style='font-size:13px;margin:0 0 8px'>{t}</p>"
                                   for t in [practice_text] + practice_stats))
    lines += ["", sessions_now]
    for s in sections:
        lines += ["", f"== {s['name']} · precio {s['close']} ==", f"MODELO: {s['detail']}"] + ([f"  {s['ref']}"] if s["ref"] else [])
        lines += [f"  {s['plan_text']}"] if s["plan_text"] else []
        if s["why_rows"]:
            lines += ["  Lo que más pesó en cada probabilidad:"] + [f"    {r[0]} {r[1]}: {r[2]}" for r in s["why_rows"]]
        lines += [f"  {r[0]}: tendencia {r[1]}, vela típica {r[2]}, rango {r[3]}, precio {r[4]}" for r in s["tf_rows"]]
        lines += [f"  POSICIÓN: {t}" for t in s["open_texts"]] or ["  Sin posiciones abiertas."]
        lines += [f"  Cerrada (24 h): {' | '.join(r)}" for r in s["closed_rows"]]
        if s["review"]:
            lines += [f"  REPASO 24 h: {s['review']['summary']} (detalle hora por hora en el correo)"]
    lines += ["", f"CUENTA SIMULADA: {account_line}", "", "ACUMULADO (todos los instrumentos):"]
    lines += [f"  {k}: {v}" for k, v in stats_rows] + [f"  {ref}"]
    history = trade_history_rows(datas)
    if history:
        lines += ["", "HISTORIAL DE OPERACIONES CERRADAS (modelo y práctica, la más reciente primero):"]
        lines += [f"  {' · '.join(r)}" for r in history]
    challenge_lines, challenge_rows = _challenge_section(datas) if settings.enable_challenge else ([], [])
    if challenge_lines:
        lines += ["", f"🏁 DESAFÍO ${settings.challenge_start_balance:,.0f} → ${settings.challenge_target:,.0f}:"]
        lines += [f"  {t}" for t in challenge_lines] + [f"  {' · '.join(r)}" for r in challenge_rows]
    lines += ["", "Modo simulación (DRY_RUN): no se envían órdenes a ningún broker."]
    text = "\n".join(lines)

    # HTML
    def table(headers, rows):
        th = "".join(f"<th style='text-align:left;padding:4px 10px;color:{TEXT_SECONDARY};font-weight:600;"
                     f"border-bottom:1px solid {GRID}'>{h}</th>" for h in headers)
        trs = "".join("<tr>" + "".join(f"<td style='padding:4px 10px;border-bottom:1px solid {GRID}'>{c}</td>"
                                       for c in r) + "</tr>" for r in rows)
        return f"<table style='border-collapse:collapse;font-size:13px'><tr>{th}</tr>{trs}</table>"

    h2 = f"style='font-size:15px;margin:22px 0 8px;color:{TEXT_PRIMARY}'"
    p = "style='font-size:13px;margin:0 0 8px'"
    parts = []
    for s in sections:
        open_html = ("".join(f"<p {p}><b>Posición abierta:</b> {t}</p>" for t in s["open_texts"])
                     + table(["Dirección", "Entrada", "Stop Loss", "Take Profit", "Abierta"], s["open_rows"])
                     if s["open_rows"] else f"<p {p}>Sin posiciones abiertas.</p>")
        closed_html = (f"<p {p}><b>Cerradas en las últimas 24 h</b></p>"
                       + table(["Dirección", "Entrada", "Salida", "Cerrada", "Motivo", "Resultado", "R"], s["closed_rows"])
                       if s["closed_rows"] else "")
        tf_html = ""
        if s["tf_rows"]:
            tf_html = (f"<p {p}><b>Todas las temporalidades</b> (vela típica = cuánto se mueve una vela en promedio; "
                       f"rango = del mínimo al máximo de lo que muestra cada gráfico)</p>"
                       + table(["Temporalidad", "Tendencia", "Vela típica", "Rango", "Precio frente a Fibonacci"],
                               s["tf_rows"])
                       + (f"<img src=\"cid:tf_{s['pair']}\" alt=\"{s['name']} en varias temporalidades\" "
                          f"style=\"width:100%;max-width:900px;margin-top:8px\">" if s["has_tf_chart"] else ""))
        why_html = ""
        if s["why_rows"]:
            why_html = (f"<p {p}><b>Lo que más pesó en cada probabilidad</b> (los 3 datos de las últimas velas que más "
                        f"la movieron)</p>" + table(["Operación", "Efecto", "Dato"], s["why_rows"]))
        review_html = ""
        if s["review"]:
            review_html = (f"<p {p}><b>Repaso de las últimas 24 h: qué habría pasado con cada plan</b><br>"
                           f"{s['review']['summary']}</p>"
                           + (table(["Hora", "Precio", "Compra", "Venta", "Operó"], s["review"]["rows"])
                              if s["review"]["rows"] else ""))
        parts.append(f"""
<h2 {h2}>{s['name']} · precio {s['close']}</h2>
<p {p}>{s['detail']}</p>
{f"<p style='font-size:12px;color:{TEXT_SECONDARY};margin:0 0 8px'>{s['ref']}</p>" if s['ref'] else ""}
{f"<p {p}>{s['plan_text']}</p>" if s['plan_text'] else ""}
<img src="cid:grafico_{s['pair']}" alt="Gráfico de {s['name']}" style="width:100%;max-width:900px">
{why_html}
{open_html}
{closed_html}
{review_html}
{tf_html}""")

    # Acumulado en vivo: ¿se cumplen las probabilidades? (solo en los reportes con repaso)
    live_rows = [[s["name"]] + r for s in sections if s["review"] for r in live_calibration(s["review"]["resolved"])]
    live_html = ""
    if any(s["review"] for s in sections):
        live_html = (f"<h2 {h2}>¿Se cumplen las probabilidades del modelo? (acumulado en vivo)</h2>"
                     + (table(["Instrumento", "Operación", "Probabilidad", "Horas con resultado", "Dijo (media)",
                               "Tocó objetivo"], live_rows) if live_rows else "")
                     + f"<p style='font-size:12px;color:{TEXT_SECONDARY}'>Si el modelo funciona, «Tocó objetivo» sube "
                       f"junto con la probabilidad y en «50 % o más» supera el 45 %, que es donde empata con los costos. "
                       f"En la prueba de 2023-2026 fue casi plano (~35 % en todos los tramos). Hacen falta cientos de "
                       f"horas para que esta tabla diga algo; horas seguidas comparten futuro.</p>")
        # Antes de la línea final del modo simulación
        lines[-2:-2] = ["", "ACUMULADO EN VIVO (¿se cumplen las probabilidades?):"] + (
            [f"  {r[0]} · {r[1]} {r[2]}: {r[3]} h con resultado, dijo {r[4]}, tocó objetivo {r[5]}"
             for r in live_rows] or ["  todavía sin horas con resultado"])
        text = "\n".join(lines)

    history_html = ""
    if history:
        history_html = (f"<h2 {h2}>Historial de operaciones cerradas</h2>"
                        + table(["Abierta", "Instrumento", "Tipo", "Operación", "Confianza", "Lote", "Resultado", "R"], history)
                        + f"<p style='font-size:12px;color:{TEXT_SECONDARY}'>Modelo = señal del 50 % o más (mueve el "
                          f"balance). Práctica = la mejor del reporte aunque no llegue (se cuenta aparte). Confianza = "
                          f"probabilidad que dio el modelo al abrir. Lote = el de la cuenta simulada de "
                          f"${datas[0].initial_balance:,.0f} arriesgando {settings.risk_per_trade_pct:g} %.</p>")

    challenge_html = ""
    if challenge_lines:
        challenge_html = (f"<h2 {h2}>🏁 Desafío ${settings.challenge_start_balance:,.0f} → "
                          f"${settings.challenge_target:,.0f}</h2>"
                          + "".join(f"<p {p}>{t}</p>" for t in challenge_lines)
                          + (table(["Abierta", "Instrumento", "Tipo", "Resultado", "Arriesgó", "Lote", "Saldo"],
                                   challenge_rows) if challenge_rows else "")
                          + f"<p style='font-size:12px;color:{TEXT_SECONDARY}'>Es un cálculo: no se abre ninguna "
                            f"orden. Se ajusta en Dokploy con CHALLENGE_START_BALANCE, CHALLENGE_TARGET, "
                            f"CHALLENGE_RISK_PCT y CHALLENGE_START.</p>")

    html = f"""<html><body style="font-family:Arial,Helvetica,sans-serif;color:{TEXT_PRIMARY};background:{SURFACE};max-width:900px">
<h1 style="font-size:19px;margin:0 0 4px">{title} · {', '.join(display_name(d.pair) for d in datas)} · velas de {first.granularity}</h1>
<div style="color:{TEXT_SECONDARY};font-size:13px">{when} Modo simulación (DRY_RUN): no se arriesga dinero real.<br>{sessions_now}</div>

<h2 {h2}>{'✅ Sistema funcionando' if ok else '⚠️ Hay componentes con fallo'}</h2>
{table(["Componente", "", "Detalle"], health_rows)}

<h2 {h2}>📰 Noticias de impacto alto (próximas 24 h)</h2>
{table(["Hora", "Moneda", "Noticia", "Previsión", "Anterior", "Afecta a"], news_rows) if news_rows else ""}
<p style="font-size:12px;color:{TEXT_SECONDARY};margin:6px 0 0">{news_note}</p>
{world_html}
{practice_html}
{''.join(parts)}
{live_html}

<h2 {h2}>Cuenta simulada</h2>
<p {p}>{account_line}</p>

<h2 {h2}>Acumulado desde el inicio (todos los instrumentos)</h2>
{table(["", ""], stats_rows)}
<p style="font-size:12px;color:{TEXT_SECONDARY}">{ref} El modelo no tiene ventaja probada: este periodo sirve para comprobarlo.</p>
{history_html}
{challenge_html}
</body></html>"""
    return subject, html, text


# ---------------------------------------------------------------- datos y envío

def _load_pair(conn, pair: str, gran: str):
    import psycopg2.extras

    candles = pd.read_sql(
        "SELECT timestamp, open, high, low, close FROM candles WHERE pair = %s AND granularity = %s AND complete "
        "ORDER BY timestamp DESC LIMIT 600", conn, params=(pair, gran))
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM orders WHERE pair = %s AND status = 'filled' ORDER BY opened_at", (pair,))
        open_orders = pd.DataFrame(cur.fetchall())
        # Las de prueba no cuentan en nada; las de práctica se cuentan aparte del modelo
        cur.execute("SELECT * FROM orders WHERE pair = %s AND status = 'closed' AND strategy_name IS DISTINCT FROM %s "
                    "ORDER BY closed_at", (pair, TEST_STRATEGY))
        closed = pd.DataFrame(cur.fetchall())
    is_side = closed["strategy_name"].isin(SIDE_STRATEGIES) if "strategy_name" in closed else pd.Series(False, index=closed.index)
    # La práctica OB (órdenes limitadas) se mide en el balance semanal, no en el reporte
    practice = closed[closed["strategy_name"] == PRACTICE_STRATEGY].reset_index(drop=True) if "strategy_name" in closed \
        else closed[is_side].reset_index(drop=True)
    closed = closed[~is_side].reset_index(drop=True)
    if not candles.empty:
        candles["timestamp"] = pd.to_datetime(candles["timestamp"], utc=True)
        candles = candles.set_index("timestamp").sort_index().astype(float)
    return candles, open_orders, closed, practice


def collect_timeframes(pair: str, now: datetime, skip: str = "", fetch=None) -> Dict[str, pd.DataFrame]:
    """Velas de las otras temporalidades (Dukascopy). Si una falla se omite: el reporte sale igual."""
    frames = {}
    for gran, (_, bars) in TIMEFRAMES.items():
        if gran == skip.upper():
            continue
        try:
            df = fetch_recent(pair, gran, bars, now, fetch=fetch)
        except Exception as e:
            log.warning(f"Reporte: no se pudieron bajar velas {gran} de {pair}: {e}")
            continue
        if len(df) >= 30:
            frames[gran] = df
    return frames


def report_images(datas: List[ReportData]) -> Dict[str, bytes]:
    """Gráfico principal y cuadrícula de temporalidades de cada instrumento (la cuadrícula es opcional)."""
    images = {}
    for d in datas:
        images[f"grafico_{d.pair}"] = plot_chart(d)
        if d.timeframes:
            try:
                images[f"tf_{d.pair}"] = plot_timeframes(d.pair, d.timeframes)
            except Exception:
                log.exception(f"No se pudo dibujar las temporalidades de {d.pair}")
                d.timeframes = {}  # el correo no referencia una imagen que no existe
    return images


def telegram_photos(images: Dict[str, bytes]) -> List[Tuple[str, bytes]]:
    """Gráficos del reporte para el álbum de Telegram, con un pie que dice qué es cada uno."""
    out = []
    for name, png in images.items():
        kind, _, pair = name.partition("_")
        if kind == "grafico":
            out.append((f"{display_name(pair)} · gráfico principal (lo que ve el modelo)", png))
        elif kind == "tf":
            out.append((f"{display_name(pair)} · temporalidades: diario, 4 horas, 30 y 15 minutos", png))
    return out


def _load_review(conn, pair: str, gran: str) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """
    Evaluaciones guardadas del modelo y las velas desde la primera. Si la tabla
    aún no existe (BD sin actualizar a la v3), vacío: el reporte sale igual.
    """
    try:
        evals = pd.read_sql("SELECT * FROM model_evaluations WHERE pair = %s AND granularity = %s ORDER BY timestamp",
                            conn, params=(pair, gran))
    except Exception as e:
        conn.rollback()
        log.warning(f"Reporte: no se pudieron leer las evaluaciones de {pair} ({e}); ¿falta scripts/init_db.py?")
        return pd.DataFrame(), pd.DataFrame()
    if evals.empty:
        return evals, pd.DataFrame()
    evals["timestamp"] = pd.to_datetime(evals["timestamp"], utc=True)
    candles = pd.read_sql("SELECT timestamp, open, high, low, close FROM candles WHERE pair = %s AND granularity = %s "
                          "AND complete AND timestamp > %s ORDER BY timestamp", conn,
                          params=(pair, gran, evals["timestamp"].min().to_pydatetime()))
    if not candles.empty:
        candles["timestamp"] = pd.to_datetime(candles["timestamp"], utc=True)
        candles = candles.set_index("timestamp").astype(float)
    return evals, candles


def collect(bus, checker, now: Optional[datetime] = None, review: bool = False) -> List[ReportData]:
    """Un ReportData por cada par de FOREX_PAIRS que tenga velas en la BD."""
    import psycopg2

    now = now or datetime.now(timezone.utc)
    gran = settings.candle_granularity
    health = checker.run_full_check()
    account = bus.get_json(settings.key_account_snapshot)
    conn = psycopg2.connect(settings.postgres_dsn, connect_timeout=5)
    out = []
    try:
        for pair in settings.forex_pairs:
            candles, open_orders, closed, practice = _load_pair(conn, pair, gran)
            if candles.empty:
                log.warning(f"Reporte: no hay velas de {pair} {gran} en la BD; se omite.")
                continue
            evaluations, review_candles = _load_review(conn, pair, gran) if review else (pd.DataFrame(), pd.DataFrame())
            out.append(ReportData(
                pair=pair, granularity=gran, now=now, candles=candles, health=health,
                strategy_state=bus.get_json(f"{settings.key_strategy_state_prefix}{pair}"), account=account,
                open_orders=open_orders, closed_orders=closed, initial_balance=settings.sim_initial_balance,
                timeframes=collect_timeframes(pair, now, skip=gran),
                review=review, evaluations=evaluations, review_candles=review_candles, practice_closed=practice,
            ))
    finally:
        conn.close()
    if not out:
        raise RuntimeError(f"No hay velas de ningún par ({settings.forex_pairs}) en la BD")
    return out


EMAIL_ATTEMPTS = 3       # intentos de enviar el correo del reporte
EMAIL_RETRY_WAIT_S = 30  # espera entre intentos: 30 s, luego 60 s


def send_email_with_retry(email, subject: str, html: str, text: str, images: Dict[str, bytes],
                          attempts: int = EMAIL_ATTEMPTS, wait_s: float = EMAIL_RETRY_WAIT_S, sleep=time.sleep) -> bool:
    """Reintenta SOLO el correo (Gmail a veces rechaza un envío suelto); el resto del reporte no se repite."""
    for i in range(1, attempts + 1):
        if email.send_html(subject, html, text, images=images):
            return True
        if i < attempts:
            log.warning(f"Correo del reporte no enviado (intento {i}/{attempts}); se reintenta en {wait_s * i:.0f} s")
            sleep(wait_s * i)
    log.error(f"Correo del reporte no enviado tras {attempts} intentos")
    return False


def send_daily_report(email, telegram, bus, checker, now: Optional[datetime] = None,
                      review: Optional[bool] = None, practice: bool = True) -> bool:
    """
    `review`: incluir el repaso de 24 h; None = según REPORT_REVIEW_TIMES (el turno de ahora).
    `practice`: abrir la operación de práctica del turno (si ENABLE_PRACTICE_TRADES y DRY_RUN).

    Devuelve si salió el correo. Solo lanza excepción si falla ANTES de enviar nada
    (armar el reporte), así quien llama puede reintentarlo completo sin duplicar el
    Telegram ni la operación de práctica.
    """
    from econ_calendar import calendar_for_report
    from news_digest import digest_enabled, news_for_report
    from practice import pick_practice, practice_enabled, publish_practice

    if not settings.send_daily_report:
        # Sin reporte (SEND_DAILY_REPORT=false): solo se abre la práctica del turno, sin
        # gráficos, noticias ni mensajes. Las señales y los cierres siguen llegando igual.
        if not (practice and practice_enabled()):
            return True
        datas = collect(bus, checker, now, review=False)
        chosen = pick_practice(datas, datas[0].now)
        if chosen is None:
            log.info("Turno sin reporte: ningún instrumento sirve para la práctica")
        else:
            publish_practice(bus, chosen, datas[0].now)
        return True
    review = review_due(now or datetime.now(timezone.utc)) if review is None else review
    datas = collect(bus, checker, now, review=review)
    events = calendar_for_report([d.pair for d in datas], datas[0].now)
    practice_on = practice and practice_enabled()
    chosen = pick_practice(datas, datas[0].now) if practice_on else None
    images = report_images(datas)  # antes del texto: si un gráfico falla, el HTML no lo referencia
    news_on = digest_enabled()
    news = news_for_report([d.pair for d in datas], datas[0].now) if news_on else None
    subject, html, text = build_report(datas, events, practice=chosen, practice_on=practice_on, news=news,
                                       news_on=news_on)
    sent = send_email_with_retry(email, subject, html, text, images)
    try:
        telegram.send_message(text.replace("_", "/"))  # "_" rompe el Markdown de Telegram
    except Exception:
        log.exception("No se pudo enviar el reporte por Telegram")
    try:
        if hasattr(telegram, "send_album"):
            telegram.send_album(telegram_photos(images))  # los mismos gráficos del correo
    except Exception:
        log.exception("No se pudieron enviar los gráficos del reporte por Telegram")
    if chosen is not None:
        # Después del reporte: los correos de señal y de orden llegan justo detrás
        try:
            publish_practice(bus, chosen, datas[0].now)
        except Exception:
            log.exception("No se pudo publicar la operación de práctica del turno")
    return sent


def main():
    from email_alerts import EmailNotifier
    from health_check import HealthChecker
    from shared.bus import EventBus
    from telegram_alerts import TelegramNotifier

    parser = argparse.ArgumentParser(description="Reporte diario del sistema")
    parser.add_argument("--guardar", metavar="CARPETA", help="escribe reporte.html y grafico.png sin enviar")
    parser.add_argument("--enviar", action="store_true", help="envía el reporte ahora por email (y Telegram)")
    args = parser.parse_args()

    bus, checker = EventBus(), HealthChecker()
    try:
        if args.guardar:
            from econ_calendar import calendar_for_report

            datas = collect(bus, checker, review=True)
            images = report_images(datas)
            subject, html, _ = build_report(datas, calendar_for_report([d.pair for d in datas], datas[0].now))
            out = Path(args.guardar)
            out.mkdir(parents=True, exist_ok=True)
            for name, png in images.items():
                (out / f"{name}.png").write_bytes(png)
                html = html.replace(f"cid:{name}", f"{name}.png")
            (out / "reporte.html").write_text(html, encoding="utf-8")
            print(f"[v] {subject}\n    -> {out / 'reporte.html'}")
        elif args.enviar:
            # Envío manual (para probar): siempre con el repaso de las últimas 24 h
            ok = send_daily_report(EmailNotifier(), TelegramNotifier(), bus, checker, review=True, practice=False)
            print("[v] Reporte enviado" if ok else "[x] No se pudo enviar el email (ver log)")
        else:
            parser.print_help()
    finally:
        checker.close()
        bus.close()


if __name__ == "__main__":
    main()
