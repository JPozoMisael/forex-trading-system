"""El lote para el saldo del usuario en cada señal (solo informativo)."""
from dataclasses import replace

import pytest

import email_alerts
import telegram_alerts
from shared.config import settings
from shared.fx import lot_for_risk

SIG = {"pair": "EUR_USD", "direction": "buy", "strategy_name": "practica", "confidence": 0.5,
       "entry_price": 1.1000, "stop_loss": 1.0980, "take_profit": 1.1030}


@pytest.mark.parametrize("pair,entry,sl,balance,lots,loss", [
    ("EUR_USD", 1.1000, 1.0980, 10000, 0.50, 100.0),
    ("EUR_USD", 1.1000, 1.0987, 10000, 0.76, 98.8),       # 0.769: hacia abajo
    ("USD_JPY", 160.0, 160.2, 10000, 0.80, 100.0),
    ("XAU_USD", 3700.0, 3675.0, 10000, 0.04, 100.0),
    ("BTC_USD", 46000.0, 45560.0, 10000, 0.22, 96.8),
])
def test_lote(pair, entry, sl, balance, lots, loss):
    r = lot_for_risk(pair, balance, 1.0, entry, sl)
    assert r["lots"] == lots and r["loss"] == pytest.approx(loss, abs=0.01)
    assert r["loss"] <= balance * 0.01 + 1e-6


def test_no_alcanza_o_faltan_datos():
    r = lot_for_risk("XAU_USD", 42.87, 1.0, 3700.0, 3675.0)
    assert r["lots"] == 0 and r["loss_min"] == pytest.approx(25.0)
    assert lot_for_risk("EUR_GBP", 1000, 1, 0.85, 0.84) is None    # sin conversión a USD no se inventa
    assert lot_for_risk("EUR_USD", 1000, 1, 1.1, 1.1) is None


def test_mensaje(monkeypatch):
    def body(balance):
        monkeypatch.setattr(email_alerts, "settings", replace(settings, my_balance_usd=balance, my_risk_pct=1.0))
        return email_alerts.signal_message(SIG)[1]

    assert "TU LOTE" not in body(0)
    assert "0.50 lotes" in body(10000) and "pierdes ~$100.00 · en TP2 ganas ~$150.00" in body(10000)
    assert "no alcanza" in body(42.87) and "4.7 % de tu saldo" in body(42.87)


def test_telegram_de_respaldo(monkeypatch):
    monkeypatch.setattr(email_alerts, "settings", replace(settings, my_balance_usd=10000.0, my_risk_pct=1.0))
    tg, sent = telegram_alerts.TelegramNotifier(), []
    monkeypatch.setattr(tg, "send_message", lambda t, **k: sent.append(t))
    tg.send_signal_alert(SIG)
    assert "TU LOTE" in sent[0] and "NUEVA SEÑAL" in sent[0] and "Risk Manager" in sent[0]
