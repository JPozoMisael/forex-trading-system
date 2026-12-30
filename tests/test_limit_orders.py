"""
Órdenes limitadas (práctica de order block): la estrategia que las emite, el simulador que
las llena o las vence, el gestor de órdenes, la reconciliación y que MT5 las rechace.
Sin BD ni Redis: broker, repositorio y cursor en memoria.
"""
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from brokers import Broker, SimulatedBroker
from order_manager import OrderManager
from reconciliation import OrderReconciliation
from shared.models import OrderRequest, OrderSide, OrderStatus, OrderType, Signal
from test_execution import FakeBroker, FakeBus, FakeRepo

UTC = timezone.utc
T0 = datetime(2026, 12, 7, 0, tzinfo=UTC)


# ------------------------------------------------------------------ estrategia

def _uptrend_with_ob(n=900):
    """Subida suave (tendencia de 4 h alcista) y al final un OB alcista sin tocar."""
    rows = []
    p = 1.0500
    for i in range(n):
        o = p
        c = p + (0.00012 if i % 3 else -0.00006)
        rows.append((o, max(o, c) + 0.0001, min(o, c) - 0.0001, c))
        p = c
    top = p + 0.0001
    rows.append((p, top, p - 0.0012, p - 0.0010))           # vela OB bajista
    q = p - 0.0010
    for _ in range(3):                                      # impulso alcista fuerte y limpio
        rows.append((q, q + 0.0032, q - 0.0001, q + 0.0030))
        q += 0.0030
    rows += [(q, q + 0.0004, q - 0.0003, q + 0.0001)] * 2   # no vuelve a la zona
    idx = pd.date_range(T0, periods=len(rows), freq="1h", tz=UTC)
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx), n


def test_estrategia_emite_orden_limitada_en_el_borde_del_ob():
    from strategies.order_block import OrderBlockPracticeStrategy

    df, ob_i = _uptrend_with_ob()
    st = OrderBlockPracticeStrategy(["EUR_USD"])
    assert st.supports("EUR_USD", "H1") and not st.supports("GBP_USD", "H1") and not st.supports("EUR_USD", "M5")
    sig = st.evaluate(df, "EUR_USD")
    assert sig is not None and sig.order_type == OrderType.LIMIT and sig.direction.value == "buy"
    ob = df.iloc[ob_i]
    assert sig.entry_price == round(ob["high"], 5)              # borde del OB más cercano al precio
    assert sig.stop_loss < ob["low"]                           # el otro borde más el buffer
    risk = sig.entry_price - sig.stop_loss
    assert sig.take_profit == pytest.approx(sig.entry_price + 2 * risk, abs=3e-5)  # precios redondeados a 5 decimales
    assert sig.expires_at == (df.index[ob_i] + pd.Timedelta(hours=48)).to_pydatetime()
    assert sig.strategy_name == "practica_ob" and sig.metadata["ob"]["dir"] == "alcista"
    assert st.evaluate(df, "EUR_USD") is None                  # el mismo OB no se avisa dos veces


def test_ob_ya_avisado_antes_del_redeploy_no_se_repite():
    from strategies.order_block import OrderBlockPracticeStrategy

    df, ob_i = _uptrend_with_ob()
    first = OrderBlockPracticeStrategy(["EUR_USD"]).evaluate(df, "EUR_USD")
    vela = first.metadata["ob"]["vela"]                         # lo que queda guardado en signals.metadata
    st = OrderBlockPracticeStrategy(["EUR_USD"])                # el proceso nuevo tras el redeploy
    assert st.remember([("EUR_USD", vela), ("GBP_USD", "no es fecha")]) == 1  # lo ilegible se ignora
    assert st.evaluate(df, "EUR_USD") is None
    # Otro par con la misma hora no queda bloqueado; una hora sin zona se toma como UTC
    st2 = OrderBlockPracticeStrategy(["EUR_USD"])
    st2.remember([("USD_JPY", vela), ("EUR_USD", df.index[ob_i].tz_localize(None).isoformat())])
    assert st2.evaluate(df, "EUR_USD") is None
    st3 = OrderBlockPracticeStrategy(["EUR_USD"])
    st3.remember([("USD_JPY", vela)])
    assert st3.evaluate(df, "EUR_USD") is not None


