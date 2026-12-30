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


def channel_problem(chat_id: str, chat: Optional[Dict[str, Any]], member: Optional[Dict[str, Any]],
                    error: Optional[str]) -> Optional[str]:
    """
    Por qué el bot no podría publicar en el canal, o None si todo está bien. `chat`/`member`: respuestas de
    getChat y getChatMember (el bot); `error`: la descripción de Telegram si alguna falló.
    """
    cid = str(chat_id).strip()
    hint = ""
    if cid.isdigit() and cid.startswith("100"):
        hint = f" Al ID del canal le falta el signo menos: debe ser TELEGRAM_CHANNEL_ID=-{cid}."
    elif cid.startswith("-") and not cid.startswith("-100"):
        hint = (f" El ID del canal debe empezar con -100: prueba TELEGRAM_CHANNEL_ID=-100{cid[1:]} "
                "(la dirección de Telegram Web muestra el número sin el 100).")
    if error:
        return f"Telegram respondió: {error}.{hint}"
    if chat and chat.get("type") != "channel":
        return f"El ID {cid} no es un canal sino un chat de tipo '{chat.get('type')}'.{hint}"
    if member is not None:
        if member.get("status") not in ("administrator", "creator"):
            return "El bot no es administrador del canal: agrégalo como administrador con permiso de publicar."
        if member.get("status") == "administrator" and member.get("can_post_messages") is False:
            return "El bot es administrador pero sin permiso de publicar: actívalo en Gestionar mensajes → Publicar."
    return None


def check_channel(ch, notifier=None, http=None) -> Optional[str]:
    """
    Al arrancar: comprueba que el bot puede publicar en el canal. Si no, lo deja en el log y avisa por el chat
    privado con el motivo (sin el token). Devuelve el problema o None. Nunca lanza.
    """
    if ch is None or not getattr(ch, "is_configured", False):
        return None
    try:
        if http is None:
            import requests as http
        base = f"https://api.telegram.org/bot{ch.bot_token}"
        chat = member = error = None
        res = http.get(f"{base}/getChat", params={"chat_id": ch.chat_id}, timeout=8).json()
        if res.get("ok"):
            chat = res["result"]
            bot_id = str(ch.bot_token).split(":", 1)[0]
            res = http.get(f"{base}/getChatMember", params={"chat_id": ch.chat_id, "user_id": bot_id}, timeout=8).json()
            if res.get("ok"):
                member = res["result"]
            else:
                error = res.get("description") or "sin detalle"
        else:
            error = res.get("description") or "sin detalle"
        problem = channel_problem(ch.chat_id, chat, member, error)
    except Exception as e:
        log.warning(f"No se pudo verificar el canal de Telegram (se intentará publicar igual): {type(e).__name__}")
        return None
    if problem is None:
        log.info(f"Canal de Telegram verificado: «{chat.get('title', '')}», el bot puede publicar.")
        return None
    log.error(f"El canal de Telegram NO va a recibir señales: {problem}")
    if notifier is not None:
        try:
            notifier.send_message(f"⚠️ Canal de compañeros: no puedo publicar allí.\n{problem}", markdown=False)
        except Exception:
            log.exception("No se pudo avisar del problema del canal")
    return problem
