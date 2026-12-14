"""Los 3 TP de cada señal: niveles, hasta cuál llega una operación, mensajes y balance."""
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from shared.targets import tp_levels, tp_reached

T0 = datetime(2026, 12, 14, 13, tzinfo=timezone.utc)


def _c(*hl):
    return [{"timestamp": T0 + timedelta(hours=i), "high": h, "low": l} for i, (h, l) in enumerate(hl)]


@pytest.mark.parametrize("entry,sl,tp,expected", [
    (100, 90, 115, [(110, 1), (115, 1.5), (130, 3)]),   # compra 1.5R
    (100, 110, 80, [(90, 1), (80, 2), (70, 3)]),        # venta 2R
    (100, 90, 110, [(105, 0.5), (110, 1), (130, 3)]),   # objetivo de 1R: siguen en orden
    (100, 90, 130, [(110, 1), (130, 3), (140, 4)]),
])
def test_niveles(entry, sl, tp, expected):
    assert [(round(p, 6), round(r, 6)) for p, r in tp_levels(entry, sl, tp)] == expected


def test_niveles_incoherentes():
    assert tp_levels(100, None, 115) == [] and tp_levels(100, 100, 115) == [] and tp_levels(100, 105, 115) == []


def test_hasta_que_tp_llega():
    assert tp_reached(_c((111, 99), (105, 89)), 100, 90, 115) == (1, True)     # tocó TP1 y se devolvió
    assert tp_reached(_c((116, 99), (131, 110)), 100, 90, 115) == (3, False)   # siguió después de TP2
    assert tp_reached(_c((116, 89),), 100, 90, 115) == (0, True)               # misma vela: cuenta el stop
    assert tp_reached(_c((101, 89), (101, 79), (111, 90)), 100, 110, 80) == (2, True)  # venta
    assert tp_reached(_c((116, 99), (105, 99)), 100, 90, 115, fill_candle=T0) == (0, False)


def test_mensaje_trae_los_tres_tp():
    from email_alerts import signal_message

    _, body = signal_message({"pair": "EUR_USD", "direction": "buy", "strategy_name": "practica", "confidence": 0.4,
                              "entry_price": 1.1000, "stop_loss": 1.0980, "take_profit": 1.1030})
    assert "TP1: 1.10200" in body and "TP2: 1.10300" in body and "TP3: 1.10600" in body
    assert [x for x in body.split("\n") if "aquí cierra el sistema" in x][0].startswith("TP2")


def test_telegram_de_respaldo_trae_los_tres_tp(monkeypatch):
    from telegram_alerts import TelegramNotifier

    tg, sent = TelegramNotifier(), []
    monkeypatch.setattr(tg, "send_message", lambda t, **k: sent.append(t))
    tg.send_signal_alert({"pair": "EUR_USD", "direction": "sell", "entry_price": 1.1, "stop_loss": 1.102, "take_profit": 1.097})
    assert "TP1:* `1.09800`" in sent[0] and "TP3:* `1.09400`" in sent[0]


def test_cierre_en_stop_dice_hasta_donde_llego():
    from trade_report import best_r, best_r_text

    t = {"entry_price": 100.0, "stop_loss": 90.0, "take_profit": 115.0, "direction": "buy", "exit_reason": "sl",
         "opened_at": T0, "closed_at": T0 + timedelta(hours=2)}
    df = pd.DataFrame(_c((105, 99), (114, 100), (200, 89))).set_index("timestamp")
    t["mejor_r"] = best_r(t, df)
    assert t["mejor_r"] == pytest.approx(1.4)  # la vela del cierre no cuenta
    assert "93 % del camino a TP2; tocó TP1" in best_r_text(t)
    assert best_r_text({**t, "exit_reason": "tp"}) is None


def test_balance_por_tp():
    from weekly_balance import tp_balance_lines, tp_outcomes

    base = {"strategy_name": "practica", "entry_price": 100.0, "stop_loss": 90.0, "take_profit": 115.0,
            "opened_at": T0, "order_type": "market"}
    orders = [{**base, "r_multiple": -1.0, "v": _c((111, 99), (100, 89))},
              {**base, "r_multiple": 1.5, "v": _c((116, 99), (100, 89))}]
    text = "\n".join(tp_balance_lines(tp_outcomes(orders, lambda o: o["v"])))
    assert "Práctica (2): TP1 100 % (+1.00 R) · TP2 50 % (+0.25 R) · TP3 0 % (-1.00 R)" in text
    assert "De 1 perdedoras, 1 habían tocado TP1" in text
    assert "Aún no hay operaciones" in "\n".join(tp_balance_lines([]))
