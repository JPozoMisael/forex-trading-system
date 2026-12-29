"""Seguimiento en sombra de las señales rechazadas por el cupo."""

from datetime import datetime, timedelta, timezone

import pytest

from shadow import kind_of, shadow_lines, shadow_note, shadow_outcome, shadow_rows

T0 = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)


def _c(i, high, low):
    return {"timestamp": T0 + timedelta(minutes=5 * (i + 1)), "high": high, "low": low}


def _sig(**kw):
    base = {"pair": "EUR_USD", "direction": "buy", "order_type": "market", "entry_price": 1.1000,
            "timestamp": T0.isoformat(), "strategy_name": "ML_LightGBM", "confidence": 0.55}
    return {**base, **kw}


def test_kinds():
    assert kind_of("Límite de posiciones abiertas alcanzado (3/3)") == "limite"
    assert kind_of("Ya existe una posición activa para el par EUR_USD") == "par_ocupado"
    assert kind_of("Spread demasiado alto (5.0 > 3 pips)") is None
    assert "sombra" in shadow_note("Límite de posiciones abiertas alcanzado (3/3)")
    assert shadow_note("Señal expirada (vela de 10:00 UTC)") == ""


def test_market_buy_hits_tp_with_simulator_rules():
    # Entrada a 1.1000 + medio spread (0.5 pips): R del TP = (1.1030 − 1.10005) / (1.10005 − 1.0980)
    candles = [_c(0, 1.1010, 1.0995), _c(1, 1.1031, 1.1001)]
    res = shadow_outcome(_sig(), 1.0980, 1.1030, candles)
    assert res["res"] == "tp"
    assert res["r"] == pytest.approx((1.1030 - 1.10005) / (1.10005 - 1.0980))


def test_stop_wins_when_both_in_same_candle():
    res = shadow_outcome(_sig(), 1.0980, 1.1030, [_c(0, 1.1035, 1.0975)])
    assert res == {"res": "sl", "r": -1.0, "fin": T0 + timedelta(minutes=5)}


def test_sell_limit_fill_then_only_stop_counts_on_fill_candle():
    sig = _sig(direction="sell", order_type="limit", entry_price=1.1050,
               expires_at=(T0 + timedelta(hours=2)).isoformat())
    # Vela 0 no llega (bid = máx − medio spread < 1.1050); vela 1 llena y toca el TP: no cuenta; vela 2 cobra
    candles = [_c(0, 1.1050, 1.1040), _c(1, 1.1056, 1.1019), _c(2, 1.1030, 1.1019)]
    res = shadow_outcome(sig, 1.1070, 1.1020, candles)
    assert res["res"] == "tp" and res["fin"] == candles[2]["timestamp"]
    assert res["r"] == pytest.approx(1.5)


def test_limit_not_filled_before_expiry_and_still_open():
    sig = _sig(order_type="limit", entry_price=1.0950, expires_at=(T0 + timedelta(minutes=12)).isoformat())
    candles = [_c(i, 1.1010, 1.0990) for i in range(5)]
    assert shadow_outcome(sig, 1.0930, 1.0990, candles)["res"] == "no_llenó"
    # Sin vencer todavía: sigue esperando
    assert shadow_outcome(sig, 1.0930, 1.0990, candles[:1], now=T0 + timedelta(minutes=6))["res"] == "abierta"
    # Sin SL/TP: no se puede seguir
    assert shadow_outcome(_sig(), None, 1.1030, candles)["res"] == "sin_datos"


def test_rows_and_lines_compare_with_opened():
    events = [
        {"reason": "Límite de posiciones abiertas alcanzado (3/3)", "strategy_name": "practica_ob", "pair": "EUR_USD",
         "metadata": {"signal": _sig(strategy_name="practica_ob"), "stop_loss": 1.0980, "take_profit": 1.1030}},
        {"reason": "Ya existe una posición activa para el par EUR_USD", "strategy_name": "ML_LightGBM",
         "pair": "EUR_USD", "metadata": {"signal": _sig(), "stop_loss": 1.0980, "take_profit": 1.1030}},
        {"reason": "Spread demasiado alto", "strategy_name": "ML_LightGBM", "pair": "EUR_USD",
         "metadata": {"signal": _sig()}},
    ]
    rows = shadow_rows(events, lambda pair, ts: [_c(0, 1.1031, 1.0999)])
    assert [(r["tipo"], r["motivo"], r["res"]) for r in rows] == [("práctica OB", "limite", "tp"),
                                                                    ("modelo", "par_ocupado", "tp")]
    text = "\n".join(shadow_lines(rows, {"práctica OB": [-1.0, 1.5]}))
    assert "Práctica OB: 1 rechazadas (1 por el límite de posiciones)" in text
    assert "acierta 100 %" in text and "Las que sí se abrieron: 2 cerradas · acierta 50 % · +0.25 R" in text
    assert "Aún no hay" in shadow_lines([])[1]