def test_estrategia_venta_en_espejo_y_ob_viejo():
    from strategies.order_block import OrderBlockPracticeStrategy

    df, _ = _uptrend_with_ob()
    down = df.copy()
    # Espejo de precios: tendencia bajista y OB bajista
    mirror = 2 * 1.06 - df[["open", "high", "low", "close"]]
    down["open"], down["close"] = mirror["open"], mirror["close"]
    down["high"], down["low"] = mirror["low"], mirror["high"]
    st = OrderBlockPracticeStrategy(["EUR_USD"])
    sig = st.evaluate(down, "EUR_USD")
    assert sig is not None and sig.direction.value == "sell"   # el espejo da una VENTA limitada coherente
    st2 = OrderBlockPracticeStrategy(["EUR_USD"], {"edad_max_velas": 1})
    assert st2.evaluate(df, "EUR_USD") is None                 # OB demasiado viejo


# ------------------------------------------------------------------ simulador

class _Cur:
    def __init__(self, rows): self.rows = rows
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, *a): pass
    def fetchall(self): return self.rows


def _sim(price, candles=()):
    sim = SimulatedBroker(dsn="postgresql://nadie")
    sim._last_close = lambda pair: price
    sim._cursor = lambda: _Cur(list(candles))
    return sim


def _limit_req(**kw):
    data = dict(order_id=7, pair="EUR_USD", direction=OrderSide.BUY, units=50_000, volume_lots=0.5,
                order_type=OrderType.LIMIT, entry_price=1.0850, stop_loss=1.0830, take_profit=1.0890,
                strategy_name="practica_ob", expires_at=datetime.now(UTC) + timedelta(hours=10))
    data.update(kw)
    return OrderRequest(**data)


def test_simulador_coloca_en_espera_o_llena_si_ya_esta_el_precio():
    r = _sim(1.0870).place_limit(_limit_req())                  # el precio está arriba: espera
    assert r["ok"] and r["filled"] is False and r["ticket"].startswith("SIM_LMT_")
    r = _sim(1.0845).place_limit(_limit_req())                  # el precio ya está debajo del límite
    assert r["ok"] and r["filled"] and r["price"] < 1.0850 and r["sl"] == 1.0830 and r["tp"] == 1.0890
    assert not _sim(1.0820).place_limit(_limit_req())["ok"]     # ya pasó el stop
    assert not _sim(1.0870).place_limit(_limit_req(expires_at=datetime.now(UTC) - timedelta(minutes=1)))["ok"]


def _working_row(expires, **kw):
    row = dict(id=7, pair="EUR_USD", direction="buy", entry_price=1.0850, stop_loss=1.0830, take_profit=1.0890,
               units=50_000, volume_lots=0.5, status="working", execution_mode="sim", broker_ticket="SIM_LMT_X",
               strategy_name="practica_ob",
               metadata={"signal": {"timestamp": "2026-12-10T10:00:00Z", "expires_at": expires, "order_type": "limit"}})
    row.update(kw)
    return row


def test_simulador_llena_cuando_el_ask_llega_al_limite_y_vence_si_no():
    c = lambda h, low, high: {"timestamp": datetime(2026, 12, 10, h, tzinfo=UTC), "low": low, "high": high}
    # 11:00 se acerca pero el ask (medio + medio spread) no llega; 12:00 sí
    sim = _sim(1.0870, [c(11, 1.08505, 1.0870), c(12, 1.0846, 1.0860)])
    st = sim.limit_status(_working_row("2026-12-11T10:00:00Z"))
    assert st == {"fill": 1.0850, "at": datetime(2026, 12, 10, 12, tzinfo=UTC)}
    # Vence: las velas desde la de vencimiento no cuentan y ya pasó la hora
    sim = _sim(1.0870, [c(11, 1.0860, 1.0870), c(12, 1.0840, 1.0860)])
    st = sim.limit_status(_working_row("2026-12-10T12:00:00Z"))
    assert "cancel" in st and "Vencida" in st["cancel"]
    # Sin llenar y sin vencer: sigue esperando
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    assert _sim(1.0870, [c(11, 1.0860, 1.0870)]).limit_status(_working_row(future)) is None


