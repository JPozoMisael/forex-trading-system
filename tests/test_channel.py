"""Canal de Telegram para compañeros: qué se publica, sin datos personales y enlazado a la señal."""

from types import SimpleNamespace

import pandas as pd

import channel as chmod
from channel import DISCLAIMER, Fanout, PrefixedStore, event_text, send_event


class _Store:
    def __init__(self):
        self.d = {}

    def set_json(self, k, v, ttl_seconds=None):
        self.d[k] = v

    def get_json(self, k):
        return self.d.get(k)

    def set_json_if_absent(self, k, v, ttl_seconds=None):
        return self.d.setdefault(k, v) == v


class _Tg:
    def __init__(self):
        self.sent, self.last_message_id, self.links = [], None, None

    def send_message(self, text, markdown=True, reply_to=None):
        self.sent.append(("msg", text, reply_to))
        self.last_message_id = 100 + len(self.sent)
        return True

    def send_photo(self, png, text, reply_to=None):
        self.sent.append(("foto", text, reply_to))
        self.last_message_id = 100 + len(self.sent)
        return True

    def send_document(self, data, filename, caption, reply_to=None):
        self.sent.append(("archivo", filename, reply_to))
        return True


def test_prefixed_store_keeps_channel_links_apart():
    s = _Store()
    PrefixedStore(s).set_json("tg:signal_msg:X", 5)
    s.set_json("tg:signal_msg:X", 9)
    assert PrefixedStore(s).get_json("tg:signal_msg:X") == 5 and s.get_json("tg:signal_msg:X") == 9


def test_fanout_sends_to_both_and_survives_a_failure():
    a, b = _Tg(), _Tg()

    class Broken:
        def send_message(self, *a, **k):
            raise RuntimeError("caído")

    assert Fanout(a, None, b).send_message("⚡ alarma", markdown=False)
    assert a.sent[0][1] == b.sent[0][1] == "⚡ alarma"
    assert Fanout(Broken(), a).send_message("otra") is False and a.sent[-1][1] == "otra"


def test_event_texts_for_the_channel():
    assert "SE ACTIVÓ" in event_text("executed", {"pair": "EUR_USD", "status": "filled", "entry_price": 1.06692})
    assert event_text("executed", {"pair": "EUR_USD", "status": "working"}) is None
    rej = event_text("risk", {"type": "signal_rejected", "pair": "USD_JPY", "reason": "Límite de posiciones abiertas"})
    assert "DESCARTADA" in rej and "Límite" not in rej  # el motivo interno no se publica
    assert "VENCIDA" in event_text("risk", {"type": "limit_expired", "pair": "USD_JPY"})
    for t in ("daily_drawdown", "orphan_position", "mode_changed"):
        assert event_text("risk", {"type": t, "pair": "EUR_USD"}) is None  # salud y riesgo: solo el chat privado
    tg = _Tg()
    send_event(tg, "risk", {"type": "limit_expired", "pair": "USD_JPY"}, reply_to=7)
    send_event(None, "risk", {"type": "limit_expired"}, reply_to=None)  # sin canal no hace nada
    assert tg.sent[0][2] == 7
    send_event(tg, "risk", {"type": "limit_expired", "pair": "USD_JPY"}, reply_to=None)
    assert len(tg.sent) == 1  # la señal no se publicó en el canal (anterior a él): no se avisa


def test_expired_limit_replies_to_its_signal():
    from msg_links import reply_for_event, signal_key
    from shared.config import settings

    store = _Store()
    sig_ts = "2026-12-28T05:00:00+00:00"
    store.set_json(signal_key("USD_JPY", "practica_ob", sig_ts), 55)
    order = {"metadata": {"signal": {"pair": "USD_JPY", "strategy_name": "practica_ob", "timestamp": sig_ts}},
             "pair": "USD_JPY", "strategy_name": "practica_ob"}
    data = {"type": "limit_expired", "pair": "USD_JPY", "strategy": "execution-engine", "order_id": 72,
            "timestamp": "2026-12-30T00:00:10+00:00"}
    assert reply_for_event(settings.channel_risk_alerts, data, store, load_order=lambda oid: order) == 55
    # Sin número de orden (rechazo del gestor de riesgo): por los datos de la señal, como antes
    rej = {"type": "signal_rejected", "pair": "USD_JPY", "strategy": "practica_ob", "timestamp": sig_ts}
    assert reply_for_event(settings.channel_risk_alerts, rej, store) == 55


