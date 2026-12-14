"""Bitcoin en la práctica OB: tamaño fraccionario, resultado en R, horario 24/7 y textos."""
from datetime import datetime, timedelta, timezone

import pytest

from shared.fx import contract_size, pnl_in_usd, simulated_symbol_spec, size_text
from shared.models import AccountSummary, OrderType, Signal, SignalDirection

UTC = timezone.utc
NOW = datetime(2026, 12, 12, 15, tzinfo=UTC)  # sábado


def _assess():
    from rules import evaluate_signal

    sig = Signal(pair="BTC_USD", strategy_name="practica_ob", direction=SignalDirection.BUY, confidence=0.5,
                 timestamp=NOW, entry_price=46000.0, stop_loss=45560.0, take_profit=46880.0,
                 order_type=OrderType.LIMIT, expires_at=NOW + timedelta(hours=40))
    acc = AccountSummary(balance=10000, equity=10000, unrealized_pnl=0, realized_pnl=0, open_positions_count=0,
                         currency="USD", source="simulated", day_start_equity=10000, timestamp=NOW)
    return evaluate_signal(sig, acc, simulated_symbol_spec("BTC_USD", 46800.0), [], now=NOW)


def test_tamano_y_resultado_en_r():
    a = _assess()
    assert a.approved, a.reason
    assert a.recommended_lots == pytest.approx(0.22)      # 100 USD / 440 USD = 0.227, hacia abajo
    assert a.recommended_units == 22                      # entero y mayor que cero
    assert a.risk_amount_usd == pytest.approx(0.22 * 440)  # 96.80 USD, nunca más del 1 %
    win = pnl_in_usd("BTC_USD", 880.0, a.recommended_units, 46880.0)
    loss = pnl_in_usd("BTC_USD", -440.0, a.recommended_units, 45560.0)
    assert win / a.risk_amount_usd == pytest.approx(2.0) and loss / a.risk_amount_usd == pytest.approx(-1.0)


def test_los_demas_instrumentos_no_cambian():
    assert contract_size("EUR_USD") == 100_000 and contract_size("XAU_USD") == 100
    assert pnl_in_usd("EUR_USD", 0.001, 10000, 1.1) == pytest.approx(10)
    assert size_text("EUR_USD", 10000) == "10,000 unidades" and size_text("XAU_USD", 12) == "12 onzas"


def test_cotiza_el_fin_de_semana():
    from health_check import candle_status

    assert candle_status(NOW - timedelta(hours=1), NOW, 60, "BTC_USD")["status"] == "healthy"
    assert candle_status(NOW - timedelta(hours=6), NOW, 60, "BTC_USD")["status"] == "unhealthy"
    assert candle_status(NOW - timedelta(hours=20), NOW, 60, "EUR_USD")["status"] == "n/a"


def test_textos():
    from charts import digits, display_name, move_text
    from econ_calendar import currencies
    from email_alerts import signal_message
    from smc import analysis_lines

    an = {"buy": True, "tfs": {}, "liquidez": [], "favor": [], "contra": []}
    assert "Deciden las reglas del order block" in analysis_lines("BTC_USD", an, 46000.0, by_rules=True)[-1]
    assert "Decide el modelo" in analysis_lines("EUR_USD", an, 1.1)[-1]
    assert display_name("BTC_USD") == "Bitcoin (BTC/USD)" and digits("BTC_USD") == 1
    assert move_text("BTC_USD", -440.0, signed=True) == "−440 USD" and size_text("BTC_USD", 22) == "0.22 BTC"
    assert currencies("BTC_USD") == ["USD"]
    _, body = signal_message({"pair": "BTC_USD", "direction": "buy", "strategy_name": "practica", "confidence": 0.5,
                              "entry_price": 46000.0, "stop_loss": 45560.0, "take_profit": 46880.0})
    assert "TP1: 46440.0 (440 USD · 1.0R)" in body and "pips" not in body


def test_solo_en_la_practica_ob(monkeypatch):
    """Bitcoin no tiene modelo validado: no puede entrar en produccion.activos por accidente."""
    from shared.config import followed_pairs, load_trading_config, ob_practice_pairs

    cfg = load_trading_config()
    assert "BTC_USD" in ob_practice_pairs(cfg) and "BTC_USD" not in cfg["produccion"]["activos"]
    assert followed_pairs(cfg) == ["EUR_USD", "USD_JPY", "XAU_USD", "BTC_USD"]
    assert ob_practice_pairs({"produccion": {"activos": ["EUR_USD"]}}) == ["EUR_USD"]