def test_en_la_vela_del_llenado_solo_cuenta_el_stop():
    fill = datetime(2026, 12, 10, 12, tzinfo=UTC)
    row = _working_row("2026-12-11T10:00:00Z", status="filled", opened_at=fill)
    c = lambda t, low, high: {"timestamp": t, "low": low, "high": high}
    # La vela del llenado también tocó el objetivo: no cuenta (no se sabe si fue antes de entrar)
    sim = _sim(1.0870, [c(fill, 1.0846, 1.0895), c(fill + timedelta(hours=1), 1.0860, 1.0895)])
    res = sim.closed_result(row)
    assert res["exit_reason"] == "tp" and res["closed_at"] == fill + timedelta(hours=1)
    # Si en la vela del llenado tocó el stop, cuenta como stop
    sim = _sim(1.0870, [c(fill, 1.0825, 1.0895)])
    assert sim.closed_result(row)["exit_reason"] == "sl"


# ------------------------------------------------------------------ gestor de órdenes y reconciliación

class LimitRepo(FakeRepo):
    def mark_working(self, order_id, ticket):
        if self.rows[order_id]["status"] == "submitting":
            self.rows[order_id].update(status="working", broker_ticket=ticket)

    def mark_filled(self, order_id, ticket, price, sl, tp, lots, units, opened_at=None):
        super().mark_filled(order_id, ticket, price, sl, tp, lots, units)
        if opened_at is not None:
            self.rows[order_id]["opened_at"] = opened_at


class LimitBroker(FakeBroker):
    mode = "sim"

    def __init__(self):
        super().__init__()
        self.place = {"ok": True, "filled": False, "ticket": "SIM_LMT_1"}
        self.status = None

    def place_limit(self, req):
        self.sent.append(req)
        return self.place

    def limit_status(self, row):
        return self.status


def _setup():
    broker, repo = LimitBroker(), LimitRepo()
    repo.add(id=7, pair="EUR_USD", direction="buy", units=50_000, volume_lots=0.5, status="pending",
             entry_price=1.0850, stop_loss=1.0830, take_profit=1.0890, strategy_name="practica_ob")
    return broker, repo, OrderManager(broker, repo)


def test_orden_limitada_queda_en_espera_sin_avisar():
    broker, repo, mgr = _setup()
    assert mgr.execute_order(_limit_req()) is None
    assert repo.rows[7]["status"] == "working" and repo.rows[7]["broker_ticket"] == "SIM_LMT_1"
    assert broker.sent and not broker.sent[0].order_type == OrderType.MARKET


def test_orden_limitada_que_se_llena_al_colocarla_se_avisa():
    broker, repo, mgr = _setup()
    broker.place = {"ok": True, "filled": True, "ticket": "SIM_1", "price": 1.0849, "sl": 1.0830, "tp": 1.0890,
                    "volume": 0.5}
    ex = mgr.execute_order(_limit_req())
    assert ex.status == OrderStatus.FILLED and ex.entry_price == 1.0849 and repo.rows[7]["status"] == "filled"


def test_reconciliacion_llena_y_publica_o_cancela_y_avisa():
    broker, repo, mgr = _setup()
    mgr.execute_order(_limit_req())
    repo.rows[7]["updated_at"] = datetime.now(UTC) - timedelta(minutes=5)
    bus = FakeBus()
    rec = OrderReconciliation(broker, repo, bus)
    at = datetime(2026, 12, 10, 12, tzinfo=UTC)
    broker.status = {"fill": 1.0850, "at": at}
    rec._check_working()
    row = repo.rows[7]
    assert row["status"] == "filled" and row["entry_price"] == 1.0850 and row["opened_at"] == at
    channel, ex = bus.published[-1]
    assert channel.endswith("executed") and ex.status == OrderStatus.FILLED and ex.metadata["limitada"]

    broker2, repo2, mgr2 = _setup()
    mgr2.execute_order(_limit_req())
    bus2 = FakeBus()
    broker2.status = {"cancel": "Vencida: el precio no llegó"}
    OrderReconciliation(broker2, repo2, bus2)._check_working()
    assert repo2.rows[7]["status"] == "cancelled"
    assert bus2.published[-1][1]["type"] == "limit_expired"


