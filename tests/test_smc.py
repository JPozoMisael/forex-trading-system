"""
Análisis por temporalidad (smc.py): order blocks, estructura, liquidez y barridos con
velas armadas a mano, el texto de la señal, el del cierre y la comparación del balance.
"""
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from smc import (analysis_lines, analyze, fvg, liquidity, nearest_ob, order_blocks, storable, structure)

UTC = timezone.utc


def _df(ohlc, start=datetime(2026, 12, 7, 0, tzinfo=UTC), minutes=60):
    idx = pd.date_range(start, periods=len(ohlc), freq=f"{minutes}min", tz=UTC)
    return pd.DataFrame(ohlc, columns=["open", "high", "low", "close"], index=idx, dtype=float)


def _flat(n, price=1.1000, step=0.0002):
    """Velas pequeñas alternando color alrededor de `price` (ATR ~ 2*step)."""
    out = []
    for i in range(n):
        o = price + (step / 2 if i % 2 else -step / 2)
        c = price - (step / 2 if i % 2 else -step / 2)
        out.append((o, max(o, c) + step / 2, min(o, c) - step / 2, c))
    return out


def _bull_ob_series():
    """25 velas planas, una bajista (el OB), impulso de 3 velas alcistas que rompe el máximo de 20."""
    rows = _flat(25)
    rows.append((1.1002, 1.1004, 1.0990, 1.0992))          # vela OB: bajista, 1.0990–1.1004
    rows += [(1.0992, 1.1012, 1.0991, 1.1010), (1.1010, 1.1030, 1.1009, 1.1028),
             (1.1028, 1.1045, 1.1027, 1.1044)]              # impulso alcista (~5 ATR) y rompe 1.1003
    rows += [(1.1044, 1.1048, 1.1036, 1.1040)] * 3
    return rows


def test_detecta_order_block_alcista_sin_tocar():
    df = _df(_bull_ob_series())
    obs = order_blocks(df)
    bull = [o for o in obs if o["dir"] == "alcista"]
    assert len(bull) == 1
    ob = bull[0]
    assert ob["idx"] == 25 and ob["bottom"] == 1.0990 and ob["top"] == 1.1004 and not ob["tocado"]
    assert nearest_ob(obs, 1.1040, True) is ob


def test_order_block_tocado_e_invalidado():
    rows = _bull_ob_series() + [(1.1040, 1.1041, 1.1000, 1.1006)]  # vuelve a la zona
    ob = [o for o in order_blocks(_df(rows)) if o["dir"] == "alcista"][0]
    assert ob["tocado"]
    rows += [(1.1006, 1.1007, 1.0980, 1.0985)]                     # cierra debajo: deja de valer
    assert not [o for o in order_blocks(_df(rows)) if o["dir"] == "alcista"]


def test_sin_impulso_suficiente_no_hay_ob():
    rows = _flat(25) + [(1.1002, 1.1004, 1.0998, 1.0999), (1.0999, 1.1006, 1.0998, 1.1005)] + _flat(3)
    assert not [o for o in order_blocks(_df(rows)) if o["dir"] == "alcista"]


def test_estructura_bos_y_choch():
    # Sube con giros (BOS alcista) y luego rompe el último mínimo (CHoCH bajista)
    up = [1.10, 1.102, 1.101, 1.104, 1.103, 1.106, 1.105, 1.108]
    rows = []
    for a, b in zip(up, up[1:]):
        for p in np.linspace(a, b, 4)[1:]:
            rows.append((p - 0.0002, p + 0.0003, p - 0.0004, p))
    s = structure(_df(rows))
    assert s and s["dir"] == "alcista" and s["tipo"] == "BOS"
    for p in np.linspace(1.108, 1.096, 12):
        rows.append((p + 0.0002, p + 0.0004, p - 0.0003, p))
    s = structure(_df(rows))
    assert s["dir"] == "bajista" and s["tipo"] == "CHoCH"


def test_liquidez_minimos_iguales_y_barrido():
    rows = _flat(10)
    rows[3] = (1.1000, 1.1002, 1.0980, 1.0995)   # mínimo 1.0980
    rows[7] = (1.1000, 1.1002, 1.0980, 1.0995)   # mínimo igual
    rows += _flat(6)
    df = _df(rows)
    lv = [x for x in liquidity(df) if x["nombre"] == "mínimos iguales"]
    assert lv and lv[0]["precio"] == 1.0980 and lv[0]["estado"] == "pendiente"
    rows.append((1.0995, 1.0999, 1.0975, 1.0992))  # la mecha cruza 1.0980 y cierra arriba: barrido
    lv = [x for x in liquidity(_df(rows)) if x["nombre"] == "mínimos iguales"][0]
    assert lv["estado"] == "barrida" and lv["reciente"]


def test_fvg_alcista_sin_llenar():
    rows = _flat(5) + [(1.1000, 1.1003, 1.0999, 1.1002), (1.1002, 1.1030, 1.1001, 1.1028),
                       (1.1028, 1.1040, 1.1015, 1.1035)]
    g = fvg(_df(rows), 1.1035)
    assert g and g["dir"] == "alcista" and g["bottom"] == 1.1003 and g["top"] == 1.1015


