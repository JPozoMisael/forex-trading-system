"""
Avisos de fallo y reporte diario del monitoring: reglas de cuándo algo está
caído (respetando el cierre del mercado), cuándo se envía el reporte y que
el reporte y su gráfico se generan con y sin operaciones.
"""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from data_loader import generate_synthetic_forex_data
from daily_report import (ReportData, active_sessions, build_report, due_slot, fibonacci_levels, plot_chart,
                          trade_stats, upcoming_sessions)
from health_check import candle_status, failure_message, market_open, overall_status, strategy_status

UTC = timezone.utc
TUESDAY = datetime(2026, 10, 27, 15, 5, tzinfo=UTC)


def _load_monitoring_main():
    path = Path(__file__).resolve().parent.parent / "services" / "monitoring" / "src" / "main.py"
    spec = importlib.util.spec_from_file_location("monitoring_main", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------- salud

def test_market_hours():
    assert market_open(TUESDAY)
    assert not market_open(datetime(2026, 10, 31, 12, tzinfo=UTC))       # sábado
    assert not market_open(datetime(2026, 10, 30, 21, 30, tzinfo=UTC))   # viernes de noche
    assert not market_open(datetime(2026, 11, 1, 20, tzinfo=UTC))        # domingo antes de abrir
    assert market_open(datetime(2026, 11, 1, 22, 30, tzinfo=UTC))


def test_candles_ok_when_last_closed_bar_is_recent():
    last = datetime(2026, 10, 27, 14, tzinfo=UTC)  # cerró a las 15:00
    assert candle_status(last, TUESDAY, 60)["status"] == "healthy"


def test_candles_stale_is_a_failure():
    last = datetime(2026, 10, 27, 12, tzinfo=UTC)  # cerró a las 13:00: falta la de las 13 y la de las 14
    st = candle_status(last, TUESDAY, 60)
    assert st["status"] == "unhealthy" and "sin velas nuevas" in st["detail"]


def test_no_candle_alert_on_weekend_or_right_after_open():
    friday_close = datetime(2026, 10, 30, 20, tzinfo=UTC)
    assert candle_status(friday_close, datetime(2026, 10, 31, 15, tzinfo=UTC), 60)["status"] == "n/a"
    assert candle_status(friday_close, datetime(2026, 11, 1, 23, 30, tzinfo=UTC), 60)["status"] == "n/a"


def test_strategy_must_evaluate_last_candle():
    last = datetime(2026, 10, 27, 14, tzinfo=UTC)
    ok = {"vela": last.isoformat(), "estrategias": {"ML_LightGBM": {"p_long": 0.4}}}
    behind = {"vela": (last - timedelta(hours=1)).isoformat(), "estrategias": {}}
    assert strategy_status(ok, last, TUESDAY, 60)["status"] == "healthy"
    later = TUESDAY + timedelta(minutes=20)  # 25 min después de cerrar la vela: fuera de la gracia
    assert strategy_status(behind, last, later, 60)["status"] == "unhealthy"
    # Dentro de la gracia (reentreno del modelo tras un redeploy) no es fallo
    assert strategy_status(behind, last, last + timedelta(minutes=70), 60)["status"] == "healthy"
    assert strategy_status({"vela": last.isoformat(), "estrategias": {"ML_LightGBM": {"error": True}}},
                           last, later, 60)["status"] == "unhealthy"
    assert strategy_status(None, last, TUESDAY, 60)["status"] == "n/a"


def test_overall_status_and_message():
    report = {"postgres": {"status": "healthy"}, "redis": {"status": "healthy"}, "broker": {"status": "healthy"},
              "datos": {"status": "n/a"}, "estrategia": {"status": "unhealthy", "detail": "no evaluó la vela"}}
    assert overall_status(report) == "DEGRADED"
    assert "Strategy-engine" in failure_message(report)
    report["estrategia"] = {"status": "healthy"}
    assert overall_status(report) == "UP"


def test_alerts_only_after_three_failed_checks_and_once_on_recovery():
    alerts = _load_monitoring_main().AlertState(confirm_checks=3)
    assert [alerts.update(s) for s in ["DEGRADED", "DEGRADED", "UP"]] == [None, None, None]  # redeploy: sin aviso
    assert [alerts.update(s) for s in ["DEGRADED"] * 4] == [None, None, "fallo", None]
    assert [alerts.update(s) for s in ["UP", "UP"]] == ["recuperado", None]


# ------------------------------------------------------------- reporte

TIMES = ["01:30", "08:00"]  # hora de Ecuador (UTC-5) = 06:30 y 13:00 UTC


def test_report_slots_before_london_and_new_york():
    at = lambda h, m: datetime(2026, 10, 27, h, m, tzinfo=UTC)
    assert due_slot(at(6, 29), None, TIMES) is None
    assert due_slot(at(6, 30), None, TIMES) == "2026-10-27 01:30"
    assert due_slot(at(6, 31), "2026-10-27 01:30", TIMES) is None          # ya enviado
    assert due_slot(at(8, 0), None, TIMES) == "2026-10-27 01:30"           # recupera dentro de 2 h
    assert due_slot(at(9, 0), None, TIMES) is None                         # demasiado tarde para Londres
    assert due_slot(at(13, 5), "2026-10-27 01:30", TIMES) == "2026-10-27 08:00"
    assert due_slot(datetime(2026, 10, 31, 6, 30, tzinfo=UTC), None, TIMES) is None  # sábado
    assert upcoming_sessions(at(6, 30)) == ["Londres"]
    assert upcoming_sessions(at(11, 0)) == ["Nueva York"]
    assert upcoming_sessions(at(13, 0)) == ["Nueva York"]  # el reporte de las 8:00 de Ecuador


def test_one_email_per_slot_through_real_redis_round_trip():
    """El fallo que mandaba un correo cada minuto: el turno enviado se guardaba y no se podía leer."""
    fakeredis = pytest.importorskip("fakeredis")
    from shared.bus import EventBus

    bus = EventBus()
    bus._client = fakeredis.FakeRedis(decode_responses=True)
    monitoring = _load_monitoring_main()
    sent = []
    start = datetime(2026, 10, 27, 6, 0, tzinfo=UTC)
    for minute in range(0, 8 * 60):  # de 06:00 a 14:00, un chequeo por minuto
        now = start + timedelta(minutes=minute)
        monitoring._maybe_send_report(bus, None, None, None, now=now,
                                      send=lambda *args: sent.append(args[-1]))
    assert [t.strftime("%H:%M") for t in sent] == ["06:30", "13:00"]


class _Notifier:
    def __init__(self):
        self.msgs = []

    def send_message(self, *args):
        self.msgs.append(args[-1])
        return True


def _fake_bus():
    fakeredis = pytest.importorskip("fakeredis")
    from shared.bus import EventBus

    bus = EventBus()
    bus._client = fakeredis.FakeRedis(decode_responses=True)
    return bus


def _run_morning(bus, send, tg, mail, minutes=60):
    """Un chequeo por minuto desde las 06:30 UTC (1:30 en Ecuador)."""
    monitoring = _load_monitoring_main()
    start = datetime(2026, 10, 27, 6, 30, tzinfo=UTC)
    for minute in range(minutes):
        monitoring._maybe_send_report(bus, None, tg, mail, now=start + timedelta(minutes=minute), send=send)


def test_report_build_failure_is_retried_every_5_minutes():
    bus, tg, mail, calls = _fake_bus(), _Notifier(), _Notifier(), []

    def send(*args):
        calls.append(args[-1].strftime("%H:%M"))
        if len(calls) < 3:
            raise RuntimeError("Dukascopy no responde")
        return True

    _run_morning(bus, send, tg, mail)
    assert calls == ["06:30", "06:35", "06:40"]
    assert tg.msgs == [] and mail.msgs == []  # al tercer intento salió: sin aviso


def test_report_build_failure_warns_after_3_attempts():
    bus, tg, mail, calls = _fake_bus(), _Notifier(), _Notifier(), []

    def send(*args):
        calls.append(args[-1])
        raise RuntimeError("No hay velas de ningún par")

    _run_morning(bus, send, tg, mail)
    assert len(calls) == 3
    assert len(tg.msgs) == 1 and "No se pudo generar el reporte de las 01:30" in tg.msgs[0]
    assert len(mail.msgs) == 1 and "No hay velas" in mail.msgs[0]


def test_email_failure_warns_by_telegram_without_resending_report():
    bus, tg, mail, calls = _fake_bus(), _Notifier(), _Notifier(), []
    _run_morning(bus, lambda *a: calls.append(1) or False, tg, mail)
    assert len(calls) == 1  # no se repite: el Telegram y la práctica ya salieron
    assert len(tg.msgs) == 1 and "no se pudo enviar" in tg.msgs[0]
    assert mail.msgs == []  # el correo es lo que falla


def test_old_state_format_counts_as_sent():
    """Tras el redeploy, el estado viejo {"turno": ...} no debe reenviar el reporte."""
    from shared.config import settings

    bus, calls = _fake_bus(), []
    bus.set_json(settings.key_daily_report_sent, {"turno": "2026-10-27 01:30"})
    _run_morning(bus, lambda *a: calls.append(1) or True, _Notifier(), _Notifier())
    assert calls == []


def test_email_is_retried_with_growing_wait():
    from daily_report import send_email_with_retry

    class Mail:
        def __init__(self, ok_at):
            self.n, self.ok_at = 0, ok_at

        def send_html(self, *a, **k):
            self.n += 1
            return self.n >= self.ok_at

    waits = []
    assert send_email_with_retry(Mail(3), "s", "h", "t", {}, sleep=waits.append)
    assert waits == [30, 60]
    waits.clear()
    m = Mail(99)
    assert not send_email_with_retry(m, "s", "h", "t", {}, sleep=waits.append)
    assert m.n == 3 and waits == [30, 60]


def _candles(n=600):
    df = generate_synthetic_forex_data(pair="EUR_USD", n_candles=n, granularity_minutes=60, seed=11)
    df.index = df.index.tz_localize("UTC") if df.index.tz is None else df.index
    return df[["open", "high", "low", "close"]]


def test_fibonacci_levels_go_from_latest_extreme():
    idx = pd.date_range("2026-10-01", periods=4, freq="h", tz="UTC")
    up = pd.DataFrame({"open": 1, "high": [1.10, 1.12, 1.15, 1.14], "low": [1.00, 1.05, 1.10, 1.12], "close": 1}, index=idx)
    fib = fibonacci_levels(up)
    assert fib["tendencia"] == "alcista"
    levels = dict(fib["niveles"])
    assert levels[0.0] == pytest.approx(1.15) and levels[1.0] == pytest.approx(1.00)
    assert levels[0.5] == pytest.approx(1.075)


def test_sessions():
    assert active_sessions(TUESDAY.replace(hour=8)) == ["Londres"]
    assert active_sessions(TUESDAY.replace(hour=13)) == ["Londres", "Nueva York"]
    assert active_sessions(TUESDAY.replace(hour=2)) == []


def test_trade_stats():
    closed = pd.DataFrame({"pnl": [150.0, -100.0, -100.0, 150.0], "r_multiple": [1.5, -1.0, -1.0, 1.5]})
    s = trade_stats(closed, 10000)
    assert s["operaciones"] == 4 and s["ganadas"] == 2 and s["win_rate"] == 50
    assert s["pnl"] == 100 and s["profit_factor"] == pytest.approx(1.5) and s["expectativa_r"] == pytest.approx(0.25)
    assert s["max_dd_pct"] == pytest.approx(200 / 10150 * 100)
    assert trade_stats(pd.DataFrame(), 10000) == {"operaciones": 0}


def _report_data(with_trades: bool) -> ReportData:
    candles = _candles()
    now = candles.index[-1] + pd.Timedelta(hours=1, minutes=5)
    health = {k: {"status": "healthy", "detail": "ok"} for k in ("postgres", "redis", "broker", "datos", "estrategia")}
    health["overall_status"] = "UP"
    state = {"vela": candles.index[-1].isoformat(),
             "estrategias": {"ML_LightGBM": {"p_long": 0.41, "p_short": 0.38, "umbral": 0.5, "senal": None}}}
    open_orders = closed = pd.DataFrame()
    if with_trades:
        c = float(candles["close"].iloc[-1])
        open_orders = pd.DataFrame([{"direction": "buy", "entry_price": c, "stop_loss": c - 0.004,
                                     "take_profit": c + 0.006, "opened_at": candles.index[-5]}])
        closed = pd.DataFrame([{"direction": "sell", "entry_price": c + 0.002, "exit_price": c - 0.001,
                                "exit_reason": "tp", "pnl": 120.0, "r_multiple": 1.2,
                                "opened_at": candles.index[-30], "closed_at": candles.index[-3]}])
    return ReportData(pair="EUR_USD", granularity="H1", now=now.to_pydatetime(), candles=candles, health=health,
                      strategy_state=state, account={"balance": 10120.0, "equity": 10150.0, "currency": "USD"},
                      open_orders=open_orders, closed_orders=closed, initial_balance=10000)


@pytest.mark.parametrize("with_trades", [False, True])
def test_report_and_chart_are_built(with_trades):
    data = _report_data(with_trades)
    subject, html, text = build_report(data)
    assert "sistema OK" in subject and "cid:grafico_EUR_USD" in html
    assert "Probabilidad de que una COMPRA llegue a su objetivo: 41 %" in text and "Sin señal" in text
    assert "UTC" not in text  # todo en hora local
    if with_trades:
        assert "1 posición(es) abierta(s)" in subject and "+$120.00" in text
    else:
        assert "ninguna todavía" in text
    png = plot_chart(data)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 20_000


def test_report_shows_what_the_model_would_do_without_signal():
    data = _report_data(with_trades=False)
    close = float(data.candles["close"].iloc[-1])
    data.strategy_state["estrategias"]["ML_LightGBM"].update(
        cierre=close, atr=0.001, sl_atr=2.0, tp_atr=3.0, horizonte_velas=48,
        factores={"long": [{"dato": "dist_ema_200", "valor": -2.1, "aporte": -0.3},
                           {"dato": "hora_sin", "valor": 0.5, "aporte": 0.1},
                           {"dato": "hora_cos", "valor": 0.8, "aporte": 0.05}],
                  "short": [{"dato": "ret_24", "valor": -0.004, "aporte": 0.2}]})
    _, html, text = build_report(data)
    # Las dos operaciones posibles, con los mismos SL/TP que una señal real (2 y 3 ATR = 20 y 30 pips)
    assert f"si COMPRARA (41 %): stop en {close - 0.002:.5f} (20.0 pips) y objetivo en {close + 0.003:.5f} (30.0 pips)" in text
    assert f"si VENDIERA (38 %): stop en {close + 0.002:.5f}" in text
    assert "arriesgaría ~$101 (1 % de la cuenta) para ganar ~$152" in text and "48 velas adelante (~2 d 0 h)" in text
    # Por qué: en palabras, y la hora del día una sola vez aunque pesen sus dos componentes
    assert "Compra (41 %) ↓ la baja: el precio está 2.1 velas típicas debajo de la EMA 200" in text
    assert text.count("la hora del día") == 1
    assert "Venta (38 %) ↑ la sube: en las últimas 24 horas el precio bajó 0.40 %" in text
    assert "Lo que más pesó en cada probabilidad" in html
    assert plot_chart(data)[:4] == b"\x89PNG"


def test_report_without_plan_data_still_works():
    """Estado de un strategy-engine viejo (solo probabilidades): no hay plan ni explicación, y no falla."""
    data = _report_data(with_trades=False)
    _, _, text = build_report(data)
    assert "Lo que haría" not in text and "Lo que más pesó" not in text


def test_gold_sunday_reopen_is_not_a_false_alarm():
    """Bug de la auditoría: el oro abre el domingo a las 18:00 de Nueva York, una hora después que las divisas."""
    friday_last = datetime(2026, 11, 6, 21, tzinfo=UTC)           # vela 16-17 h NY del viernes (EST, UTC-5)
    sunday_1900 = datetime(2026, 11, 9, 0, 0, 30, tzinfo=UTC)    # domingo 19:00:30 NY: su 1.ª vela aún sin guardar
    assert candle_status(friday_last, sunday_1900, 60, "XAU_USD")["status"] == "healthy"
    # Si a las 20:45 NY sigue sin velas, sí es un fallo
    assert candle_status(friday_last, datetime(2026, 11, 9, 1, 45, tzinfo=UTC), 60, "XAU_USD")["status"] == "unhealthy"


def test_review_report_lists_what_would_have_happened():
    data = _report_data(with_trades=False)
    c = data.candles
    evals = pd.DataFrame([{"timestamp": c.index[-i], "p_long": 0.45, "p_short": 0.30, "umbral": 0.5,
                           "close": float(c["close"].iloc[-i]), "atr": 0.0005, "sl_atr": 2.0, "tp_atr": 3.0,
                           "horizonte_velas": 48, "senal": None} for i in (20, 10, 3)])
    data.review, data.evaluations = True, evals
    subject, html, text = build_report(data)
    assert "Repaso de las últimas 24 h" in html and "De 3 horas analizadas" in html
    review_part = html.split("Repaso de las últimas 24 h")[1].split("</table>")[0]
    assert review_part.count("<tr>") == 4  # cabecera + 3 horas
    assert any(mark in review_part for mark in ("✓ objetivo", "✗ stop", "⏳ en curso"))
    assert "REPASO 24 h: De 3 horas analizadas" in text
    assert "¿Se cumplen las probabilidades del modelo? (acumulado en vivo)" in html
    assert text.rstrip().endswith("no se envían órdenes a ningún broker.")  # el acumulado va antes del cierre


def test_review_without_saved_evaluations_says_so():
    data = _report_data(with_trades=False)
    data.review = True
    _, html, _ = build_report(data)
    assert "Todavía no hay evaluaciones guardadas" in html
    _, html, _ = build_report(_report_data(with_trades=False))  # reporte sin repaso (01:30)
    assert "Repaso de las últimas 24 h" not in html


def test_review_only_in_the_configured_report():
    from daily_report import review_due

    assert review_due(datetime(2026, 11, 3, 13, 5, tzinfo=UTC), ["08:00"])       # 8:05 en Ecuador
    assert not review_due(datetime(2026, 11, 3, 6, 35, tzinfo=UTC), ["08:00"])   # 1:35 en Ecuador


def test_factor_texts():
    from daily_report import _factor_text

    assert _factor_text("ret_1", 0.001, 60) == "en la última hora el precio subió 0.10 %"
    assert _factor_text("ret_120", -0.01, 60).startswith("en los últimos 5 días el precio bajó")
    assert _factor_text("pos_rango_24", 0.9, 60).startswith("el precio está al 90 % del rango de las últimas 24 horas")
    assert _factor_text("rsi_14", 28.4, 60) == "RSI 14 en 28"
    assert _factor_text("vol_24", 0.0008, 60) == "la volatilidad de las últimas 24 horas (el precio se mueve ~0.08 % por vela)"
    assert _factor_text("dia_semana", 0, 60) == "el día de la semana (lunes)"
    assert _factor_text("dato_nuevo", 1.0, 60) == "dato_nuevo"  # un dato sin traducción no rompe el reporte


def test_combined_status_names_the_failing_pair():
    from health_check import combine_status

    ok = {"status": "healthy", "detail": "última vela 14:00"}
    st = combine_status({"EUR_USD": ok, "XAU_USD": {"status": "unhealthy", "detail": "sin velas nuevas"}})
    assert st["status"] == "unhealthy" and "XAU_USD" in st["detail"] and "EUR_USD" not in st["detail"]
    assert combine_status({"EUR_USD": ok, "GBP_USD": ok})["status"] == "healthy"
    assert combine_status({"EUR_USD": {"status": "n/a", "detail": "mercado cerrado"}})["status"] == "n/a"


def test_report_with_several_instruments():
    eur = _report_data(with_trades=True)
    gold_candles = eur.candles * 3600  # precios del orden del oro
    gold = ReportData(pair="XAU_USD", granularity="H1", now=eur.now, candles=gold_candles, health=eur.health,
                      strategy_state={"vela": gold_candles.index[-1].isoformat(),
                                      "estrategias": {"ML_LightGBM": {"p_long": 0.55, "p_short": 0.2,
                                                                      "umbral": 0.5, "senal": "buy"}}},
                      account=eur.account, initial_balance=10000)
    subject, html, text = build_report([eur, gold])
    assert "Oro (XAU/USD) SEÑAL COMPRA" in subject and "1 posición(es)" in subject
    assert "cid:grafico_EUR_USD" in html and "cid:grafico_XAU_USD" in html
    assert f"precio {gold_candles['close'].iloc[-1]:.2f}" in text  # oro con 2 decimales
    assert plot_chart(gold)[:4] == b"\x89PNG"


def test_local_times_for_ecuador():
    from shared.timefmt import fmt_hora, fmt_local

    assert fmt_hora(datetime(2026, 10, 28, 10, 0, tzinfo=UTC)) == "5:00 a. m."   # la confusión de "10:00"
    assert fmt_hora(datetime(2026, 10, 28, 13, 0, tzinfo=UTC)) == "8:00 a. m."
    assert fmt_hora(datetime(2026, 10, 28, 21, 30, tzinfo=UTC)) == "4:30 p. m."
    assert fmt_local("2026-10-28T03:00:00+00:00") == "mar 27/10 10:00 p. m."     # cambia el día


def test_open_position_explained_in_words():
    data = _report_data(with_trades=True)
    c = float(data.candles["close"].iloc[-1])
    data.open_orders["units"] = 25_000  # SL a 40 pips -> ~$100; TP a 60 pips -> ~$150
    _, html, text = build_report(data)
    assert "COMPRA abierta el" in text and "perdiendo ~$100" in text and "ganando ~$150" in text
    assert "No tienes que hacer nada" in text and "Ahora va +$0.00" in text
    assert "hora de Ecuador" in html


def test_repeated_signal_with_open_position_is_not_emailed():
    m = _load_monitoring_main()
    s = m.settings
    open_pos = lambda pair, when: pair == "EUR_USD"
    assert m.is_redundant(s.channel_risk_alerts, {"reason": "Ya existe una posición activa para el par EUR_USD"}, open_pos)
    assert not m.is_redundant(s.channel_risk_alerts, {"reason": "Spread demasiado alto"}, open_pos)
    assert m.is_redundant(s.channel_signals_new, {"pair": "EUR_USD", "timestamp": "2026-10-28T14:00:00+00:00"}, open_pos)
    assert not m.is_redundant(s.channel_signals_new, {"pair": "XAU_USD"}, open_pos)   # señal nueva: se avisa
    assert not m.is_redundant(s.channel_orders_closed, {"pair": "EUR_USD"}, open_pos)  # cierres siempre


def test_instrument_without_model_says_it_does_not_trade():
    data = _report_data(with_trades=False)
    data.pair = "GBP_USD"
    data.strategy_state = {"vela": data.candles.index[-1].isoformat(), "estrategias": {}}
    subject, _, text = build_report(data)
    assert "NO pasó la prueba del modelo" in text and "no opera aquí" in text
    assert "sin señales" in subject


def test_reference_of_each_instrument_comes_from_config():
    from daily_report import _ref_text, backtest_refs

    refs = backtest_refs()
    assert {"EUR_USD", "USD_JPY", "XAU_USD"} <= set(refs)
    assert "comprar y mantener: +103.4 %" in _ref_text("XAU_USD", refs)
    assert _ref_text("GBP_USD", refs) == ""


# ------------------------------------------------------------- gráficos de temporalidades y de operación

def _fake_fetch(candles):
    def fetch(pair, gran, start, end):
        return candles[(candles.index >= start) & (candles.index < end)]
    return fetch


def test_report_includes_every_timeframe():
    from charts import plot_timeframes
    from daily_report import collect_timeframes, report_images

    data = _report_data(with_trades=True)
    fetch = _fake_fetch(data.candles)  # las mismas velas sirven para probar todas las temporalidades
    data.timeframes = collect_timeframes("EUR_USD", data.now, skip="H1", fetch=fetch)
    assert set(data.timeframes) == {"D", "H4", "M30", "M15"}
    subject, html, text = build_report(data)
    assert "cid:tf_EUR_USD" in html and "Todas las temporalidades" in html
    assert "1 hora (la del modelo): tendencia" in text and "pips" in text
    images = report_images([data])
    assert set(images) == {"grafico_EUR_USD", "tf_EUR_USD"}
    assert plot_timeframes("EUR_USD", data.timeframes)[:4] == b"\x89PNG"


def test_report_still_sent_when_timeframes_fail():
    from daily_report import collect_timeframes

    def broken(*a, **k):
        raise ConnectionError("sin internet")

    data = _report_data(with_trades=False)
    data.timeframes = collect_timeframes("EUR_USD", data.now, skip="H1", fetch=broken)
    assert data.timeframes == {}
    _, html, _ = build_report(data)
    assert "cid:tf_EUR_USD" not in html


def test_gold_moves_are_in_dollars_and_forex_in_pips():
    from charts import duration_text, move_text

    assert move_text("EUR_USD", 0.00153) == "15.3 pips"
    assert move_text("USD_JPY", -0.25, signed=True) == "−25.0 pips"
    assert move_text("XAU_USD", 12.5) == "12.50 USD/oz"
    assert duration_text(359.3) == "5 h 59 min" and duration_text(45) == "45 min" and duration_text(3000) == "2 d 2 h"


def _closed_trade(candles):
    entry_t, exit_t = candles.index[-20], candles.index[-8]
    entry = float(candles["close"].loc[entry_t])
    return {"order_id": 7, "pair": "EUR_USD", "direction": "sell", "units": 65000, "entry_price": entry,
            "exit_price": entry + 0.00153, "pnl": -99.45, "pips": -15.3, "roi_pct": -100.0,
            "opened_at": entry_t.isoformat(), "closed_at": exit_t.isoformat(), "duration_minutes": 720.0,
            "strategy_name": "ML_LightGBM", "exit_reason": "sl"}, \
        {"stop_loss": entry + 0.00153, "take_profit": entry - 0.0023, "risk_amount": 99.45, "volume_lots": 0.65}


class _FakeEmail:
    def __init__(self):
        self.html, self.text_alerts = [], []

    def send_html(self, subject, html, text, images=None):
        self.html.append((subject, html, text, images or {}))
        return True

    def send_trade_closed_alert(self, trade):
        self.text_alerts.append(trade)


def test_closed_trade_email_has_chart_and_explains_the_result():
    from trade_report import send_trade_report

    candles = _report_data(False).candles
    trade, order = _closed_trade(candles)
    email = _FakeEmail()
    now = candles.index[-1].to_pydatetime() + timedelta(hours=1)
    assert send_trade_report(email, trade, now=now, load=lambda _id: order, fetch=_fake_fetch(candles))
    subject, html, text, images = email.html[0]
    assert "EUR/USD VENTA" in subject and "Stop Loss" in subject and "−$99.45" in subject
    assert "esperando que el precio bajara" in text and "15.3 pips" in text and "1 : 1.50" in text
    assert "-1.00 R" in text and "UTC" not in text
    assert images["operacion"][:4] == b"\x89PNG" and "cid:operacion" in html


def test_closed_trade_email_without_chart_or_db_still_goes_out():
    from trade_report import send_trade_report

    candles = _report_data(False).candles
    trade, _ = _closed_trade(candles)
    email = _FakeEmail()

    def broken(*a, **k):
        raise ConnectionError("sin internet")

    assert send_trade_report(email, trade, load=lambda _id: None, fetch=broken)
    subject, html, text, images = email.html[0]
    assert images == {} and "cid:operacion" not in html and "−$99.45" in subject


class _FakeTelegram:
    def __init__(self, fail=False):
        self.photos, self.messages, self.fail = [], [], fail

    def send_photo(self, png, text):
        if self.fail:
            raise ConnectionError("Telegram caído")
        self.photos.append((png, text))
        return True

    def send_message(self, text, markdown=True):
        self.messages.append(text)
        return True


def test_closed_trade_goes_to_telegram_with_the_same_chart():
    from trade_report import send_trade_report

    candles = _report_data(False).candles
    trade, order = _closed_trade(candles)
    email, tg = _FakeEmail(), _FakeTelegram()
    now = candles.index[-1].to_pydatetime() + timedelta(hours=1)
    assert send_trade_report(email, trade, now=now, load=lambda _id: order, fetch=_fake_fetch(candles), telegram=tg)
    png, text = tg.photos[0]
    assert png == email.html[0][3]["operacion"] and text == email.html[0][2]
    assert "15.3 pips" in text and "esperando que el precio bajara" in text


def test_closed_trade_telegram_failure_does_not_stop_the_email():
    from trade_report import send_trade_report

    candles = _report_data(False).candles
    trade, order = _closed_trade(candles)
    email = _FakeEmail()
    now = candles.index[-1].to_pydatetime() + timedelta(hours=1)
    assert send_trade_report(email, trade, now=now, load=lambda _id: order, fetch=_fake_fetch(candles),
                             telegram=_FakeTelegram(fail=True))
    assert len(email.html) == 1


def test_report_charts_go_to_telegram_as_an_album(monkeypatch):
    import json

    import telegram_alerts
    from daily_report import telegram_photos

    photos = telegram_photos({"grafico_EUR_USD": b"a", "tf_EUR_USD": b"b", "grafico_XAU_USD": b"c", "otro": b"d"})
    assert [c for c, _ in photos] == ["EUR/USD · gráfico principal (lo que ve el modelo)",
                                      "EUR/USD · temporalidades: diario, 4 horas, 30 y 15 minutos",
                                      "Oro (XAU/USD) · gráfico principal (lo que ve el modelo)"]
    calls = []

    class Res:
        status_code, text = 200, "ok"

    monkeypatch.setattr(telegram_alerts.requests, "post", lambda url, **kw: calls.append((url, kw)) or Res())
    tg = telegram_alerts.TelegramNotifier(bot_token="1:abc", chat_id="9")
    assert tg.send_album(photos * 4)  # 12 gráficos: un álbum de 10 y otro de 2
    assert [u.rsplit("/", 1)[-1] for u, _ in calls] == ["sendMediaGroup", "sendMediaGroup"]
    assert len(json.loads(calls[0][1]["data"]["media"])) == 10 and len(calls[1][1]["files"]) == 2


def test_telegram_photo_long_text_goes_in_a_second_message(monkeypatch):
    import telegram_alerts

    calls = []

    class Res:
        status_code, text = 200, "ok"

    def fake_post(url, **kw):
        calls.append((url.rsplit("/", 1)[-1], kw))
        return Res()

    monkeypatch.setattr(telegram_alerts.requests, "post", fake_post)
    tg = telegram_alerts.TelegramNotifier(bot_token="1:abc", chat_id="9")
    text = "Título corto\n" + "x" * 1500
    assert tg.send_photo(b"\x89PNG", text)
    assert [c[0] for c in calls] == ["sendPhoto", "sendMessage"]
    assert calls[0][1]["data"]["caption"] == "Título corto"
    assert calls[1][1]["json"]["text"] == text and "parse_mode" not in calls[1][1]["json"]


# ------------------------------------------------------------- calendario económico

CAL = [
    {"title": "Federal Funds Rate", "country": "USD", "date": "2026-10-28T14:00:00-04:00", "impact": "High",
     "forecast": "4.00%", "previous": "4.00%"},
    {"title": "Advance GDP q/q", "country": "USD", "date": "2026-10-29T08:30:00-04:00", "impact": "High",
     "forecast": "2.2%", "previous": "3.2%"},
    {"title": "Main Refinancing Rate", "country": "EUR", "date": "2026-10-29T08:15:00-04:00", "impact": "High",
     "forecast": "2.15%", "previous": "2.15%"},
    {"title": "CPI y/y", "country": "AUD", "date": "2026-10-28T20:30:00-04:00", "impact": "High",
     "forecast": "4.2%", "previous": "4.0%"},
    {"title": "Retail Sales m/m", "country": "USD", "date": "2026-10-29T08:30:00-04:00", "impact": "Medium",
     "forecast": "0.3%", "previous": "0.1%"},
]


def test_calendar_keeps_high_impact_news_of_traded_currencies():
    from econ_calendar import upcoming

    now = datetime(2026, 10, 29, 6, 30, tzinfo=UTC)  # jue 1:30 a. m. en Ecuador
    events = upcoming(CAL, ["EUR_USD", "XAU_USD"], now)
    # Fed ya pasó (ayer), AUD no se sigue, ventas minoristas es impacto medio
    assert [e["titulo"] for e in events] == ["Decisión de tasas del BCE", "PIB adelantado (trimestral)"]
    assert events[1]["afecta"] == ["EUR_USD", "XAU_USD"]  # el oro se mueve con el dólar
    assert events[0]["afecta"] == ["EUR_USD"]


def test_report_shows_news_in_local_time():
    from econ_calendar import upcoming

    data = _report_data(with_trades=False)
    now = datetime(2026, 10, 29, 6, 30, tzinfo=UTC)
    data.now = now
    subject, html, text = build_report(data, upcoming(CAL, ["EUR_USD"], now))
    assert "📰 Decisión de tasas del BCE 7:15 a. m." in subject
    assert "jue 29/10 7:30 a. m. · USD · PIB adelantado (trimestral) (previsión 2.2%, anterior 3.2%) → EUR/USD" in text
    assert "Noticias de impacto alto" in html


def test_report_still_goes_out_when_calendar_fails():
    from econ_calendar import calendar_for_report

    def broken():
        raise ConnectionError("sin internet")

    data = _report_data(with_trades=False)
    events = calendar_for_report(["EUR_USD"], data.now, fetch=broken)
    assert events is None
    _, _, text = build_report(data, events)
    assert "No se pudo leer el calendario" in text
    assert "Sin noticias de impacto alto" in build_report(data)[2]


def test_sessions_follow_daylight_saving_of_each_city():
    from daily_report import sessions_local_text

    # Julio: Londres y Nueva York en horario de verano
    assert sessions_local_text(datetime(2026, 7, 7, 12, tzinfo=UTC)).startswith(
        "Londres abre 2:00 a. m. y cierra 11:00 a. m.; Nueva York abre 7:00 a. m.")
    # 29 oct: Londres ya cambió (25 oct), Nueva York todavía no (1 nov)
    assert sessions_local_text(datetime(2026, 10, 29, 12, tzinfo=UTC)).startswith(
        "Londres abre 3:00 a. m. y cierra 12:00 p. m.; Nueva York abre 7:00 a. m.")
    # Noviembre: los dos en horario de invierno
    nov = datetime(2026, 11, 3, 13, 5, tzinfo=UTC)  # mar 8:05 a. m. en Ecuador
    assert "Nueva York abre 8:00 a. m. y cierra 5:00 p. m." in sessions_local_text(nov)
    assert active_sessions(nov) == ["Londres", "Nueva York"] and upcoming_sessions(nov) == ["Nueva York"]
    assert active_sessions(datetime(2026, 11, 3, 12, 30, tzinfo=UTC)) == ["Londres"]  # NY aún cerrada


def test_failed_timeframe_chart_is_not_referenced(monkeypatch):
    import daily_report
    from daily_report import collect_timeframes, report_images

    data = _report_data(with_trades=False)
    data.timeframes = collect_timeframes("EUR_USD", data.now, skip="H1", fetch=_fake_fetch(data.candles))

    def broken(*a, **k):
        raise ValueError("gráfico roto")

    monkeypatch.setattr(daily_report, "plot_timeframes", broken)
    images = report_images([data])
    assert set(images) == {"grafico_EUR_USD"}
    assert "cid:tf_EUR_USD" not in build_report(data)[1]


def test_gold_daily_pause_is_not_a_failure():
    # 29 oct: la última vela del oro cerró a las 21:00 UTC (17:00 Nueva York) y la pausa dura hasta las 22:00.
    # El aviso falso llegó a las 22:32 UTC (5:32 p. m. en Ecuador).
    last = datetime(2026, 10, 29, 20, tzinfo=UTC)
    at_alarm = datetime(2026, 10, 29, 22, 32, tzinfo=UTC)
    assert candle_status(last, at_alarm, 60, "XAU_USD")["status"] == "healthy"
    assert candle_status(last, at_alarm, 60, "EUR_USD")["status"] == "unhealthy"  # las divisas no pausan
    # Si el oro tampoco trae la vela de las 22:00 a las 23:00, sí es un fallo
    assert candle_status(last, datetime(2026, 10, 29, 23, 45, tzinfo=UTC), 60, "XAU_USD")["status"] == "unhealthy"


def test_market_hours_follow_new_york_daylight_saving():
    # Verano (EDT): cierra el viernes a las 21:00 UTC. Invierno (EST): a las 22:00 UTC.
    assert not market_open(datetime(2026, 10, 30, 21, 30, tzinfo=UTC))
    assert market_open(datetime(2026, 11, 6, 21, 30, tzinfo=UTC))
    assert not market_open(datetime(2026, 11, 6, 22, 30, tzinfo=UTC))


def test_every_timeframe_row_uses_the_current_price():
    from daily_report import timeframe_rows

    data = _report_data(with_trades=False)
    price = float(data.candles["close"].iloc[-1])
    # Diario con el cierre de "ayer" muy por encima del precio actual
    daily = generate_synthetic_forex_data(pair="EUR_USD", n_candles=300, granularity_minutes=1440, seed=3)
    daily = daily[["open", "high", "low", "close"]] * (price * 1.02 / float(daily["close"].iloc[-1]))
    data.timeframes = {"D": daily}
    row = next(r for r in timeframe_rows(data) if r[0] == "Diario")
    fib_price = float(row[4].split("(")[-1].rstrip(")"))
    assert ("debajo" in row[4]) == (price < fib_price) and ("encima" in row[4]) == (price > fib_price)


def test_sin_reporte_solo_abre_la_practica(monkeypatch):
    """SEND_DAILY_REPORT=false: no sale correo ni Telegram, pero sí la práctica del turno."""
    import daily_report
    import practice
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import dataclasses
    monkeypatch.setattr(daily_report, "settings", dataclasses.replace(daily_report.settings, send_daily_report=False))
    now = datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(daily_report, "collect", lambda bus, checker, now_, review: [SimpleNamespace(now=now)])
    monkeypatch.setattr(practice, "practice_enabled", lambda: True)
    monkeypatch.setattr(practice, "pick_practice", lambda datas, n: "elegida")
    published = []
    monkeypatch.setattr(practice, "publish_practice", lambda bus, pr, n: published.append(pr))
    email, telegram = MagicMock(), MagicMock()

    assert daily_report.send_daily_report(email, telegram, bus=None, checker=None, now=now) is True
    assert published == ["elegida"]
    assert not email.method_calls and not telegram.method_calls


# --- Gráfico detallado de la operación cerrada (trade_chart.py) ---

def test_closed_trade_detailed_chart_notes_and_timeframes():
    from trade_report import send_trade_report

    candles = _report_data(False).candles
    trade, order = _closed_trade(candles)
    order["metadata"] = {"signal": {"confidence": 0.41}}
    email, tg = _FakeEmail(), _FakeTelegram()
    now = candles.index[-1].to_pydatetime() + timedelta(hours=1)
    assert send_trade_report(email, trade, now=now, load=lambda _id: order, fetch=_fake_fetch(candles), telegram=tg)
    subject, html, text, images = email.html[0]
    assert images["operacion"][:4] == b"\x89PNG" and images["temporalidades"][:4] == b"\x89PNG"
    assert "cid:temporalidades" in html
    assert "LO QUE MUESTRA EL GRÁFICO" in text and "1. Entrada: VENTA" in text and "41 % de confianza" in text
    assert "Lo más a favor" in text and "Salida: tocó el Stop Loss" in text and ". ." not in text
    assert tg.photos[0][1] == text and tg.photos[1][0] == images["temporalidades"]


def test_trade_path_measures_best_and_worst_point():
    import pandas as pd

    from trade_chart import trade_path

    idx = pd.date_range("2026-12-01", periods=6, freq="h", tz="UTC")
    c = pd.DataFrame({"open": [1.10] * 6, "close": [1.10] * 6,
                      "high": [1.1005, 1.1010, 1.1030, 1.1008, 1.1004, 1.1050],
                      "low": [1.0995, 1.0990, 1.0998, 1.0980, 1.0996, 1.0999]}, index=idx)
    t = {"direction": "buy", "entry_price": 1.1000, "stop_loss": 1.0980, "take_profit": 1.1030,
         "opened_at": idx[1], "closed_at": idx[3], "exit_price": 1.0980}
    p = trade_path(t, c)
    assert p["i_fav"] == 2 and abs(p["fav_r"] - 1.5) < 1e-9 and p["i_adv"] == 3 and abs(p["adv_r"] + 1) < 1e-9
    assert [tp["tocado"] for tp in p["tps"]] == [True, True, False]
    assert p["despues"]["velas"] == 2 and abs(p["despues"]["fav_move"] - 0.0050) < 1e-9


def test_detailed_chart_failure_falls_back_to_simple(monkeypatch):
    import trade_chart
    from trade_report import send_trade_report

    def boom(*a, **k):
        raise RuntimeError("falla del detallado")

    monkeypatch.setattr(trade_chart, "detailed_images", boom)
    candles = _report_data(False).candles
    trade, order = _closed_trade(candles)
    email = _FakeEmail()
    now = candles.index[-1].to_pydatetime() + timedelta(hours=1)
    assert send_trade_report(email, trade, now=now, load=lambda _id: order, fetch=_fake_fetch(candles))
    images = email.html[0][3]
    assert images["operacion"][:4] == b"\x89PNG" and "temporalidades" not in images


# --- Color por instrumento y enlace de los avisos con su señal (msg_links.py) ---

class _Store:
    def __init__(self):
        self.d = {}

    def set_json(self, key, value, ttl_seconds=None):
        self.d[key] = value

    def get_json(self, key):
        return self.d.get(key)


class _LinkTelegram(_FakeTelegram):
    links = None
    last_message_id = None

    def __init__(self):
        super().__init__()
        self.replies = []

    def send_photo(self, png, text, reply_to=None):
        self.replies.append(reply_to)
        self.last_message_id = 500 + len(self.photos)
        return super().send_photo(png, text)


def test_tags_and_keys():
    from msg_links import order_signal_key, signal_key, tag

    assert tag("EUR_USD") == "🔵" and tag("XAU/USD") == "🟡" and tag("USD_JPY") == "🟣" and tag("XYZ") == "⚫"
    k1 = signal_key("EUR_USD", "practica", "2026-12-28T04:00:00+00:00")
    k2 = signal_key("EUR_USD", "practica", "2026-12-28T04:00:00Z")
    assert k1 == k2 and signal_key("EUR_USD", "x", None) is None
    order = {"pair": "EUR_USD", "strategy_name": "practica",
             "metadata": '{"signal": {"timestamp": "2026-12-28T04:00:00"}}'}
    assert order_signal_key(order) == k1


def test_closed_trade_replies_to_its_signal_message():
    from msg_links import signal_key
    from trade_report import send_trade_report

    candles = _report_data(False).candles
    trade, order = _closed_trade(candles)
    sig_ts = candles.index[-21].isoformat()
    order.update({"pair": "EUR_USD", "strategy_name": "ML_LightGBM", "metadata": {"signal": {"timestamp": sig_ts}}})
    store = _Store()
    store.set_json(signal_key("EUR_USD", "ML_LightGBM", sig_ts), 321)
    email, tg = _FakeEmail(), _LinkTelegram()
    tg.links = store
    now = candles.index[-1].to_pydatetime() + timedelta(hours=1)
    assert send_trade_report(email, trade, now=now, load=lambda _id: order, fetch=_fake_fetch(candles), telegram=tg)
    assert tg.replies[0] == 321
    subject, html, text, _ = email.html[0]
    assert subject.startswith("🔵 ") and "Señal recibida:" in text


def test_signal_message_id_is_remembered_and_rejection_replies():
    import telegram_alerts
    from msg_links import reply_for_event
    from msg_links import signal_key
    from shared.config import settings
    from signal_chart import send_signal_report

    store = _Store()
    tg = _LinkTelegram()
    tg.links = store
    sig = {"pair": "XAU_USD", "direction": "sell", "strategy_name": "practica_ob", "entry_price": 3616.9,
           "stop_loss": 3649.5, "take_profit": 3567.9, "timestamp": "2026-12-28T04:00:00+00:00"}

    def broken(*a, **k):
        raise ConnectionError("sin internet")

    send_signal_report(None, sig, fetch=broken, telegram=tg)
    key = signal_key("XAU_USD", "practica_ob", sig["timestamp"])
    assert store.get_json(key) is None or store.get_json(key) > 0
    store.set_json(key, 777)
    alert = {"type": "signal_rejected", "pair": "XAU_USD", "strategy": "practica_ob",
             "reason": "Límite de posiciones abiertas alcanzado (3/3)", "timestamp": sig["timestamp"]}
    assert reply_for_event(settings.channel_risk_alerts, alert, store) == 777
    sent = []
    real = telegram_alerts.TelegramNotifier()
    real.send_message = lambda text, markdown=True, reply_to=None: sent.append((text, reply_to))
    real.send_risk_alert(alert, reply_to=777)
    assert sent[0][0].startswith("🟡 ❌ NO SE ABRIÓ") and "no te llegará su cierre" in sent[0][0] and sent[0][1] == 777


def test_email_retries_then_succeeds(monkeypatch):
    import email_alerts

    calls = {"n": 0}

    class SMTP:
        def __init__(self, *a, **k):
            calls["n"] += 1
            if calls["n"] < 3:
                raise ConnectionError("Connection unexpectedly closed")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            pass

        def login(self, *a):
            pass

        def sendmail(self, *a):
            pass

    waits = []
    monkeypatch.setattr(email_alerts.smtplib, "SMTP", SMTP)
    monkeypatch.setattr(email_alerts, "_sleep", waits.append)
    em = email_alerts.EmailNotifier(sender="a@b.com", app_password="x", recipient="c@d.com")
    assert em.send_html("s", "<p>h</p>", "t") and calls["n"] == 3 and waits == [15, 45]
