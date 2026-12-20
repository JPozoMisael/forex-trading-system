"""
Examen de reentrenamiento (config.yaml, sección reentrenamiento): calendario, que ningún
modelo vea el trimestre examinado, el veredicto y la programación en el monitoring.
Solo velas inventadas.
"""
import copy
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from ml.retrain_exam import (IGUAL, MEJOR, PEOR, ExamNotReady, compare, exam_frame, is_ready,
                             last_complete_quarter, plan_from_name, run_exam, train_until, trades_summary,
                             verdict, week_bootstrap_ci)
from shared.config import instrument_config, load_trading_config

UTC = timezone.utc


def _candles(start="2025-01-01", end="2026-10-20", seed=7) -> pd.DataFrame:
    idx = pd.date_range(start, end, freq="h", tz="UTC", inclusive="left")
    rng = np.random.default_rng(seed)
    close = 1.10 * np.exp(np.cumsum(rng.normal(0, 0.0012, len(idx))))
    open_ = np.r_[close[0], close[:-1]]
    wick = np.abs(rng.normal(0, 0.0006, len(idx)))
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + wick,
                         "low": np.minimum(open_, close) - wick, "close": close, "volume": 1.0}, index=idx)


@pytest.fixture(scope="module")
def cfg():
    c = copy.deepcopy(instrument_config(load_trading_config(), "EUR_USD"))
    c["modelo"]["lightgbm"] = dict(c["modelo"]["lightgbm"], n_estimators=20)  # rápido: solo se prueba la mecánica
    c["reentrenamiento"]["n_bootstrap"] = 300
    return c


@pytest.fixture(scope="module")
def exam(cfg):
    df = _candles()
    plan = plan_from_name("2026-T3")
    return df, plan, run_exam(df, cfg, "EUR_USD", plan, log=lambda *_: None)


# ------------------------------------------------------------------ calendario

def test_el_ultimo_trimestre_terminado():
    plan = last_complete_quarter(datetime(2026, 12, 20, tzinfo=UTC))
    assert plan.nombre == "2026-T3"
    assert plan.examen_desde == pd.Timestamp("2026-07-01", tz="UTC") == plan.retador_hasta
    assert plan.examen_hasta == pd.Timestamp("2026-10-01", tz="UTC")
    assert plan.campeon_hasta == pd.Timestamp("2026-04-01", tz="UTC")


def test_en_enero_se_examina_el_ultimo_trimestre_del_anio_anterior():
    plan = last_complete_quarter(datetime(2027, 1, 10, tzinfo=UTC))
    assert plan.nombre == "2026-T4" and plan.campeon_hasta == pd.Timestamp("2026-07-01", tz="UTC")
    assert plan_from_name("2026-t4") == plan


def test_trimestre_mal_escrito():
    with pytest.raises(ValueError):
        plan_from_name("2026-Q3")


def test_espera_unos_dias_tras_el_fin_del_trimestre():
    plan = plan_from_name("2026-T3")
    assert not is_ready(plan, datetime(2026, 10, 4, 23, tzinfo=UTC), 4)
    assert is_ready(plan, datetime(2026, 10, 5, tzinfo=UTC), 4)


# ------------------------------------------------------------------ sin mirar el futuro

def test_ningun_modelo_vio_el_trimestre_examinado(exam):
    _, plan, r = exam
    assert pd.Timestamp(r["modelos"]["campeon"]["hasta"]) < plan.campeon_hasta
    assert pd.Timestamp(r["modelos"]["retador"]["hasta"]) < plan.retador_hasta
    # El retador tiene ~3 meses más de datos
    assert r["modelos"]["retador"]["muestras"] - r["modelos"]["campeon"]["muestras"] > 2000


def test_solo_se_examinan_las_horas_del_trimestre(cfg):
    df, plan = _candles(), plan_from_name("2026-T3")
    champ = train_until(df, cfg, "EUR_USD", plan.campeon_hasta)
    chall = train_until(df, cfg, "EUR_USD", plan.retador_hasta)
    data = exam_frame(df, cfg, "EUR_USD", plan, champ, chall)
    assert data.index.min() == plan.examen_desde and data.index.max() < plan.examen_hasta
    assert len(data) == ((df.index >= plan.examen_desde) & (df.index < plan.examen_hasta)).sum()

    # Cambiar los precios posteriores al trimestre no cambia ninguna probabilidad (solo lo que pasó después)
    later = df.copy()
    after = later.index >= plan.examen_hasta
    later.loc[after, ["open", "high", "low", "close"]] *= 1.05
    data2 = exam_frame(later, cfg, "EUR_USD", plan, champ, chall)
    cols = ["p_long_campeon", "p_short_campeon", "p_long_retador", "p_short_retador"]
    pd.testing.assert_frame_equal(data[cols], data2[cols])


