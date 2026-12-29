"""
Correo de operación cerrada con el gráfico de cómo se dio: velas de antes,
durante y después, zonas de SL/TP (herramienta de posición), entrada,
salida, pips, dinero y duración, todo en hora local.

Si algo falla (BD, descarga de velas, gráfico) se envía el aviso en texto
de siempre: un problema del gráfico nunca deja al usuario sin el aviso.
"""
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

from charts import (PAGE_BG, PAGE_MUTED, PAGE_RULE, PAGE_TEXT, DOWN, GRID, SURFACE, TEXT_PRIMARY, TEXT_SECONDARY, UP, digits, display_name, duration_text,
                    move_text, plot_trade, trade_granularity)
from shared.config import GRANULARITY_MINUTES, settings
from shared.fx import quote_to_usd_rate
from shared.logger import get_logger
from shared.models import OB_PRACTICE_STRATEGY, PRACTICE_STRATEGY
from shared.targets import tp_levels
from shared.timefmt import fmt_local, zona

log = get_logger(__name__)

CONTEXT_BEFORE = 40  # velas antes de la entrada
CONTEXT_AFTER = 12   # velas después de la salida (si ya existen)
_SIDE = {"buy": "COMPRA", "sell": "VENTA"}
_REASONS = {"tp": "Take Profit", "sl": "Stop Loss", "manual": "cierre manual", "stop_out": "stop out"}


def load_order(order_id: Optional[int]) -> Optional[Dict[str, Any]]:
    """Fila de la orden (SL, TP, riesgo, lotes). None si no hay id o la BD falla."""
    if order_id is None:
        return None
    import psycopg2
    import psycopg2.extras

    try:
        conn = psycopg2.connect(settings.postgres_dsn, connect_timeout=3)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM orders WHERE id = %s", (order_id,))
                row = cur.fetchone()
                return dict(row) if row else None
        finally:
            conn.close()
    except Exception as e:
        log.warning(f"No se pudo leer la orden #{order_id}: {e}")
        return None


def trade_candles(pair: str, opened: datetime, closed: datetime, gran: str, now: datetime,
                  fetch: Optional[Callable] = None) -> pd.DataFrame:
    """Velas de `gran` alrededor de la operación (Dukascopy), solo cerradas."""
    from shared.dukascopy import fetch_mid_candles, only_closed

    fetch = fetch or fetch_mid_candles
    minutes = GRANULARITY_MINUTES[gran]
    start = opened - timedelta(minutes=minutes * CONTEXT_BEFORE * 1.6) - timedelta(days=3)
    end = min(now, closed + timedelta(minutes=minutes * CONTEXT_AFTER))
    df = fetch(pair, gran, start, end)
    if df is None or df.empty:
        return pd.DataFrame()
    df = only_closed(df, gran, now)[["open", "high", "low", "close"]].astype(float)
    before = df[df.index < pd.Timestamp(opened)].tail(CONTEXT_BEFORE)
    return pd.concat([before, df[df.index >= pd.Timestamp(opened)]])


