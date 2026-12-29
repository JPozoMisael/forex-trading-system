"""Fibonacci en las señales: en qué parte del último movimiento cae la entrada."""

import matplotlib

matplotlib.use("Agg")

import pandas as pd
import pytest

from fib_signal import fib_flags, fib_lines, reading, signal_readings, zone_of


def _swing(lo=1.1000, hi=1.1100, up=True, n=40):
    """Movimiento lineal de `lo` a `hi` (o al revés) en velas de 1 hora."""
    idx = pd.date_range("2026-12-01", periods=n, freq="h", tz="UTC")
    step = (hi - lo) / (n - 1)
    closes = [lo + i * step for i in range(n)] if up else [hi - i * step for i in range(n)]
    df = pd.DataFrame({"close": closes}, index=idx)
    df["open"] = df["close"]
    df["high"] = df["close"] + 0.00001
    df["low"] = df["close"] - 0.00001
    return df


def test_zones():
    assert zone_of(-0.1)[0] == "extremo"
    assert zone_of(0.2)[0] == "poco_profundo"
    assert zone_of(0.45)[0] == "medio"
    assert zone_of(0.55)[0] == "dorada"
    assert zone_of(0.8)[0] == "profundo"
    assert zone_of(1.0)[0] == "profundo"
    assert zone_of(1.3)[0] == "fuera"


def test_buy_in_golden_zone_of_an_up_move_is_in_favor():
    df = _swing()
    r = reading(df, 1.1045, buy=True)  # ~55 % de retroceso de la subida
    assert r["tendencia"] == "alcista"
    assert r["ratio"] == pytest.approx(0.55, abs=0.01)
    assert r["zona"] == "dorada" and r["a_favor"]
    # Venta en el mismo sitio: contra el movimiento
    assert not reading(df, 1.1045, buy=False)["a_favor"]
    # Por debajo del inicio del movimiento: fuera, y no cuenta como a favor
    out = reading(df, 1.0950, buy=True)
    assert out["zona"] == "fuera" and not out["a_favor"]


def test_sell_mirror_and_flags_and_text():
    down = _swing(up=False)
    r = reading(down, 1.1062, buy=False)  # 62 % de retroceso de la bajada
    assert r["tendencia"] == "bajista" and r["zona"] == "profundo" and r["a_favor"]
    sig = {"pair": "EUR_USD", "direction": "sell", "entry_price": 1.1062, "order_type": "limit"}
    readings = signal_readings(sig, down, "H1", {"H4": _swing(1.09, 1.12, up=False)}, bars=40)
    assert [g for g, _ in readings] == ["H1", "H4"]
    flags = fib_flags(readings)
    assert flags["fib_H1_zona"] == "profundo" and flags["fib_H1_a_favor"] is True
    assert flags["fib_H4_ratio"] == pytest.approx((1.1062 - 1.09) / 0.03, abs=0.01)
    text = "\n".join(fib_lines("EUR_USD", readings, {"H1": "1 hora", "H4": "4 horas"}, limit=True))
    assert "🌀 FIBONACCI" in text and "ENTRADA de la orden limitada" in text
    assert "1 hora: bajada 1.11001 → 1.09999" in text and "a favor" in text


def test_no_data_no_reading():
    assert reading(None, 1.1, True) is None
    assert signal_readings({"pair": "EUR_USD", "direction": "buy"}, None, "H1", {}, 40) == []
    assert fib_lines("EUR_USD", [], {}) == []
