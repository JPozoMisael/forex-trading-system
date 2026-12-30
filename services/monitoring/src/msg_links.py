"""
Color por instrumento y enlace de los mensajes de una misma operación (pedido del usuario 2026-12-29).

- Cada aviso (señal, orden abierta, rechazo, cierre) empieza con el círculo de color de su instrumento,
  y los gráficos llevan una franja del mismo color, para reconocerlos de un vistazo.
- En Telegram, la orden abierta, el rechazo y el cierre se envían como RESPUESTA al mensaje de la señal
  que los originó: tocando la cita se salta a la señal. El id del mensaje de la señal se guarda en Redis
  (clave por par, estrategia y hora de la señal) durante LINK_TTL_DAYS días.

Si Redis falla o el mensaje original ya no existe, el aviso sale igual, sin enlace.
"""
import json
from typing import Any, Dict, Optional

import pandas as pd

from shared.logger import get_logger

log = get_logger(__name__)

# Emoji (Telegram y asunto del correo) y color (franja de los gráficos). Sin verde ni rojo:
# esos ya significan compra/venta y ganancia/pérdida.
INSTRUMENTS = {
    "EUR_USD": ("🔵", "#2a78d6"),
    "USD_JPY": ("🟣", "#8e44ad"),
    "XAU_USD": ("🟡", "#e0a800"),
    "BTC_USD": ("🟠", "#f07f12"),
    "GBP_USD": ("🟤", "#8d6e63"),
    "AUD_USD": ("⚪", "#9e9e9e"),
}
DEFAULT = ("⚫", "#333333")
LINK_TTL_DAYS = 30
KEY_PREFIX = "tg:signal_msg:"


def _norm_pair(pair: Optional[str]) -> str:
    return str(pair or "").upper().replace("/", "_")


def tag(pair: Optional[str]) -> str:
    """Círculo de color del instrumento, p. ej. '🔵' para EUR_USD."""
    return INSTRUMENTS.get(_norm_pair(pair), DEFAULT)[0]


def color(pair: Optional[str]) -> str:
    return INSTRUMENTS.get(_norm_pair(pair), DEFAULT)[1]


def legend() -> str:
    return " · ".join(f"{e} {p.replace('_', '/')}" for p, (e, _) in INSTRUMENTS.items())


def signal_key(pair: Optional[str], strategy: Optional[str], ts: Any) -> Optional[str]:
    """Clave de la señal: par, estrategia y hora (UTC). None si falta algo."""
    if not pair or ts is None:
        return None
    try:
        t = pd.Timestamp(ts)
        t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    except Exception:
        return None
    return f"{KEY_PREFIX}{_norm_pair(pair)}:{strategy or ''}:{t.isoformat()}"


def order_signal_key(order: Optional[Dict[str, Any]]) -> Optional[str]:
    """Clave de la señal que abrió `order` (fila de orders: metadata.signal.timestamp)."""
    if not order:
        return None
    meta = order.get("metadata") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            return None
    sig = (meta or {}).get("signal") or {}
    return signal_key(order.get("pair"), order.get("strategy_name") or sig.get("strategy_name"), sig.get("timestamp"))


def order_signal_time(order: Optional[Dict[str, Any]]):
    """Hora de la señal que abrió `order`, o None."""
    if not order:
        return None
    meta = order.get("metadata") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            return None
    ts = ((meta or {}).get("signal") or {}).get("timestamp")
    try:
        return pd.Timestamp(ts) if ts else None
    except Exception:
        return None


def remember(store, key: Optional[str], message_id: Optional[int]) -> None:
    """Guarda el id del mensaje de Telegram de la señal. Un fallo de Redis no detiene el aviso."""
    if store is None or not key or not message_id:
        return
    try:
        store.set_json(key, int(message_id), ttl_seconds=LINK_TTL_DAYS * 86400)
    except Exception as e:
        log.warning(f"No se pudo guardar el enlace del mensaje de la señal: {e}")


def recall(store, key: Optional[str]) -> Optional[int]:
    """Id del mensaje de la señal, o None."""
    if store is None or not key:
        return None
    try:
        v = store.get_json(key)
        return int(v) if v else None
    except Exception as e:
        log.warning(f"No se pudo leer el enlace del mensaje de la señal: {e}")
        return None


def reply_for_event(channel: str, data: Dict[str, Any], store, load_order=None) -> Optional[int]:
    """Id del mensaje de Telegram de la señal que originó este aviso (orden abierta o rechazo), o None."""
    from shared.config import settings

    try:
        # Con número de orden (orden ejecutada, orden limitada vencida): la señal sale de la orden
        if channel in (settings.channel_orders_executed, settings.channel_risk_alerts) and \
                data.get("order_id") is not None:
            if load_order is None:
                from trade_report import load_order
            return recall(store, order_signal_key(load_order(data["order_id"])))
        if channel == settings.channel_risk_alerts:  # rechazo del gestor de riesgo: trae los datos de la señal
            return recall(store, signal_key(data.get("pair"), data.get("strategy"), data.get("timestamp")))
    except Exception as e:
        log.warning(f"No se pudo buscar el mensaje de la señal para enlazar el aviso: {e}")
    return None
