"""
Prueba pre-registrada de la práctica OB con y sin filtro de 4 horas (config.yaml, ob_filtro_h4).
Solo con velas inventadas: aquí no se mira ningún resultado real.
"""
import numpy as np
import pandas as pd
import pytest

import run_ob_filtro_h4 as run
from ob_filtro import HISTORY, Params, find_signals, simulate
from shared.config import load_trading_config
from strategies.order_block import OrderBlockPracticeStrategy

HS, SLIP, COMM = 0.00005, 0.00003, 0.00007  # EUR_USD: medio spread, slippage y comisión por unidad


def _market_hours(n, start="2025-01-06"):
    """Velas H1 sin fin de semana (viernes 22:00 a domingo 22:00 UTC)."""
    idx = pd.date_range(start, periods=n * 2, freq="1h", tz="UTC")
    d, h = idx.dayofweek, idx.hour
    return idx[~((d == 5) | ((d == 4) & (h >= 22)) | ((d == 6) & (h < 22)))][:n]


def _walk(n, seed):
    rng = np.random.default_rng(seed)
    step = rng.standard_t(3, n) * 0.0008
    c = 1.10 + np.cumsum(step)
    o = np.r_[1.10, c[:-1]]
    wick = np.abs(rng.normal(0, 0.0004, (2, n)))
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + wick[0], "low": np.minimum(o, c) - wick[1], "close": c},
                        index=_market_hours(n))


@pytest.mark.parametrize("flt", [True, False])
def test_las_mismas_senales_que_la_estrategia_real(flt):
    df = _walk(1350, seed=4)
    live = OrderBlockPracticeStrategy(["EUR_USD"], {"exigir_tendencia_h4": flt})
    expected = []
    for t in range(HISTORY - 1, len(df)):
        sig = live.evaluate(df.iloc[t - HISTORY + 1:t + 1], "EUR_USD")
        if sig:
            expected.append((t, sig.direction.value, sig.entry_price, sig.stop_loss, sig.take_profit, sig.expires_at))
    got = [(s["t"], "buy" if s["d"] > 0 else "sell", round(s["entry"], 5), round(s["sl"], 5), round(s["tp"], 5),
            s["vence"].to_pydatetime()) for s in find_signals(df, Params(), flt)]
    assert len(expected) >= 3
    assert got == expected


def _bullish_ob(after):
    """Precio quieto, vela OB bajista, impulso alcista y luego `after` (velas OHLC). OB: 1.0990–1.1001."""
    rows = [(1.1, 1.1001, 1.0999, 1.1)] * (HISTORY + 10)
    rows += [(1.1, 1.1001, 1.0990, 1.0992), (1.0992, 1.1032, 1.0991, 1.1030), (1.1030, 1.1034, 1.1026, 1.1031)]
    rows += after
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"],
                        index=pd.date_range("2025-01-06", periods=len(rows), freq="1h", tz="UTC"))


def _one(after, flt=False):
    t = simulate(_bullish_ob(after), "EUR_USD", Params(financiamiento_anual_pct=0.0), flt)
    return t


def test_objetivo_con_costes():
    t = _one([(1.1031, 1.1031, 1.0999, 1.1005), (1.1005, 1.1060, 1.1004, 1.1055)])
    first = t.iloc[0]
    assert first["side"] == "buy" and first["entry_price"] == pytest.approx(1.1001)
    assert first["exit_reason"] == "tp"
    risk = first["entry_price"] - first["stop_loss"]
    assert first["r"] == pytest.approx(2 - (SLIP + COMM) / risk)
    assert first["r_opposite"] < -1


def test_en_la_vela_del_llenado_solo_cuenta_el_stop():
    t = _one([(1.1031, 1.1060, 1.0980, 1.1050)] + [(1.1050, 1.1052, 1.1048, 1.1050)] * 3)
    assert t.iloc[0]["exit_reason"] == "sl" and t.iloc[0]["r"] < -1


def test_el_spread_cuenta_para_llenar_la_compra():
    # El medio llega a 1.1001 justo, pero el ask queda medio spread por encima: no se llena
    t = _one([(1.1031, 1.1031, 1.1001, 1.1020)] + [(1.1020, 1.1021, 1.1019, 1.1020)] * 60)
    assert t.empty


