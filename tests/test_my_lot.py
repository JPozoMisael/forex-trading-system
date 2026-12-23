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


# --- Recomendación de cuenta (config.yaml, recomendacion_cuenta) ---
from datetime import datetime, timezone

CFG = {"recomendacion_cuenta": {"real_desde": "2027-02-09", "estrategias_real": ["ml"]}}
ANTES = datetime(2026, 12, 23, tzinfo=timezone.utc)
DESPUES = datetime(2027, 3, 1, tzinfo=timezone.utc)


def test_cuenta_demo_y_real(monkeypatch):
    monkeypatch.setattr(email_alerts, "settings", replace(settings, my_balance_usd=0.0))
    ml = dict(SIG, strategy_name="ml")
    assert email_alerts.account_advice(ml, DESPUES, CFG)[0] == "REAL"
    c, m = email_alerts.account_advice(ml, ANTES, CFG)
    assert c == "DEMO" and "pausa" in m
    c, m = email_alerts.account_advice(SIG, DESPUES, CFG)          # práctica: sin evidencia
    assert c == "DEMO" and "evidencia" in m
    assert email_alerts.account_advice(dict(SIG, strategy_name="prueba"), DESPUES, CFG)[0] == "DEMO"


def test_cuenta_fail_closed(monkeypatch):
    monkeypatch.setattr(email_alerts, "settings", replace(settings, my_balance_usd=42.87, my_risk_pct=1.0))
    oro = {"pair": "XAU_USD", "strategy_name": "ml", "entry_price": 3700.0, "stop_loss": 3675.0}
    c, m = email_alerts.account_advice(oro, DESPUES, CFG)          # el lote mínimo no cabe
    assert c == "DEMO" and "lote mínimo" in m
    assert email_alerts.account_advice(SIG, DESPUES, {})[0] == "DEMO"  # sin la regla → DEMO


def test_cuenta_en_los_mensajes_y_config_real(monkeypatch):
    monkeypatch.setattr(email_alerts, "settings", replace(settings, my_balance_usd=0.0))
    # config.yaml real: hoy ninguna estrategia tiene evidencia → siempre DEMO
    assert email_alerts.account_advice(dict(SIG, strategy_name="ml"), DESPUES)[0] == "DEMO"
    assert "CUENTA RECOMENDADA: DEMO" in email_alerts.signal_message(SIG)[1]
    tg, sent = telegram_alerts.TelegramNotifier(), []
    monkeypatch.setattr(tg, "send_message", lambda t, **k: sent.append(t))
    tg.send_signal_alert(SIG)
    assert "Cuenta recomendada:* *DEMO*" in sent[0]