def _ts(v) -> datetime:
    t = pd.Timestamp(v)
    return (t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")).to_pydatetime()


def _num(v) -> Optional[float]:
    return None if v is None or pd.isna(v) else float(v)


def trade_details(trade: Dict[str, Any], order: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Une el evento de cierre con la fila de la orden (SL/TP solo están en la BD)."""
    order = order or {}
    entry = float(trade["entry_price"])
    units = _num(trade.get("units")) or _num(order.get("units"))
    rate = quote_to_usd_rate(trade["pair"], entry)
    risk = _num(order.get("risk_amount"))
    pnl = _num(trade.get("pnl"))
    return {
        "pair": trade["pair"], "direction": str(trade["direction"]).lower(), "entry_price": entry,
        "exit_price": _num(trade.get("exit_price")), "stop_loss": _num(order.get("stop_loss")),
        "take_profit": _num(order.get("take_profit")), "opened_at": _ts(trade["opened_at"]),
        "closed_at": _ts(trade["closed_at"]), "duration_minutes": _num(trade.get("duration_minutes")),
        "pnl": pnl, "exit_reason": str(trade.get("exit_reason") or "").lower(),
        "money_per_unit": units * rate if units and rate else None,
        "r": pnl / risk if pnl is not None and risk else (_num(trade.get("roi_pct")) or 0) / 100 or None,
        "lots": _num(order.get("volume_lots")), "strategy": trade.get("strategy_name") or order.get("strategy_name"),
        "confidence": _confidence(order),
    }


def _confidence(order: Dict[str, Any]) -> Optional[float]:
    """Confianza de la señal que abrió la orden (metadata.signal.confidence), si está."""
    meta = order.get("metadata") or {}
    if isinstance(meta, str):
        import json

        try:
            meta = json.loads(meta)
        except ValueError:
            return None
    conf = ((meta or {}).get("signal") or {}).get("confidence")
    return float(conf) if isinstance(conf, (int, float)) else None


TF_WORDS = {"M5": "5 minutos", "M15": "15 minutos", "H1": "1 hora", "H4": "4 horas", "D": "1 día"}


def entry_context_lines(ctx: Optional[Dict[str, Any]], chart_gran: Optional[str]) -> List[str]:
    """
    Qué se veía al entrar (el análisis guardado de la señal, sin el encabezado ni la
    nota final) y en qué temporalidades se mira: la del modelo y la del gráfico.
    """
    model_tf = TF_WORDS.get(settings.candle_granularity.upper(), settings.candle_granularity)
    lines = ["", f"⏱️ El modelo decide con velas de {model_tf}"
             + (f"; el gráfico usa velas de {TF_WORDS.get(chart_gran, chart_gran)} para ver el detalle."
                if chart_gran and chart_gran.upper() != settings.candle_granularity.upper() else ".")]
    saved = ((ctx or {}).get("analisis") or {}).get("lineas") or []
    body = [x for x in saved if x and not x.startswith(("📐", "🤖"))]
    if body:
        lines += ["", "📐 AL ENTRAR (análisis guardado de la señal):"] + body
    else:
        lines.append("Sin análisis de entrada guardado para esta operación (se guarda desde el 2026-12-10).")
    return lines


def best_r(t: Dict[str, Any], candles: pd.DataFrame) -> Optional[float]:
    """Lo más lejos que llegó a favor, en R, entre la apertura y el cierre (sin la vela del cierre: es un mínimo)."""
    entry, sl = t["entry_price"], t["stop_loss"]
    if sl is None or sl == entry or candles.empty:
        return None
    win = candles[(candles.index >= t["opened_at"]) & (candles.index < t["closed_at"])]
    if win.empty:
        return None
    move = float(win["high"].max()) - entry if t["direction"] == "buy" else entry - float(win["low"].min())
    return max(0.0, move / abs(entry - sl))


def best_r_text(t: Dict[str, Any]) -> Optional[str]:
    """Para las cerradas en el stop: cuánto avanzó hacia los TP antes de devolverse."""
    best, levels = t.get("mejor_r"), tp_levels(t["entry_price"], t["stop_loss"], t["take_profit"])
    if t["exit_reason"] != "sl" or best is None or not levels:
        return None
    tocado = "tocó TP1" if best >= levels[0][1] else "no llegó a TP1"
    return f"al menos {best:.1f}R a favor ({best / levels[1][1] * 100:.0f} % del camino a TP2; {tocado})"


def build_trade_email(t: Dict[str, Any], has_chart: bool,
                      ctx: Optional[Dict[str, Any]] = None) -> Tuple[str, str, str]:
    """(asunto, html, texto) de una operación cerrada, explicada en palabras. `ctx`: análisis de entrada guardado."""
    pair, d = t["pair"], digits(t["pair"])
    buy = t["direction"] == "buy"
    side = _SIDE.get(t["direction"], t["direction"].upper())
    entry, exit_p, sl, tp, pnl = t["entry_price"], t["exit_price"], t["stop_loss"], t["take_profit"], t["pnl"]
    move = (exit_p - entry) * (1 if buy else -1) if exit_p is not None else 0.0
    won = (pnl if pnl is not None else move) >= 0
    reason = _REASONS.get(t["exit_reason"], t["exit_reason"] or "cierre")
    money = f"{'+' if won else '−'}${abs(pnl):,.2f}" if pnl is not None else "n/d"
    r_txt = f"{t['r']:+.2f} R" if t.get("r") is not None else "-"
    dur = duration_text(t["duration_minutes"]) if t.get("duration_minutes") is not None else "-"

    practice = t.get("strategy") == PRACTICE_STRATEGY
    ob_practice = t.get("strategy") == OB_PRACTICE_STRATEGY
    tag = "Práctica · " if practice else ("Práctica OB · " if ob_practice else "")
    from msg_links import tag as color_tag

    subject = (f"{color_tag(pair)} [{tag}{'Operación ganadora' if won else 'Operación cerrada con pérdida'}] "
               f"{display_name(pair)} {side} · {reason} · {money} ({move_text(pair, move, signed=True)})")
    esperaba = "subiera" if buy else "bajara"
    hizo = ("subió" if exit_p > entry else "bajó") if exit_p is not None else "se movió"
    who = ("Como práctica del reporte, el sistema abrió" if practice else
           "Como práctica de order block, se llenó la orden limitada de" if ob_practice else "El modelo abrió")
    story = (f"{who} una {side} de {display_name(pair)} el {fmt_local(t['opened_at'])} a {entry:.{d}f}, "
             f"esperando que el precio {esperaba}. El precio {hizo} y la operación se cerró por {reason} el "
             f"{fmt_local(t['closed_at'])} a {exit_p:.{d}f}" if exit_p is not None else "")
    story += f", {'ganando' if won else 'perdiendo'} {money.lstrip('+−')} ({move_text(pair, move)}). Duró {dur}."
    if t["exit_reason"] == "sl":
        story += (" Perder en el Stop Loss es lo previsto: se pierde solo lo que se decidió arriesgar (1 R, el 1 % "
                  "de la cuenta), nunca más.")
    elif t["exit_reason"] == "tp":
        story += " Llegó al objetivo: la ganancia es mayor que lo que se arriesgaba."
    story += " Una operación sola no dice si el modelo funciona: eso se ve con muchas, a lo largo de meses."

    def px(v):
        return f"{v:.{d}f}" if v is not None else "-"

    rows = ([("Señal recibida", fmt_local(t["signal_time"]))] if t.get("signal_time") is not None else []) + [
            ("Dirección", side), ("Entrada", f"{px(entry)} · {fmt_local(t['opened_at'])}"),
            ("Salida", f"{px(exit_p)} · {fmt_local(t['closed_at'])} ({reason})"),
            ("Stop Loss", f"{px(sl)} ({move_text(pair, sl - entry)} de la entrada)" if sl is not None else "-"),
            ("Take Profit", f"{px(tp)} ({move_text(pair, tp - entry)} de la entrada)" if tp is not None else "-"),
            ("Resultado", f"{money} · {move_text(pair, move, signed=True)} · {r_txt}"),
            ("Duración", dur), ("Tamaño", f"{t['lots']:.2f} lotes" if t.get("lots") else "-")]
    if sl is not None and tp is not None and sl != entry:
        rows.insert([k for k, _ in rows].index("Resultado"), ("Riesgo / Beneficio", f"1 : {abs(tp - entry) / abs(entry - sl):.2f}"))

    best = best_r_text(t)
    if best:
        rows.append(("Antes del stop llegó a", best))

    footer = f"Horas: {zona()}. Modo simulación (DRY_RUN): no se arriesga dinero real."
    context = entry_context_lines(ctx, t.get("chart_gran"))
    if t.get("notas"):
        context = ["", "📝 LO QUE MUESTRA EL GRÁFICO (los números están dibujados):"] + t["notas"] + context
    text = "\n".join([subject, "", story, ""] + [f"{k}: {v}" for k, v in rows] + context + ["", footer])
    color = UP if won else DOWN
    trs = "".join(f"<tr><td style='padding:4px 10px;color:{PAGE_MUTED};border-bottom:1px solid {PAGE_RULE}'>{k}</td>"
                  f"<td style='padding:4px 10px;border-bottom:1px solid {PAGE_RULE}'>{v}</td></tr>" for k, v in rows)
    html = f"""<html><body style="font-family:Arial,Helvetica,sans-serif;color:{PAGE_TEXT};background:{PAGE_BG};max-width:900px">
<h1 style="font-size:19px;margin:0 0 6px">{display_name(pair)} · {side} cerrada · <span style="color:{color}">{money}</span></h1>
<p style="font-size:13px;margin:0 0 10px">{story}</p>
{'<img src="cid:operacion" alt="Gráfico de la operación" style="width:100%;max-width:900px">' if has_chart else ''}
{'<img src="cid:temporalidades" alt="La operación en varias temporalidades" style="width:100%;max-width:900px">' if t.get("con_temporalidades") else ''}
<table style="border-collapse:collapse;font-size:13px;margin-top:8px">{trs}</table>
<pre style="font-family:Arial,Helvetica,sans-serif;white-space:pre-wrap;font-size:13px">{escape(chr(10).join(context).strip())}</pre>
<p style="font-size:12px;color:{PAGE_MUTED}">{footer}</p>
</body></html>"""
    return subject, html, text


def _trade_chart(t: Dict[str, Any], now: datetime, fetch: Optional[Callable]) -> Dict[str, bytes]:
    """
    {"operacion": png, "temporalidades": png} con el gráfico detallado (trade_chart.py). Si el detallado
    falla, el gráfico simple de siempre; {} si no hay velas o falla todo.
    """
    try:
        minutes = t["duration_minutes"] or (t["closed_at"] - t["opened_at"]).total_seconds() / 60
        gran = trade_granularity(minutes)
        t["chart_gran"] = gran
        candles = trade_candles(t["pair"], t["opened_at"], t["closed_at"], gran, now, fetch=fetch)
        t["mejor_r"] = best_r(t, candles)
        if len(candles) >= 5:
            try:
                from trade_chart import detailed_images

                out = detailed_images(t, candles, gran, now, fetch=fetch)
                t["notas"] = out.pop("notas", [])
                t["con_temporalidades"] = "temporalidades" in out
                return out
            except Exception:
                log.exception("No se pudo dibujar el gráfico detallado; se envía el simple")
                t["notas"], t["con_temporalidades"] = [], False
            return {"operacion": plot_trade(t["pair"], candles, gran, t)}
        log.warning(f"Sin velas para dibujar la operación de {t['pair']}; se envía sin gráfico.")
    except Exception:
        log.exception("No se pudo dibujar la operación; se envía sin gráfico")
    return {}


def send_trade_report(email, trade: Dict[str, Any], now: Optional[datetime] = None,
                      load: Callable = load_order, fetch: Optional[Callable] = None, telegram=None,
                      load_ctx: Optional[Callable] = None, channel=None) -> bool:
    """
    Operación cerrada con gráfico por correo y, si se pasa `telegram`, también
    por Telegram (el mismo gráfico y la misma explicación). El gráfico se arma
    una vez. Si no se puede armar, el aviso en texto de siempre. Un canal que
    falla no impide el otro. Devuelve si salió el correo.
    """
    want_email = email is not None and settings.enable_email_trades
    want_tg = telegram is not None and settings.enable_telegram_trades
    if not (want_email or want_tg):
        return False
    now = now or datetime.now(timezone.utc)
    try:
        order = load(trade.get("order_id"))
        t = trade_details(trade, order)
        images = _trade_chart(t, now, fetch)
        ctx = None
        try:
            if load_ctx is None:
                from smc import load_context as load_ctx
            ctx = load_ctx(order)
        except Exception:
            log.exception("No se pudo leer el análisis de entrada; se envía sin él")
        from msg_links import order_signal_time

        t["signal_time"] = order_signal_time(order)
        subject, html, text = build_trade_email(t, has_chart=bool(images), ctx=ctx)
    except Exception:
        log.exception("No se pudo armar el aviso de la operación; se envía el aviso en texto")
        for target in ([email] if want_email else []) + ([telegram] if want_tg else []):
            try:
                target.send_trade_closed_alert(trade)
            except Exception:
                log.exception("No se pudo enviar el aviso en texto de la operación")
        return False
    # Telegram primero (el correo puede tardar si hay que reintentarlo), como respuesta a la señal; después
    # el canal de compañeros (channel.py), con su propio enlace a la señal publicada allí
    for telegram in [telegram if want_tg else None, channel if settings.enable_telegram_trades else None]:
        if telegram is None:
            continue
        try:
            from msg_links import order_signal_key, recall

            reply = recall(getattr(telegram, "links", None), order_signal_key(order))
            kw = {"reply_to": reply} if reply else {}
            from signal_chart import send_hd

            if "operacion" in images:
                telegram.send_photo(images["operacion"], text, **kw)
                send_hd(telegram, images["operacion"], f"{t['pair']}_operacion_4k.png",
                        getattr(telegram, "last_message_id", None))
            else:
                telegram.send_message(text, markdown=False, **kw)
            if "temporalidades" in images:
                telegram.send_photo(images["temporalidades"],
                                    f"{display_name(t['pair'])} · la operación en diario, 4 horas, 1 hora y 15 minutos")
                send_hd(telegram, images["temporalidades"], f"{t['pair']}_temporalidades_4k.png",
                        getattr(telegram, "last_message_id", None))
        except Exception:
            log.exception("No se pudo enviar la operación por Telegram")
    sent = False
    if want_email:
        try:
            sent = email.send_html(subject, html, text, images=images)
        except Exception:
            log.exception("No se pudo enviar el correo de la operación")
    return sent