def test_la_orden_vence_a_las_48_horas():
    t = _one([(1.1031, 1.1032, 1.1030, 1.1031)] * 50 + [(1.1031, 1.1031, 1.0999, 1.1005)] * 3)
    assert t.empty and t.attrs == {"señales": 1, "ordenes": 1, "vencidas": 1}


def test_el_filtro_descarta_la_tendencia_mixta():
    after = [(1.1031, 1.1031, 1.0999, 1.1005), (1.1005, 1.1060, 1.1004, 1.1055)]
    df = _bullish_ob(after)
    assert all(s["a_favor"] for s in find_signals(df, Params(), True))


def test_swap_en_yenes_y_una_operacion_a_la_vez():
    df = _walk(4000, seed=9) * 100  # ~110, como USD_JPY
    free, paid = (simulate(df, "USD_JPY", Params(financiamiento_anual_pct=f), False) for f in (0.0, 3.0))
    assert len(free) == len(paid) > 10
    assert (paid["r"] <= free["r"]).all() and (paid["r"] < free["r"]).any()
    assert (paid["signal_time"].iloc[1:].to_numpy() >= paid["exit_time"].iloc[:-1].to_numpy()).all()


def _weekend(ob_hour):
    """Señal en la primera vela del domingo 22:00, con la vela OB el viernes a `ob_hour`."""
    n = HISTORY + 10
    df = _bullish_ob([]).iloc[:n + 2]
    friday = pd.date_range(end=f"2025-06-06 {ob_hour}:00", periods=n + 1, freq="1h", tz="UTC")
    df.index = friday.append(pd.DatetimeIndex(["2025-06-08 22:00"], tz="UTC"))
    return OrderBlockPracticeStrategy(["EUR_USD"], {"exigir_tendencia_h4": False}), df


def test_orden_tras_el_fin_de_semana_no_vence_meses_despues():
    st, df = _weekend(21)
    assert st.evaluate(df, "EUR_USD") is None       # el OB ya cumplió 48 horas: no se avisa una orden vencida
    st.params["edad_max_velas"] = 72
    sig = st.evaluate(df, "EUR_USD")                # antes la vela parecía durar 49 h y vencía ~5 meses después
    assert sig.expires_at == pd.Timestamp("2025-06-09 21:00", tz="UTC").to_pydatetime()


# ------------------------------------------------------------------ decisión e informe

class _V:
    def __init__(self, label): self.label = label


def _s(exp, label="POSITIVO PERO NO CONCLUYENTE"):
    return {"n": 100, "exp": exp, "ret": exp * 100, "v": _V(label if exp > 0 else "SIN VENTAJA")}


@pytest.mark.parametrize("con,sin,expected", [
    ((0.05, 0.05), (0.10, 0.10), "QUITAR"),
    ((0.05, 0.12), (0.10, 0.10), "SIN CONCLUSIÓN"),
    ((0.10, 0.10), (0.05, 0.05), "MANTENER"),
    ((-0.20, -0.20), (-0.10, -0.10), "SIN CONCLUSIÓN"),  # pierde menos, pero pierde
    ((-0.10, -0.10), (-0.20, -0.20), "MANTENER"),
])
def test_regla_de_decision(con, sin, expected):
    assert run.decide({"con_filtro": tuple(map(_s, con)), "sin_filtro": tuple(map(_s, sin))}) == expected


def test_informe_completo_con_datos_inventados():
    cfg = load_trading_config()
    df = _walk(5000, seed=2)
    df.index = _market_hours(5000, start="2023-06-05")  # a los dos lados de la prueba final
    trades = {v: simulate(df, "EUR_USD", Params.from_config(cfg), f) for v, f in run.VARIANTS.items()}
    md = run.build_report(trades, {v: t.attrs for v, t in trades.items()}, cfg)
    assert "Decisión sobre el filtro" in md and "0.00114" in md and "en contra de 4 h" in md


def test_no_corre_antes_de_la_fecha(monkeypatch):
    cfg = load_trading_config()
    cfg["ob_filtro_h4"]["no_correr_antes"] = "2999-01-01"
    monkeypatch.setattr(run, "load_trading_config", lambda: cfg)
    monkeypatch.setattr("sys.argv", ["run_ob_filtro_h4.py"])
    with pytest.raises(SystemExit, match="Acordada"):
        run.main()
