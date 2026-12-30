"""Script de prueba del canal: interpreta las respuestas de Telegram sin mostrar el token."""

import importlib.util
from pathlib import Path


def _load():
    p = Path(__file__).resolve().parents[1] / "scripts" / "probar_canal.py"
    spec = importlib.util.spec_from_file_location("probar_canal", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_explains_common_telegram_errors():
    m = _load()
    assert "TELEGRAM_CHANNEL_ID" in m.explain("Bad Request: chat not found")
    assert "Publicar mensajes" in m.explain("Bad Request: not enough rights to send text messages to the chat")
    assert "ADMINISTRADOR" in m.explain("Forbidden: need administrator rights in the channel chat")
    assert m.explain("algo raro") == ""