def test_sin_el_futuro_de_las_ultimas_horas_no_se_examina(cfg):
    df, plan = _candles(end="2026-10-01 12:00"), plan_from_name("2026-T3")
    champ = train_until(df, cfg, "EUR_USD", plan.campeon_hasta)
    with pytest.raises(ExamNotReady):
        exam_frame(df, cfg, "EUR_USD", plan, champ, champ)


# ------------------------------------------------------------------ veredicto

def test_veredicto():
    assert verdict(-0.003, -0.001) == MEJOR
    assert verdict(0.001, 0.004) == PEOR
    assert verdict(-0.002, 0.001) == IGUAL
    assert verdict(float("nan"), float("nan")) == IGUAL


def test_bootstrap_por_semanas():
    idx = pd.date_range("2026-07-01", periods=24 * 7 * 6, freq="h", tz="UTC")
    lo, hi = week_bootstrap_ci(pd.Series(-0.01 + np.sin(np.arange(len(idx))) * 0.001, index=idx), 300, 42)
    assert lo <= hi < 0
    lo, hi = week_bootstrap_ci(pd.Series(0.0, index=idx[:5]), 300, 42)  # una sola semana: no se concluye
    assert np.isnan(lo) and np.isnan(hi)


def test_resultado_completo(exam):
    _, _, r = exam
    assert r["horas"] == 24 * 92 and r["semanas"] >= 13
    assert r["veredicto"] in (MEJOR, PEOR, IGUAL)
    assert r["ic_bajo"] <= r["diferencia"] <= r["ic_alto"]
    assert r["diferencia"] == pytest.approx(r["error_retador"] - r["error_campeon"])
    assert 0 < r["error_promedio"] < 1


def test_horas_en_que_habria_operado():
    idx = pd.date_range("2026-07-01", periods=4, freq="h", tz="UTC")
    data = pd.DataFrame({"p_long_x": [0.6, 0.55, 0.2, 0.1], "p_short_x": [0.1, 0.1, 0.7, 0.3],
                         "res_long": ["tp", "sl", "tp", "sl"], "res_short": ["sl", "sl", "ninguno", "tp"]}, index=idx)
    t = trades_summary(data, "x", 0.5, 1.5)
    assert (t["n"], t["tp"], t["sl"]) == (3, 1, 1)
    assert t["r_aprox"] == pytest.approx((1.5 - 1) / 3)


def test_el_campeon_es_la_referencia_del_promedio(cfg):
    idx = pd.date_range("2026-07-01", periods=24 * 14, freq="h", tz="UTC")
    data = pd.DataFrame({"p_long_campeon": 0.4, "p_short_campeon": 0.4, "p_long_retador": 0.4,
                         "p_short_retador": 0.4, "res_long": "tp", "res_short": "sl"}, index=idx)

    class _M:
        meta = {"tasa_base_long": 0.4, "tasa_base_short": 0.4}

    class _S:
        model = _M()

    r = compare(data, _S(), cfg)
    assert r["error_campeon"] == pytest.approx(r["error_promedio"]) and r["veredicto"] == IGUAL


# ------------------------------------------------------------------ programación (monitoring)

class _Bus:
    def __init__(self):
        self.data = {}

    def get_json(self, key):
        return self.data.get(key)

    def set_json(self, key, value):
        self.data[key] = value


def test_el_monitoring_lo_lanza_una_vez_por_trimestre():
    from retrain_job import maybe_start_retrain_exam

    bus, launched = _Bus(), []
    assert maybe_start_retrain_exam(bus, datetime(2026, 10, 3, tzinfo=UTC), launched.append) is None
    assert maybe_start_retrain_exam(bus, datetime(2026, 12, 20, tzinfo=UTC), launched.append) == "2026-T3"
    assert maybe_start_retrain_exam(bus, datetime(2026, 12, 21, tzinfo=UTC), launched.append) is None
    assert maybe_start_retrain_exam(bus, datetime(2027, 1, 6, tzinfo=UTC), launched.append) == "2026-T4"
    assert launched == ["2026-T3", "2026-T4"]
