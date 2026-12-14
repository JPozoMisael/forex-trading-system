"""Hueco (FVG) en el impulso del order block: detección, señal y balance. Solo medición."""
from shared.smc_core import impulse_gap


def test_hueco_en_el_impulso():
    # vela OB, impulso de 1 vela, vela siguiente: la mecha de la 3.ª no toca la de la 1.ª
    assert impulse_gap([10, 14, 15], [9, 9.5, 11], True, 1) is True
    assert impulse_gap([10, 14, 15], [9, 9.5, 10], True, 1) is False   # se tocan: no hay hueco
    assert impulse_gap([10, 14], [9, 9.5], True, 1) is None            # falta la vela siguiente
    assert impulse_gap([10, 9.5, 8], [9, 6, 5], False, 1) is True      # venta, en espejo
    assert impulse_gap([10, 12, 13], [9, 9.5, 11], True, 2) is True    # ya se sabe sin la última
    # un hueco posterior al impulso no cuenta
    assert impulse_gap([10, 14, 15, 30], [9, 9.5, 10, 20], True, 1) is False


def test_la_senal_guarda_y_dice_si_hubo_hueco():
    from email_alerts import ob_practice_lines
    from strategies.order_block import OrderBlockPracticeStrategy
    from test_limit_orders import _uptrend_with_ob

    df, _ = _uptrend_with_ob()
    sig = OrderBlockPracticeStrategy(["EUR_USD"]).evaluate(df, "EUR_USD")
    ob = sig.metadata["ob"]
    assert ob["fvg"] is True and ob["impulso"] >= 1
    data = sig.model_dump(mode="json")
    assert any("HUECO (FVG)" in x and "sí" in x for x in ob_practice_lines(data))
    data["metadata"]["ob"]["fvg"] = None
    assert any("aún no se sabe" in x for x in ob_practice_lines(data))
    for k in ("fvg", "impulso"):
        data["metadata"]["ob"].pop(k)
    assert not any("HUECO" in x for x in ob_practice_lines(data))      # señales anteriores


def test_balance_compara_con_y_sin_hueco():
    from weekly_balance import gap_lines, gap_outcomes

    calls = []

    def candles(pair, start, n):
        calls.append((pair, start, n))
        return [{"high": 10, "low": 9}, {"high": 14, "low": 9.5}, {"high": 15, "low": 11}]

    base = {"pair": "EUR_USD", "direction": "buy"}
    orders = [{**base, "r_multiple": 2.0, "ob": {"vela": "v", "impulso": 1, "fvg": None}},
              {**base, "r_multiple": -1.0, "ob": {"vela": "v", "impulso": 2, "fvg": False}},
              {**base, "r_multiple": -1.0, "ob": {"vela": "v"}}, {**base, "r_multiple": 1.0, "ob": None}]
    out = gap_outcomes(orders, candles)
    assert out == [{"fvg": True, "r": 2.0}, {"fvg": False, "r": -1.0}]  # las viejas no entran
    assert calls == [("EUR_USD", "v", 3)]
    text = "\n".join(gap_lines(out))
    assert "Con hueco: 1 operaciones" in text and "Sin hueco: 1 operaciones" in text and "hacen falta 30" in text
    assert "Aún no hay" in gap_lines([])[1]
    assert "sin operaciones cerradas" in "\n".join(gap_lines(out[:1]))