def test_analisis_completo_flags_y_texto():
    h1 = _df(_flat(200) + _bull_ob_series()[25:] + [(1.1040, 1.1041, 1.1003, 1.1006)])
    price = 1.1006
    an = analyze({"H1": h1, "M15": _df(_flat(80), minutes=15)}, price, buy=True)
    f = an["flags"]
    assert f["ob_favor"] and not f["ob_favor_sin_tocar"] and not f["ob_contra"]
    assert "entra en un OB alcista de 1 hora" in an["favor"]
    lines = analysis_lines("EUR_USD", an, price)
    text = "\n".join(lines)
    assert "📐 ANÁLISIS POR TEMPORALIDAD" in text and "1 hora:" in text and "15 min:" in text
    assert "🎯 ENTRADA: 1.10060, dentro o junto al OB alcista de 1 hora" in text
    assert "✅ A favor:" in text and "⚠️ En contra:" in text
    st = storable(an, lines)
    import json
    json.dumps(st)  # se puede guardar en JSONB
    assert "obs" not in st["tfs"]["H1"]


def test_cierre_repite_el_analisis_de_entrada():
    from trade_report import entry_context_lines

    ctx = {"analisis": {"lineas": ["", "📐 ANÁLISIS…", "1 hora: alcista", "🎯 ENTRADA: 1.10060.", "🤖 Decide…"]}}
    lines = entry_context_lines(ctx, "H4")
    text = "\n".join(lines)
    assert "El modelo decide con velas de" in text and "velas de 4 horas para ver el detalle" in text
    assert "📐 AL ENTRAR" in text and "1 hora: alcista" in text and "🤖" not in text
    assert "Sin análisis de entrada guardado" in "\n".join(entry_context_lines(None, "M5"))


def test_balance_compara_con_y_sin_order_block():
    from weekly_balance import build_balance

    now = datetime(2026, 12, 13, 21, 30, tzinfo=UTC)
    rows = pd.DataFrame({
        "pair": ["EUR_USD"] * 24, "strategy_name": ["practica"] * 24, "direction": ["buy"] * 24,
        "r_multiple": [1.5] * 12 + [-1.0] * 12,
        "metadata": [{"signal": {"confidence": 0.5}}] * 24,
        "closed_at": [now - timedelta(days=2)] * 24,
        "flags": [{"ob_favor": True, "a_favor": 3, "en_contra": 1}] * 12 + [{"ob_favor": False}] * 12,
    })
    text = build_balance(rows, now, {}, ["EUR_USD"])
    assert "• Order block a favor: con +1.50 R (12) · sin -1.00 R (12)" in text
    few = build_balance(rows.head(5), now, {}, ["EUR_USD"])
    assert "Aún pocas: hay 5 operaciones cerradas con análisis" in few


def _ob(bottom, top, d="alcista", tocado=False):
    return {"dir": d, "bottom": bottom, "top": top, "tocado": tocado, "idx": 0, "fin": 1,
            "time": pd.Timestamp("2026-12-10 10:00", tz="UTC")}


def test_order_blocks_cercanos_de_todas_las_temporalidades():
    from smc import nearby_obs, ob_lines

    an = {"tfs": {"D": {"obs": [_ob(1.20, 1.21, "bajista")]},
                  "H4": {"obs": [_ob(1.099, 1.101, tocado=True)]},
                  "H1": {"obs": [_ob(1.01 + i / 100, 1.015 + i / 100) for i in range(5)]}}}
    obs = nearby_obs(an, 1.10)
    assert [ob["tf"] for ob in obs] == ["D", "H4", "H1", "H1", "H1"]  # de arriba a abajo, 3 por lado
    assert min(ob["bottom"] for ob in obs) == pytest.approx(1.03)     # se quedan los más cercanos
    text = "\n".join(ob_lines("EUR_USD", an, 1.10))
    assert "Diario bajista (zona de venta): 1.20000–1.21000 · sin tocar" in text
    assert "4 horas alcista (zona de compra): 1.09900–1.10100 · ya tocado · el precio está dentro" in text
    assert "ninguno vigente" in ob_lines("EUR_USD", {"tfs": {"H1": {"obs": []}}}, 1.10)[0]


def test_el_grafico_marca_solo_los_order_blocks_visibles():
    import matplotlib.pyplot as plt
    from signal_chart import draw_smc

    index = pd.date_range("2026-12-10", periods=60, freq="h", tz="UTC")
    an = {"tfs": {"H4": {"obs": [_ob(1.09, 1.095)]}, "D": {"obs": [_ob(1.20, 1.21, "bajista")]}}, "liquidez": []}
    fig, ax = plt.subplots()
    assert draw_smc(ax, an, index, 1.10, 1.08, 1.12, 5) == 1
    assert ax.patches[0].get_x() == 9.5  # empieza en la vela que lo formó (10:00)
    assert [t.get_text() for t in ax.texts] == ["OB 4 h alcista · sin tocar 1.09000–1.09500"]
    plt.close(fig)
