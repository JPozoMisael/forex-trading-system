"""Bloque Bid/Ask de las señales: qué línea de MT5 dispara cada nivel y dónde deben estar las velas."""

import pytest

from bidask import WIDE_FACTOR, bid_ask_lines, chart_marks, live_spread_pips, mt5_levels


def _sig(direction="buy", order_type="limit", pair="USD_JPY", entry=162.282, sl=161.900, tp=163.000):
    return {"pair": pair, "direction": direction, "order_type": order_type, "entry_price": entry,
            "stop_loss": sl, "take_profit": tp, "strategy_name": "practica_ob"}


def test_buy_limit_activates_when_candles_go_spread_below_entry():
    ba = mt5_levels(_sig())  # típico USD_JPY 1.2 pips
    entry = ba["niveles"][0]
    assert entry["linea"] == "ask"
    assert entry["velas"] == pytest.approx(162.270)
    # Stop y TP de una compra se tocan con el Bid: en las velas, tal cual
    assert all(x["linea"] == "bid" and x["velas"] == x["precio"] for x in ba["niveles"][1:])
    text = "\n".join(bid_ask_lines(ba))
    assert "162.270" in text and "línea ASK" in text
    assert chart_marks(ba)[0]["precio"] == pytest.approx(162.270)


def test_sell_stop_triggers_before_candles_reach_it():
    ba = mt5_levels(_sig("sell", "market", "XAU_USD", 3616.64, 3649.31, 3567.63))  # típico oro 0.50 USD
    stop = next(x for x in ba["niveles"] if x["nombre"] == "Stop")
    assert stop["linea"] == "ask" and stop["velas"] == pytest.approx(3648.81)
    tp2 = next(x for x in ba["niveles"] if x["nombre"].startswith("TP2"))
    assert tp2["velas"] == pytest.approx(3567.13)
    text = "\n".join(bid_ask_lines(ba))
    assert "3648.81" in text and "vendes al Bid" in text
    # Venta a mercado: solo se marca el stop en el gráfico
    assert [round(m["precio"], 2) for m in chart_marks(ba)] == [3648.81]


def test_live_spread_wider_than_typical_is_used_and_warned():
    ba = mt5_levels(_sig(), live_pips=1.2 * WIDE_FACTOR + 0.1)
    assert ba["ancho"] and ba["usado"] == pytest.approx(2.5)
    assert ba["niveles"][0]["velas"] == pytest.approx(162.257)
    assert any(line.startswith("⚠️") for line in bid_ask_lines(ba))
    # Spread actual menor que el típico: se usa el típico (lo prudente) y no se avisa
    calm = mt5_levels(_sig(), live_pips=0.4)
    assert calm["usado"] == pytest.approx(1.2) and not calm["ancho"]


def test_live_spread_from_quote_and_failures():
    assert live_spread_pips("EUR_USD", lambda p: {"bid": 1.1000, "ask": 1.10012}) == pytest.approx(1.2)
    assert live_spread_pips("EUR_USD", lambda p: None) is None

    def boom(p):
        raise RuntimeError("sin red")

    assert live_spread_pips("EUR_USD", boom) is None


def test_missing_prices_give_no_block():
    assert mt5_levels({"pair": "EUR_USD", "direction": "buy"}) is None
    assert bid_ask_lines(None) == [] and chart_marks(None) == []
