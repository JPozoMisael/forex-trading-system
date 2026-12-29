"""Alarmas en tiempo real: movimiento anormal, salto de apertura, spread, vigía de noticias y marcas."""

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

import live_alerts as la

NOW = datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc)  # 9:00 a. m. de Nueva York


def _m1(n=26 * 60, step=0.0002, spread=0.3, end=NOW, last=None, gap_at=None):
    """Velas de 1 min de EUR_USD que oscilan `step`; `last`: (rango, cambio) de los últimos 10 min."""
    idx = pd.date_range(end=pd.Timestamp(end) - pd.Timedelta(minutes=1), periods=n, freq="1min")
    rng = np.random.default_rng(1)
    close = 1.1 + np.cumsum(rng.choice([-1, 1], n) * step / 4)
    df = pd.DataFrame({"open": close, "close": close, "high": close + step / 2, "low": close - step / 2,
                       "spread_pips": spread}, index=idx)
    if last:
        size, change = last
        tail = df.index[-10:]
        start = float(df.loc[tail[0], "open"])
        path = np.linspace(start, start + change, 10)
        df.loc[tail, "open"] = path
        df.loc[tail, "close"] = path
        df.loc[tail, "high"] = path + size / 2
        df.loc[tail, "low"] = path - size / 2
    return df


def test_normal_market_gives_no_alarm():
    assert la.market_check("EUR_USD", _m1(), NOW, 4.0) is None


def test_abnormal_move_alarm_and_text():
    a = la.market_check("EUR_USD", _m1(last=(0.0030, 0.0035)), NOW, 4.0)
    assert a["movimiento"] and not a["spread_alto"] and a["veces"] >= 4
    text = la.market_text(a)
    assert "ALARMA DE MERCADO" in text and "+35.0 pips en 10 min" in text and "no cambia nada" in text


def test_small_move_below_minimum_is_ignored():
    # 4 veces lo normal pero menos de 10 pips: hora muerta, no se avisa
    quiet = _m1(step=0.00002, last=(0.0004, 0.0004))
    assert la.market_check("EUR_USD", quiet, NOW, 4.0) is None


def test_spread_alarm_but_not_at_rollover():
    df = _m1()
    df.loc[df.index[-3:], "spread_pips"] = 3.0  # 10× la mediana y más del doble del típico (1.0)
    a = la.market_check("EUR_USD", df, NOW, 4.0)
    assert a["spread_alto"] and not a["movimiento"]
    roll = NOW.replace(hour=22, minute=5)  # 5:05 p. m. de Nueva York: cambio de día
    df_roll = _m1(end=roll)
    df_roll.loc[df_roll.index[-3:], "spread_pips"] = 3.0
    assert la.market_check("EUR_USD", df_roll, roll, 4.0) is None


def test_stale_data_means_market_closed():
    assert la.market_check("EUR_USD", _m1(end=NOW - timedelta(hours=1)), NOW, 4.0) is None


def test_opening_gap_alarm():
    df = _m1()
    # Mercado cerrado 50 h y reabre hace 8 min con un salto de 40 pips
    old = df[df.index < df.index[-8]].copy()
    old.index = old.index - pd.Timedelta(hours=50)
    new = df[df.index >= df.index[-8]].copy() + 0.0
    for c in ("open", "close", "high", "low"):
        new[c] = new[c] + 0.0040
    a = la.market_check("EUR_USD", pd.concat([old, new]), NOW, 4.0)
    assert a and a["gap"] == pytest.approx(0.0040, abs=0.0003)
    assert "Salto de apertura" in la.market_text(a)


class _Bus:
    def __init__(self):
        self.d = {}

    def set_json(self, k, v, ttl_seconds=None):
        self.d[k] = v

    def set_json_if_absent(self, k, v, ttl_seconds=None):
        if k in self.d:
            return False
        self.d[k] = v
        return True

    def get_json(self, k):
        return self.d.get(k)


class _Tg:
    def __init__(self):
        self.sent = []

    def send_message(self, text, markdown=True):
        self.sent.append(text)


class _Watcher:
    def __init__(self, alarms):
        self.alarms = alarms

    def check(self, pairs, now, factor):
        return self.alarms


