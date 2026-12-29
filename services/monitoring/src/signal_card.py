"""
Tarjeta corta de cada señal (pedido del usuario el 2026-12-29: "me aburro de ver tanta información sobre las
velas; quiero algo puntual, resumido y claro"). Unas 8-10 líneas con lo necesario para poner la orden y
decidir. Va de pie del gráfico en Telegram y arriba del correo; el detalle completo (Bid/Ask, temporalidades,
order blocks, Fibonacci, soportes…) va en un segundo mensaje de Telegram como respuesta y debajo en el correo.
Todo se sigue guardando en signal_context para la revisión de febrero: esto solo cambia lo que se lee.
"""
from typing import Any, Dict, List, Optional

import pandas as pd

from charts import digits, display_name, move_text
from msg_links import tag
from shared.targets import tp_levels

SIDE = {"buy": "COMPRA", "sell": "VENTA"}
KIND = {"practica": "práctica", "prueba": "prueba", "practica_ob": "práctica OB", "ML_LightGBM": "modelo"}
DETAIL_HINT = "📚 Contexto abajo · análisis completo en el correo."


def _num(v) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) else None


def _why(sig: Dict[str, Any], smc_an: Optional[Dict[str, Any]]) -> List[str]:
    """Por qué en una línea, y lo que hay a favor y en contra según el análisis por temporalidad."""
    strategy = sig.get("strategy_name") or ""
    meta = sig.get("metadata") or {}
    lines = []
    if strategy == "practica_ob":
        ob = meta.get("ob") or {}
        lines.append(f"Por qué: order block {ob.get('dir', '')} sin tocar de 1 h"
                     + (", a favor de la tendencia de 4 h" if meta.get("tendencia_h4") not in (None, "-") else "")
                     + ".")
    elif strategy == "prueba":
        lines.append("Por qué: operación de prueba para revisar el circuito.")
    elif _num(sig.get("confidence")) is not None:
        conf = float(sig["confidence"]) * 100
        lines.append(f"Por qué: el modelo da {conf:.0f} % de llegar al objetivo antes que al stop"
                     + (" (no llega al umbral: es práctica)." if strategy == "practica" else "."))
    if smc_an:
        if smc_an.get("favor"):
            lines.append("✅ A favor: " + ", ".join(smc_an["favor"][:3]))
        if smc_an.get("contra"):
            lines.append("⚠️ En contra: " + ", ".join(smc_an["contra"][:3]))
    return lines


def signal_card(sig: Dict[str, Any], ba: Optional[Dict[str, Any]] = None, smc_an: Optional[Dict[str, Any]] = None,
                candles: Optional[pd.DataFrame] = None, marks: Optional[Dict[str, Any]] = None,
                cuenta: Optional[str] = None, lot: Optional[Dict[str, Any]] = None) -> List[str]:
    """Las líneas de la tarjeta. `ba`: bidask.mt5_levels; `lot`: shared.fx.lot_for_risk con el saldo del usuario."""
    pair = sig.get("pair") or ""
    dg = digits(pair)
    buy = str(sig.get("direction", "")).lower() == "buy"
    limit = str(sig.get("order_type") or "market").lower() == "limit"
    entry, sl, tp = _num(sig.get("entry_price")), _num(sig.get("stop_loss")), _num(sig.get("take_profit"))
    head = [f"{tag(pair)} {SIDE['buy' if buy else 'sell']}{' LIMITADA' if limit else ''} · {display_name(pair)}"]
    kind = KIND.get(sig.get("strategy_name") or "")
    head[0] += (f" · {kind}" if kind else "") + (f" · {cuenta}" if cuenta else "")
    lines = list(head)

    if entry is not None:
        first = f"Entrada {entry:.{dg}f}" + ("" if limit else " (a mercado)")
        if sl is not None:
            first += f" · Stop {sl:.{dg}f} ({move_text(pair, sl - entry, signed=True)})"
        lines.append(first)
        targets = tp_levels(entry, sl, tp) if sl is not None else []
        for i, (p, r) in enumerate(targets, 1):
            lines.append(f"TP{i} {p:.{dg}f} ({move_text(pair, p - entry, signed=True)} · {round(r, 1):g}R)"
                         + (" ← aquí cierra el sistema" if i == 2 else ""))
        if not targets and tp is not None:
            r = abs(tp - entry) / abs(entry - sl) if sl is not None and sl != entry else None
            lines.append(f"Objetivo {tp:.{dg}f} ({move_text(pair, tp - entry, signed=True)}"
                         + (f" · {r:.1f}R" if r else "") + ")")
    if lot:
        lines.append(f"Tu lote: {lot['lots']:.2f} · en el stop pierdes ~${lot['loss']:,.2f}" if lot["lots"] > 0 else
                     f"Tu lote: no alcanza (0.01 perdería ${lot['loss_min']:,.2f}): mejor no tomarla.")

    # Lo que hay que hacer en MetaTrader
    if ba:
        if ba.get("vence_mt5"):
            lines.append(f"⌛ MT5: Vencimiento → {ba['vence_mt5']} (hora XM)")
        for x in ba["niveles"]:
            if x["linea"] != "ask" or ba["spread"] <= 0:
                continue
            if x["nombre"] == "Entrada" and limit:
                lines.append(f"👁 Se activa con las velas en ≈ {x['velas']:.{dg}f} (línea Ask)")
            elif x["nombre"] == "Stop":
                lines.append(f"👁 El stop salta con las velas en ≈ {x['velas']:.{dg}f} (línea Ask)")
        if ba.get("ancho") and ba.get("actual"):
            lines.append(f"⚠️ Spread {ba['actual'] / ba['tipico']:.1f}× lo normal: mejor esperar a que baje.")
    if marks:
        if marks.get("alarma_mercado"):
            lines.append("⚡ Alarma de mercado activa: movimiento o spread anormal en la última hora.")
        for t in (marks.get("noticia_alta") or [])[:1]:
            lines.append(f"📰 Noticia de impacto alto: {t}")

    why = _why(sig, smc_an)
    if why:
        lines += [""] + why
    if limit and entry is not None and candles is not None and not candles.empty:
        close = float(candles["close"].iloc[-1])
        if abs(close - entry) > 1e-12:
            lines.append(f"Ahora {close:.{dg}f} · faltan {move_text(pair, abs(close - entry))} para la entrada.")
    return lines


