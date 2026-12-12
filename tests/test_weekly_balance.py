"""Balance semanal de señales: estadísticas en R, chequeo de confianza y cuándo se envía."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pandas as pd

from weekly_balance import build_balance, confidence_check, due_week, maybe_send_weekly_balance, prepare, stats

UTC = timezone.utc
NOW = datetime(2026, 12, 13, 21, 30, tzinfo=UTC)  # domingo 16:30 en Ecuador


def _rows(rs, strategy="practica", pair="USD_JPY", probs=None, days_ago=10):
    probs = probs or [0.5] * len(rs)
    return pd.DataFrame({
        "pair": [pair] * len(rs),
        "strategy_name": [strategy] * len(rs),
        "direction": ["buy"] * len(rs),
        "r_multiple": rs,
        "metadata": [{"signal": {"confidence": p}} for p in probs],
        "closed_at": [NOW - timedelta(days=days_ago)] * len(rs),
    })


def test_stats_en_r_y_sin_r_se_descarta():
    df = prepare(_rows([1.5, -1.0, None, 1.5]))
    s = stats(df)
    assert s["n"] == 3 and round(s["r_prom"], 3) == 0.667 and round(s["aciertos"]) == 67


def test_confianza_distingue_cuando_las_altas_rinden_mas():
    rs = [1.5] * 15 + [-1.0] * 15
    probs = [0.60] * 15 + [0.50] * 15
    assert "✅" in confidence_check(prepare(_rows(rs, probs=probs)))
    assert "❌" in confidence_check(prepare(_rows(rs, probs=probs[::-1])))
    assert "Aún no se sabe" in confidence_check(prepare(_rows(rs[:10], probs=probs[:10])))


def test_balance_separa_modelo_practica_y_compara_con_backtest():
    rows = pd.concat([_rows([1.5, -1.0]), _rows([1.5], strategy="ml", days_ago=2)], ignore_index=True)
    text = build_balance(rows, NOW, {"USD_JPY": {"expectativa_r": 0.11}}, ["USD_JPY", "XAU_USD"])
    assert "Modelo: 1 operaciones" in text and "Práctica: 2 operaciones" in text
    assert "aún pocas para concluir" in text
    assert "USD/JPY: modelo +1.50 R (1) · práctica +0.25 R (2) · práctica OB sin operaciones · backtest +0.11 R" in text
    assert "modelo sin operaciones · práctica sin operaciones" in text  # XAU_USD
    assert "Últimos 7 días: 1 operaciones" in text  # la del modelo; las de práctica son de hace 10 días


def test_balance_sin_operaciones_no_falla():
    assert "Modelo: sin operaciones cerradas" in build_balance(pd.DataFrame(), NOW, {}, ["EUR_USD"])


def test_due_week_solo_el_dia_y_desde_la_hora():
    assert due_week(NOW, None, 6, "16:00") == "2026-12-13"
    assert due_week(NOW, "2026-12-13", 6, "16:00") is None          # ya enviado
    assert due_week(NOW, None, 6, "17:00") is None                  # aún no es la hora
    assert due_week(NOW - timedelta(days=1), None, 6, "16:00") is None  # sábado


def test_maybe_send_marca_antes_y_no_repite():
    store = {}
    bus = MagicMock()
    bus.get_json.side_effect = lambda k: store.get(k)
    bus.set_json.side_effect = lambda k, v: store.__setitem__(k, v)
    sent = []
    send = lambda email, tg, now, bus: sent.append(now)
    assert maybe_send_weekly_balance(bus, None, None, NOW, send=send) == "2026-12-13"
    assert maybe_send_weekly_balance(bus, None, None, NOW + timedelta(minutes=1), send=send) is None
    assert len(sent) == 1


def test_atraso_de_datos_resumen_y_texto():
    from shared.data_lag import lag_minutes, record_lag, summarize

    open_ = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    assert lag_minutes(open_, "H1", datetime(2026, 12, 10, 15, 7, tzinfo=UTC)) == 7
    assert lag_minutes(open_.replace(tzinfo=None), "H1", datetime(2026, 12, 10, 14, 50, tzinfo=UTC)) == 0

    pushed = []
    bus = MagicMock()
    bus.push_json.side_effect = lambda key, value, n: pushed.append((key, value, n))
    assert record_lag(bus, "EUR_USD", open_, "H1", datetime(2026, 12, 10, 18, 5, tzinfo=UTC)) == 185
    assert pushed[0][0] == "state:data_lag:EUR_USD" and pushed[0][1]["min"] == 185.0

    entries = [{"min": m, "llego": (NOW - timedelta(days=1)).isoformat()} for m in [2, 3, 4, 5, 185]]
    entries.append({"min": 999, "llego": (NOW - timedelta(days=9)).isoformat()})  # fuera de la semana
    s = summarize(entries, NOW)
    assert s == {"n": 5, "mediana": 4, "p90": 185, "peor": 185, "tardias": 1}
    text = build_balance(pd.DataFrame(), NOW, {}, ["EUR_USD"], {"EUR_USD": entries, "XAU_USD": []})
    assert "EUR/USD: normal 4 min" in text and "peor 3 h 05 min" in text and "1 de 5 velas" in text
    assert "sin mediciones" in text