def test_market_round_cooldown_and_marks():
    bus, tg, rec = _Bus(), _Tg(), []
    alarm = la.market_check("EUR_USD", _m1(last=(0.0030, 0.0035)), NOW, 4.0)
    record = lambda *a: rec.append(a)  # noqa: E731
    la.run_market_round(bus, tg, _Watcher([alarm]), ["EUR_USD"], NOW, record=record)
    la.run_market_round(bus, tg, _Watcher([alarm]), ["EUR_USD"], NOW, record=record)
    assert len(tg.sent) == 1 and len(rec) == 1  # un aviso por hora; la marca se renueva
    marks = la.active_marks(bus, "EUR_USD")
    assert la.mark_flags(marks) == {"alarma_mercado": True, "noticia_alta": False}
    assert "ALARMA DE MERCADO" in "\n".join(la.mark_lines(marks))
    assert la.mark_flags(la.active_marks(bus, "USD_JPY"))["alarma_mercado"] is False


def test_news_round_only_new_headlines_and_marks():
    bus, tg = _Bus(), _Tg()
    heads = [{"titulo": "US strikes Havana port", "cuando": NOW, "fuente": "cnbc.com"},
             {"titulo": "Stocks drift in holiday trade", "cuando": NOW, "fuente": "investing.com"}]
    seen = []

    def classify(fresh, pairs):
        seen.append([h["titulo"] for h in fresh])
        return [{"titulo": "EE. UU. bombardea La Habana", "explicacion": "Riesgo geopolítico.",
                 "efectos": [{"instrumento": "XAU_USD", "direccion": "incierto"}]}]

    alerts = la.run_news_round(bus, tg, ["XAU_USD", "EUR_USD"], NOW, fetch=lambda now, hours: heads,
                               classify_fn=classify, record=lambda *a: None)
    assert len(alerts) == 1 and "NOTICIA DE IMPACTO ALTO" in tg.sent[0] and "Oro (XAU/USD) ↕" in tg.sent[0]
    # Segunda vuelta con los mismos titulares: no se vuelven a mandar a Claude
    la.run_news_round(bus, tg, ["XAU_USD"], NOW, fetch=lambda now, hours: heads, classify_fn=classify,
                      record=lambda *a: None)
    assert len(seen) == 1 and len(tg.sent) == 1
    assert la.active_marks(bus, "XAU_USD")["noticia_alta"] == ["EE. UU. bombardea La Habana"]
    assert la.active_marks(bus, "EUR_USD")["noticia_alta"] == []


def test_classify_parses_and_handles_refusal():
    class _Block:
        type = "text"
        text = '{"alertas": []}'

    class _Resp:
        stop_reason = "end_turn"
        content = [_Block()]

    class _Client:
        class beta:
            class messages:
                @staticmethod
                def create(**kw):
                    assert kw["output_config"]["effort"] == "low"
                    return _Resp()

    heads = [{"titulo": "x", "cuando": NOW, "fuente": "cnbc.com"}]
    assert la.classify(heads, ["EUR_USD"], client=_Client()) == []
    _Resp.stop_reason = "refusal"
    assert la.classify(heads, ["EUR_USD"], client=_Client()) is None
    assert la.classify([], ["EUR_USD"], client=_Client()) == []


def test_spread_only_alarms_have_longer_cooldown():
    bus, tg = _Bus(), _Tg()
    df = _m1()
    df.loc[df.index[-3:], "spread_pips"] = 3.0
    spread = la.market_check("EUR_USD", df, NOW, 4.0)
    move = la.market_check("EUR_USD", _m1(last=(0.0030, 0.0035)), NOW, 4.0)
    la.run_market_round(bus, tg, _Watcher([spread]), ["EUR_USD"], NOW, record=lambda *a: None)
    la.run_market_round(bus, tg, _Watcher([spread]), ["EUR_USD"], NOW, record=lambda *a: None)
    assert len(tg.sent) == 1
    # Un movimiento anormal sí se avisa aunque ya haya salido el aviso de spread
    la.run_market_round(bus, tg, _Watcher([move]), ["EUR_USD"], NOW, record=lambda *a: None)
    assert len(tg.sent) == 2