ARROW = {"alcista": "↑", "bajista": "↓"}
TF_SHORT = {"D": "Diario", "H4": "4 h", "H1": "1 h", "M15": "15 min", "M5": "5 min"}


def context_lines(sig: Dict[str, Any], an: Optional[Dict[str, Any]] = None, ba: Optional[Dict[str, Any]] = None,
                  fib: Optional[list] = None) -> List[str]:
    """
    Segundo mensaje de Telegram: el contexto en ~7 líneas SIN repetir la tarjeta (pedido del usuario: el detalle
    de 50 líneas "sigue siendo mucho texto"). El análisis completo sigue en el correo y en signal_context.
    """
    pair = sig.get("pair") or ""
    dg = digits(pair)
    entry = _num(sig.get("entry_price"))
    lines = [f"📚 CONTEXTO · {display_name(pair)}"]
    if an and an.get("tfs"):
        lines.append("Tendencia: " + " · ".join(f"{TF_SHORT.get(g, g)} {ARROW.get(t['tendencia'], '↕')}"
                                                for g, t in an["tfs"].items()))
        if an.get("ob_favor"):
            g, ob = an["ob_favor"]
            lines.append(f"Entra en: OB {ob['dir']} de {TF_SHORT.get(g, g)} {ob['bottom']:.{dg}f}–{ob['top']:.{dg}f}"
                         f" ({'ya tocado' if ob.get('tocado') else 'sin tocar'})")
        if entry is not None:
            liq = [x for x in an.get("liquidez") or [] if x.get("estado") == "pendiente"]
            up = min((x for x in liq if x["precio"] > entry), key=lambda x: x["precio"], default=None)
            down = max((x for x in liq if x["precio"] < entry), key=lambda x: x["precio"], default=None)
            parts = [f"arriba {up['precio']:.{dg}f}" for _ in [0] if up] + \
                    [f"abajo {down['precio']:.{dg}f}" for _ in [0] if down]
            if parts:
                lines.append("Liquidez más cercana: " + " · ".join(parts))
            x = an.get("objetivo_liquidez")
            if x:
                lines.append(f"Objetivo natural: {x['nombre']} {x['precio']:.{dg}f} "
                             f"({move_text(pair, x['precio'] - entry, signed=True)})")
    for g, r in fib or []:
        if g in ("H4", "D") and r:
            where = (f"en el {r['ratio'] * 100:.0f} %" if 0 <= r["ratio"] <= 1 else "fuera del movimiento")
            lines.append(f"Fibonacci {TF_SHORT.get(g, g)}: entrada {where}"
                         + (" (zona 50–61.8 %)" if r["zona"] == "dorada" else "")
                         + (" · a favor" if r.get("a_favor") else ""))
            break
    if ba and ba.get("actual") is not None:
        lines.append(f"Spread ahora {move_text(pair, ba['actual'] * _pip(pair))} (típico "
                     f"{move_text(pair, ba['tipico'] * _pip(pair))})")
    lines.append("📧 El análisis completo (todas las temporalidades y order blocks) va en el correo.")
    return lines


def _pip(pair: str) -> float:
    from shared.fx import get_pip_size

    return get_pip_size(pair)