def test_build_channel_only_with_id(monkeypatch):
    monkeypatch.setattr(chmod, "settings", SimpleNamespace(telegram_channel_id=""))
    assert chmod.build_channel(_Store()) is None
    monkeypatch.setattr(chmod, "settings", SimpleNamespace(telegram_channel_id="-1005970880713"))
    ch = chmod.build_channel(_Store())
    assert ch.chat_id == "-1005970880713" and isinstance(ch.links, PrefixedStore)


def test_signal_in_channel_has_no_personal_data(monkeypatch):
    import signal_chart
    from shared.config import settings

    monkeypatch.setattr(type(settings), "my_balance_usd", 500.0, raising=False)
    sig = {"pair": "USD_JPY", "direction": "buy", "order_type": "limit", "strategy_name": "practica_ob",
           "entry_price": 162.282, "stop_loss": 162.189, "take_profit": 162.470, "confidence": 0.5,
           "timestamp": "2026-12-29T04:00:00+00:00", "expires_at": "2026-12-30T04:00:00+00:00",
           "metadata": {"ob": {"dir": "alcista"}, "tendencia_h4": "alcista"}}
    ch = _Tg()
    ch.links = PrefixedStore(_Store())
    candles = pd.DataFrame({"close": [162.760]}, index=[pd.Timestamp("2026-12-29T05:50Z")])
    an = {"tfs": {"D": {"tendencia": "alcista"}}, "favor": ["tendencia del diario"], "contra": []}
    signal_chart.publish_to_channel(ch, sig, {"senal": b"png"}, candles, an, {}, None, [])
    kinds = [k for k, *_ in ch.sent]
    assert kinds == ["foto", "archivo", "msg"]
    card = ch.sent[0][1]
    assert "Tu lote" not in card and "saldo" not in card and "correo" not in card
    assert card.endswith(DISCLAIMER) and "TP2 162.470" in card
    assert ch.sent[1][2] == ch.sent[2][2] == 101  # archivo y contexto responden a la tarjeta
    assert "📧" not in ch.sent[2][1]
    from msg_links import recall, signal_key
    assert recall(ch.links, signal_key("USD_JPY", "practica_ob", sig["timestamp"])) == 101


def test_channel_problem_explains_the_cause():
    from channel import channel_problem

    ok_chat = {"type": "channel", "title": "Trading_señales"}
    admin = {"status": "administrator", "can_post_messages": True}
    assert channel_problem("-1005970880713", ok_chat, admin, None) is None
    p = channel_problem("-5970880713", None, None, "Bad Request: chat not found")
    assert "chat not found" in p and "-1005970880713" in p
    p = channel_problem("1005970880713", None, None, "Bad Request: chat not found")
    assert "falta el signo menos" in p and "=-1005970880713" in p
    assert "no es administrador" in channel_problem("-1005970880713", ok_chat, {"status": "left"}, None)
    assert "sin permiso de publicar" in channel_problem(
        "-1005970880713", ok_chat, {"status": "administrator", "can_post_messages": False}, None)
    assert "no es un canal" in channel_problem("-1005970880713", {"type": "supergroup"}, admin, None)


class _Resp:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


class _Http:
    def __init__(self, *answers):
        self.answers, self.urls = list(answers), []

    def get(self, url, params=None, timeout=None):
        self.urls.append(url)
        return _Resp(self.answers.pop(0))


def test_check_channel_warns_privately_and_never_leaks_the_token():
    from channel import check_channel

    ch = SimpleNamespace(is_configured=True, bot_token="123:SECRETO", chat_id="-5970880713")
    sent = []
    priv = SimpleNamespace(send_message=lambda text, **kw: sent.append(text))
    http = _Http({"ok": False, "description": "Bad Request: chat not found"})
    problem = check_channel(ch, priv, http=http)
    assert "chat not found" in problem and len(sent) == 1
    assert "SECRETO" not in sent[0] and "-1005970880713" in sent[0]

    sent.clear()
    ch.chat_id = "-1005970880713"
    http = _Http({"ok": True, "result": {"type": "channel", "title": "Trading_señales"}},
                 {"ok": True, "result": {"status": "administrator", "can_post_messages": True}})
    assert check_channel(ch, priv, http=http) is None and sent == []
    assert "getChatMember" in http.urls[1]
    assert check_channel(None, priv) is None