def test_mt5_y_cualquier_broker_sin_soporte_rechaza_las_limitadas():
    broker, repo, _ = _setup()

    class NoLimit(FakeBroker):
        mode = "mt5"

    nl = NoLimit()
    assert Broker.place_limit(nl, _limit_req())["ok"] is False
    mgr = OrderManager(nl, repo)
    ex = mgr.execute_order(_limit_req())
    assert ex.status == OrderStatus.REJECTED and "simulación" in ex.error
    assert nl.sent == []  # nunca se mandó nada al broker


# ------------------------------------------------------------------ mensajes

def test_aviso_de_senal_limitada_explica_la_espera():
    from email_alerts import signal_message

    sig = Signal(pair="EUR_USD", strategy_name="practica_ob", direction="buy", confidence=0.5,
                 entry_price=1.0850, stop_loss=1.0830, take_profit=1.0890, order_type="limit",
                 expires_at=datetime(2026, 12, 12, 15, tzinfo=UTC),
                 metadata={"ob": {"dir": "alcista", "top": 1.0850, "bottom": 1.0835, "vela": "2026-12-10T10:00:00+00:00"},
                           "tendencia_h4": "alcista", "rr": 2.0}).model_dump(mode="json")
    subject, body = signal_message(sig)
    assert "LIMITADA" in subject and "práctica OB" in subject
    assert "order block alcista SIN TOCAR" in body and "ORDEN LIMITADA" in body and "Vence el" in body
    assert "confianza" not in body  # no es un modelo: no hay probabilidad que mostrar


# ------------------------------------------------------------------ línea de MT5 y velas de 1 minuto (2026-12-30)

def test_stop_y_objetivo_con_la_linea_de_mt5():
    from brokers import _hit

    half = 0.25  # oro: medio spread típico de XM (50 pips de 0.01)
    # Compra: el precio medio bajó a 10 centavos del stop, pero el BID (medio − 0.25) sí lo tocó
    assert _hit({"low": 3600.10, "high": 3610}, True, 3600.0, 3630.0, half) == ("sl", 3600.0)
    # Compra: el medio pasó el objetivo por 10 centavos, pero el BID no llegó
    assert _hit({"low": 3605, "high": 3630.10}, True, 3600.0, 3630.0, half) is None
    assert _hit({"low": 3605, "high": 3630.30}, True, 3600.0, 3630.0, half) == ("tp", 3630.0)
    # Venta: se cierra con el ASK (medio + 0.25)
    assert _hit({"low": 3590, "high": 3629.80}, False, 3630.0, 3600.0, half) == ("sl", 3630.0)
    assert _hit({"low": 3600.10, "high": 3620}, False, 3630.0, 3600.0, half) is None
    # La vela del llenado de una limitada: solo cuenta el stop
    assert _hit({"low": 3605, "high": 3640}, True, 3600.0, 3630.0, half, allow_tp=False) is None


def _m1(start, rows):
    import pandas as pd

    idx = pd.date_range(start, periods=len(rows), freq="1min", tz="UTC")
    return pd.DataFrame({"high": [h for _, h in rows], "low": [lo for lo, _ in rows]}, index=idx)


def test_minute_feed_cachea_y_cae_a_velas_de_1_hora():
    from brokers import MinuteFeed

    now = [datetime(2026, 12, 30, 14, 10, tzinfo=UTC)]
    calls = []

    def fetch(pair, gran, start, end):
        calls.append((pair, gran, start))
        return _m1(datetime(2026, 12, 30, 14, 0), [(1.0840, 1.0850)] * 11)

    feed = MinuteFeed(fetch=fetch, clock=lambda: now[0])
    rows = feed.candles("EUR_USD", datetime(2026, 12, 30, 14, 5, tzinfo=UTC))
    assert len(rows) == 6 and rows[0]["timestamp"] == datetime(2026, 12, 30, 14, 5, tzinfo=UTC)
    assert calls[0][1] == "M1"
    feed.candles("EUR_USD", datetime(2026, 12, 30, 14, 5, tzinfo=UTC))
    assert len(calls) == 1                      # menos de 60 s: no vuelve a descargar
    now[0] += timedelta(seconds=61)
    feed.candles("EUR_USD", datetime(2026, 12, 30, 14, 5, tzinfo=UTC))
    assert len(calls) == 2                      # pasó el minuto: descarga solo lo nuevo
    # Operación de más de 10 días o Dukascopy caído: None (el simulador usa las velas de 1 hora)
    assert feed.candles("EUR_USD", now[0] - timedelta(days=11)) is None

    def broken(*a):
        raise TimeoutError

    assert MinuteFeed(fetch=broken, clock=lambda: now[0]).candles("XAU_USD", now[0] - timedelta(hours=1)) is None


