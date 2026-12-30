"""Tarjeta corta de la señal y detalle aparte en Telegram."""

import pandas as pd

from bidask import mt5_levels
from signal_card import signal_card
from signal_chart import DETAIL_MARK, split_card
from telegram_alerts import split_message


def _sig(**kw):
    s = {"pair": "USD_JPY", "direction": "buy", "order_type": "limit", "strategy_name": "practica_ob",
         "entry_price": 162.282, "stop_loss": 162.189, "take_profit": 162.470, "confidence": 0.5,
         "expires_at": "2026-12-30T04:00:00+00:00", "metadata": {"ob": {"dir": "alcista"}, "tendencia_h4": "alcista"}}
    s.update(kw)
    return s


def test_card_is_short_and_has_what_is_needed():
    sig = _sig()
    candles = pd.DataFrame({"close": [162.760]}, index=[pd.Timestamp("2026-12-29T05:50Z")])
    an = {"favor": ["tendencia del diario", "tendencia de 4 horas"], "contra": ["precio en zona premium"]}
    lines = signal_card(sig, mt5_levels(sig, 5.4), an, candles, {"alarma_mercado": {"x": 1}}, "DEMO",
                        {"lots": 0.03, "loss": 2.5, "loss_min": 0.8})
    text = "\n".join(lines)
    assert len(lines) <= 16 and len(text) < 1024  # cabe como pie de la foto
    assert lines[0].endswith("COMPRA LIMITADA · USD/JPY · práctica OB · DEMO")
    assert "Entrada 162.282 · Stop 162.189 (−9.3 pips)" in text
    assert "TP1 162.375 (+9.3 pips · 1R)" in text
    assert "TP2 162.470 (+18.8 pips · 2R) ← aquí cierra el sistema" in text
    assert "TP3 162.561 (+27.9 pips · 3R)" in text
    assert "⌛ MT5: Vencimiento → 30.12.2026 06:00 (hora XM)" in text
    assert "Se activa con las velas en ≈" in text and "Spread 4.5×" in text
    assert "Tu lote: 0.03" in text and "⚡ Alarma de mercado" in text
    assert "✅ A favor: tendencia del diario" in text and "⚠️ En contra" in text
    assert "faltan 47.8 pips para la entrada" in text


def test_card_market_sell_from_model():
    sig = _sig(pair="XAU_USD", direction="sell", order_type="market", strategy_name="ML_LightGBM",
               entry_price=3616.64, stop_loss=3649.31, take_profit=3567.63, confidence=0.52, expires_at=None)
    text = "\n".join(signal_card(sig, mt5_levels(sig)))
    assert "VENTA · Oro (XAU/USD) · modelo" in text and "(a mercado)" in text
    assert "el modelo da 52 %" in text and "El stop salta con las velas" in text
    assert "Vencimiento" not in text and "faltan" not in text


def test_split_card_and_long_messages():
    card, detail = split_card("tarjeta\n\n" + DETAIL_MARK + "\nlínea 1\nlínea 2")
    assert card == "tarjeta" and detail.startswith("📚 DETALLE\nlínea 1")
    assert split_card("solo texto") == ("solo texto", None)
    parts = split_message("\n".join(f"línea {i:03d} " + "x" * 50 for i in range(200)), 1000)
    assert all(len(p) <= 1000 for p in parts) and len(parts) > 10
    assert "\n".join(parts).count("línea") == 200
    assert split_message("a" * 2500, 1000) == ["a" * 1000, "a" * 1000, "a" * 500]


def test_hd_chart_goes_as_document_and_never_breaks():
    from signal_chart import HD_CAPTION, send_hd

    class Tg:
        sent = []

        def send_document(self, data, filename, caption, reply_to=None):
            self.sent.append((filename, caption, reply_to, len(data)))

    tg = Tg()
    send_hd(tg, b"png", "USD_JPY_senal_4k.png", 7)
    assert tg.sent == [("USD_JPY_senal_4k.png", HD_CAPTION, 7, 3)]
    send_hd(object(), b"png", "x.png", None)  # sin send_document: no hace nada

    class Broken:
        def send_document(self, *a, **k):
            raise RuntimeError("caído")

    send_hd(Broken(), b"png", "x.png", None)  # un fallo no corta el resto del aviso


def test_charts_are_4k():
    import charts

    assert 11 * charts.DPI >= 3840


def test_context_is_short_and_does_not_repeat_the_card():
    from signal_card import context_lines

    sig = _sig(entry_price=161.993, stop_loss=161.853, take_profit=162.273)
    an = {"tfs": {"D": {"tendencia": "alcista"}, "H4": {"tendencia": "mixta"}, "H1": {"tendencia": "mixta"}},
          "ob_favor": ("H4", {"dir": "alcista", "bottom": 161.776, "top": 162.002, "tocado": False}),
          "liquidez": [{"nombre": "mínimos iguales", "precio": 162.552, "estado": "pendiente"},
                       {"nombre": "mínimos iguales", "precio": 161.766, "estado": "pendiente"},
                       {"nombre": "máximo", "precio": 162.100, "estado": "barrida"}],
          "objetivo_liquidez": {"nombre": "máximo de Asia", "precio": 162.859}}
    fib = [("M5", {"ratio": 1.4, "zona": "fuera"}), ("H4", {"ratio": 0.55, "zona": "dorada", "a_favor": True})]
    lines = context_lines(sig, an, mt5_levels(sig, 0.7), fib)
    text = "\n".join(lines)
    assert len(lines) <= 8
    assert "Tendencia: Diario ↑ · 4 h ↕ · 1 h ↕" in text
    assert "Entra en: OB alcista de 4 h 161.776–162.002 (sin tocar)" in text
    assert "Liquidez más cercana: arriba 162.552 · abajo 161.766" in text
    assert "Objetivo natural: máximo de Asia 162.859 (+86.6 pips)" in text
    assert "Fibonacci 4 h: entrada en el 55 % (zona 50–61.8 %) · a favor" in text
    assert "Spread ahora 0.7 pips" in text
    assert "TP1" not in text and "Stop" not in text and "Vencimiento" not in text  # eso ya está en la tarjeta
    assert context_lines({"pair": "EUR_USD"})[-1].startswith("📧")


def test_clean_chart_zones_and_signal_ob():
    from signal_chart import nearest_zones, signal_ob

    lv = {"resistencias": [{"precio": 1.0635, "toques": 2}, {"precio": 1.0700, "toques": 1}],
          "soportes": [{"precio": 1.0600, "toques": 3}]}
    # Un techo viejo por debajo de la entrada cuenta como soporte (lo más cercano a cada lado)
    assert nearest_zones(lv, 1.0669) == [("resistencia", {"precio": 1.0700, "toques": 1}),
                                          ("soporte", {"precio": 1.0635, "toques": 2})]
    assert nearest_zones({"resistencias": [], "soportes": []}, 1.0) == []
    ob = signal_ob({"metadata": {"ob": {"dir": "bajista", "top": 1.06842, "bottom": 1.06692,
                                        "vela": "2026-12-29T15:00:00+00:00"}}}, None)
    assert ob["dir"] == "bajista" and ob["tf"] == "H1" and ob["time"].hour == 15
    an = {"ob_favor": ("H4", {"dir": "alcista", "top": 2.0, "bottom": 1.0, "time": None})}
    assert signal_ob({"metadata": {}}, an)["tf"] == "H4"
    assert signal_ob({"metadata": {}}, None) is None
