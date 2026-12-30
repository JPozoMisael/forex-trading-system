"""
Canal de Telegram para compañeros (pedido del usuario el 2026-12-29: "que el bot sea solo para recibir señales").
Con TELEGRAM_CHANNEL_ID, además del chat privado, el canal recibe:
  - la señal (foto con la tarjeta SIN el lote ni el saldo del usuario, el archivo 4K y el contexto corto),
  - avisos cortos de qué pasó con ella (se activó, se descartó, venció) como respuesta a la señal,
  - el cierre con su gráfico, y las alarmas de mercado y noticias.
Se queda solo en el chat privado: lote y saldo, rechazos detallados, salud del sistema, reportes y balances.
Sin TELEGRAM_CHANNEL_ID todo sigue como antes. El canal solo recibe: el bot no lee mensajes.
"""
from typing import Any, Dict, Optional

from shared.config import settings
from shared.logger import get_logger

log = get_logger(__name__)

DISCLAIMER = "🎓 Práctica en cuenta demo · no es recomendación de inversión."
LINK_PREFIX = "canal:"  # los ids de mensajes del canal se guardan aparte de los del chat privado


class PrefixedStore:
    """El mismo Redis con las claves prefijadas: el id del mensaje de una señal en el canal no pisa el del chat."""

    def __init__(self, store, prefix: str = LINK_PREFIX):
        self.store, self.prefix = store, prefix

    def set_json(self, key, value, ttl_seconds=None):
        return self.store.set_json(self.prefix + key, value, ttl_seconds=ttl_seconds)

    def get_json(self, key):
        return self.store.get_json(self.prefix + key)

    def set_json_if_absent(self, key, value, ttl_seconds=None):
        return self.store.set_json_if_absent(self.prefix + key, value, ttl_seconds=ttl_seconds)


class Fanout:
    """Manda el mismo mensaje al chat privado y al canal (alarmas de mercado y noticias). Uno que falla no frena al otro."""

    def __init__(self, *targets):
        self.targets = [t for t in targets if t is not None]

    def send_message(self, text: str, **kw) -> bool:
        ok = True
        for t in self.targets:
            try:
                ok = t.send_message(text, **kw) and ok
            except Exception:
                log.exception("No se pudo enviar el aviso a uno de los destinos de Telegram")
                ok = False
        return ok


def build_channel(store=None, announce: bool = True):
    """El notificador del canal, o None si no hay TELEGRAM_CHANNEL_ID."""
    if not settings.telegram_channel_id:
        return None
    from telegram_alerts import TelegramNotifier

    ch = TelegramNotifier(chat_id=settings.telegram_channel_id)
    ch.links = PrefixedStore(store) if store is not None else None
    if announce:
        log.info("Canal de Telegram para compañeros activo: recibe señales, su resultado y las alarmas.")
    return ch


def event_text(kind: str, data: Dict[str, Any]) -> Optional[str]:
    """
    Aviso corto para el canal sobre una señal ya publicada (va como respuesta a ella), o None si no se publica.
    `kind`: executed (orden ejecutada) | risk (alerta del gestor de riesgo o de la ejecución).
    """
    from charts import display_name
    from msg_links import tag

    pair = data.get("pair") or ""
    name = f"{tag(pair)} {display_name(pair)}" if pair else ""
    if kind == "executed":
        status = str(data.get("status") or "filled").lower()
        if status != "filled":
            return None  # "working": la señal ya dice que espera el precio
        price = data.get("entry_price")
        return f"✅ SE ACTIVÓ · {name}" + (f" en {price}" if price is not None else "") + \
            ". Desde ahora cuentan el stop y los TP de la señal."
    if kind == "risk":
        t = data.get("type")
        if t == "signal_rejected":
            return (f"⛔ DESCARTADA · {name}: el sistema no la va a seguir (ya tenía el cupo de operaciones lleno "
                    "o una operación en este instrumento). Si la pusiste, puedes cancelarla.")
        if t == "limit_expired":
            return (f"⌛ VENCIDA · {name}: el precio no llegó a la entrada a tiempo. Si la tienes pendiente en MT5, "
                    "cancélala.")
    return None


def send_event(ch, kind: str, data: Dict[str, Any], reply_to: Optional[int]) -> None:
    """
    Publica el aviso corto en el canal si corresponde. Nunca lanza. Solo si la señal se publicó en el canal
    (`reply_to`): una señal de antes de crear el canal, o de cuando falló, no se conoce allí y el aviso confunde.
    """
    if ch is None or not reply_to:
        return
    try:
        text = event_text(kind, data)
        if text:
            ch.send_message(text, markdown=False, reply_to=reply_to)
    except Exception:
        log.exception("No se pudo publicar el aviso en el canal")