class _Feed:
    def __init__(self, rows): self.rows, self.since = rows, None
    def candles(self, pair, since):
        self.since = since
        return [r for r in self.rows if r["timestamp"] >= since] or None


def _mrow(t, low, high):
    return {"timestamp": t, "low": low, "high": high}


def test_cierre_al_minuto_con_velas_de_1_minuto():
    opened = datetime(2026, 12, 30, 2, 15, 30, tzinfo=UTC)
    row = dict(id=9, pair="XAU_USD", direction="buy", entry_price=3610.0, stop_loss=3600.0, take_profit=3630.0,
               units=1, volume_lots=0.01, opened_at=opened, metadata={"signal": {}})
    m = lambda mi, low, high: _mrow(datetime(2026, 12, 30, 2, mi, tzinfo=UTC), low, high)
    # El minuto de la entrada (02:15) tiene precios de antes: no cuenta. A las 02:40 el BID toca el stop
    feed = _Feed([m(15, 3590, 3612), m(16, 3605, 3615), m(40, 3600.10, 3606)])
    sim = SimulatedBroker(dsn="postgresql://nadie", minutes=feed)
    sim._cursor = lambda: (_ for _ in ()).throw(AssertionError("no debe usar las velas de 1 hora"))
    res = sim.closed_result(row)
    assert res["exit_reason"] == "sl" and res["closed_at"] == datetime(2026, 12, 30, 2, 40, tzinfo=UTC)
    # Sin velas de 1 minuto: las de 1 hora de la BD, también con el BID
    sim = _sim(3610, [_mrow(datetime(2026, 12, 30, 3, tzinfo=UTC), 3600.10, 3606)])
    sim.minutes = _Feed([])
    assert sim.closed_result(row)["exit_reason"] == "sl"


def test_limitada_se_llena_al_minuto_y_respeta_la_hora_del_llenado_viejo(monkeypatch):
    import brokers
    from types import SimpleNamespace

    monkeypatch.setattr(brokers, "settings", SimpleNamespace(candle_granularity="H1"))  # como en el servidor
    # Señal de la vela de 10:00 (sale a las 11:00): se mira desde las 11:00 en velas de 1 minuto
    feed = _Feed([_mrow(datetime(2026, 12, 10, 10, 30, tzinfo=UTC), 1.0840, 1.0850),
                  _mrow(datetime(2026, 12, 10, 11, 7, tzinfo=UTC), 1.08455, 1.0852)])
    sim = SimulatedBroker(dsn="postgresql://nadie", minutes=feed)
    st = sim.limit_status(_working_row("2026-12-11T10:00:00Z"))
    assert feed.since == datetime(2026, 12, 10, 11, tzinfo=UTC)
    assert st == {"fill": 1.0850, "at": datetime(2026, 12, 10, 11, 7, tzinfo=UTC)}
    # Llenada antes con velas de 1 hora (12:00 en punto): en toda esa hora solo cuenta el stop
    fill = datetime(2026, 12, 10, 12, tzinfo=UTC)
    row = _working_row("2026-12-11T10:00:00Z", status="filled", opened_at=fill)
    feed = _Feed([_mrow(fill + timedelta(minutes=30), 1.0846, 1.0895),
                  _mrow(fill + timedelta(minutes=70), 1.0860, 1.0895)])
    res = SimulatedBroker(dsn="postgresql://nadie", minutes=feed).closed_result(row)
    assert res["exit_reason"] == "tp" and res["closed_at"] == fill + timedelta(minutes=70)
