"""
Cliente de notificaciones y alertas instantáneas para Telegram.
Formatea mensajes elegantes en Markdown con emojis para señales, ejecuciones, cierres y alertas de riesgo.
"""
import json
from typing import Any, Dict, List, Optional, Tuple

import requests

from shared.config import settings
from shared.fx import size_text
from shared.logger import get_logger
from shared.targets import tp_levels
from shadow import shadow_note
from msg_links import tag

log = get_logger(__name__)

MESSAGE_MAX = 4096  # límites de la API de Telegram
CAPTION_MAX = 1024


def split_message(text: str, limit: int = MESSAGE_MAX) -> List[str]:
    """Partes de hasta `limit` caracteres cortando entre líneas (una línea más larga se corta a la fuerza)."""
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        cand = f"{cur}\n{line}" if cur else line
        if len(cand) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = cand
    if cur.strip():
        parts.append(cur)
    return parts
ALBUM_MAX = 10


class TelegramNotifier:
    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ):
        self.bot_token = bot_token or settings.telegram_bot_token
        self.chat_id = chat_id or settings.telegram_chat_id
        self.is_configured = bool(self.bot_token and self.chat_id and self.bot_token != "tu_token_aqui")
        self.last_message_id: Optional[int] = None  # id del último mensaje enviado (para enlazar respuestas)
        self.links = None  # almacén (EventBus) donde se guardan los ids de los mensajes de señal (msg_links.py)

        if self.is_configured:
            log.info("Notificador Telegram inicializado y habilitado.")
        else:
            log.warning("TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID no configurados. Las alertas se registrarán en los logs del contenedor.")

    @staticmethod
    def _reply_params(reply_to: Optional[int]) -> Optional[str]:
        """Responder a un mensaje; si ya no existe, se envía igual sin la cita."""
        return json.dumps({"message_id": int(reply_to), "allow_sending_without_reply": True}) if reply_to else None

    def _remember_id(self, res) -> None:
        try:
            self.last_message_id = int(res.json()["result"]["message_id"])
        except Exception:
            self.last_message_id = None

    def send_message(self, text: str, markdown: bool = True, reply_to: Optional[int] = None) -> bool:
        """
        Envía un mensaje a Telegram. `markdown=False`: texto plano (no se rompe con "_" o "*" del texto).
        `reply_to`: id del mensaje al que responde (la señal de esta operación).
        """
        self.last_message_id = None
        if not self.is_configured:
            log.info(f"\n[TELEGRAM SIMULADO]\n{text}\n" + "-" * 40)
            return True

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text[:MESSAGE_MAX],
            "disable_web_page_preview": True,
        }
        if markdown:
            payload["parse_mode"] = "Markdown"
        if reply_to:
            payload["reply_parameters"] = json.loads(self._reply_params(reply_to))

        try:
            res = requests.post(url, json=payload, timeout=8)
            if res.status_code == 200:
                log.debug("Mensaje enviado a Telegram exitosamente.")
                self._remember_id(res)
                return True
            else:
                log.error(f"Error enviando mensaje a Telegram (HTTP {res.status_code}): {res.text}")
                return False
        except Exception as e:
            log.error(f"Excepción al conectar con la API de Telegram: {e}")
            return False

    def send_long(self, text: str, reply_to: Optional[int] = None) -> bool:
        """Texto plano de cualquier largo: en partes de hasta MESSAGE_MAX, cortando por líneas."""
        ok = True
        for part in split_message(text, MESSAGE_MAX):
            ok = self.send_message(part, markdown=False, reply_to=reply_to) and ok
        return ok

    def send_photo(self, png: bytes, text: str, reply_to: Optional[int] = None) -> bool:
        """
        Gráfico con su explicación en texto plano. El pie de una foto admite
        CAPTION_MAX caracteres: si la explicación es más larga, la foto lleva la
        primera línea y la explicación completa va en un mensaje justo después.
        `reply_to`: id del mensaje al que responde. `last_message_id` queda con el id de la FOTO.
        """
        self.last_message_id = None
        if not self.is_configured:
            log.info(f"\n[TELEGRAM SIMULADO: gráfico de {len(png)} bytes]\n{text}\n" + "-" * 40)
            return True
        caption = text if len(text) <= CAPTION_MAX else text.split("\n", 1)[0][:CAPTION_MAX]
        try:
            data = {"chat_id": self.chat_id, "caption": caption}
            if reply_to:
                data["reply_parameters"] = self._reply_params(reply_to)
            res = requests.post(f"https://api.telegram.org/bot{self.bot_token}/sendPhoto",
                                data=data,
                                files={"photo": ("grafico.png", png, "image/png")}, timeout=30)
        except Exception as e:
            log.error(f"Excepción al enviar el gráfico a Telegram: {e}")
            return False
        if res.status_code != 200:
            log.error(f"Error enviando el gráfico a Telegram (HTTP {res.status_code}): {res.text}")
            return False
        self._remember_id(res)
        photo_id = self.last_message_id
        ok = self.send_message(text, markdown=False) if caption != text else True
        self.last_message_id = photo_id
        return ok

    def send_document(self, data: bytes, filename: str, caption: str = "", reply_to: Optional[int] = None) -> bool:
        """Archivo sin compresión (el PNG 4K del gráfico, para hacer zoom). `last_message_id` queda con su id."""
        self.last_message_id = None
        if not self.is_configured:
            log.info(f"\n[TELEGRAM SIMULADO: archivo {filename} de {len(data)} bytes] {caption}\n" + "-" * 40)
            return True
        try:
            payload = {"chat_id": self.chat_id, "caption": caption[:CAPTION_MAX]}
            if reply_to:
                payload["reply_parameters"] = self._reply_params(reply_to)
            res = requests.post(f"https://api.telegram.org/bot{self.bot_token}/sendDocument", data=payload,
                                files={"document": (filename, data, "image/png")}, timeout=60)
        except Exception as e:
            log.error(f"Excepción al enviar el archivo a Telegram: {e}")
            return False
        if res.status_code != 200:
            log.error(f"Error enviando el archivo a Telegram (HTTP {res.status_code}): {res.text}")
            return False
        self._remember_id(res)
        return True

    def send_album(self, photos: List[Tuple[str, bytes]]) -> bool:
        """
        Varios gráficos como álbum, cada uno con su pie corto: [(pie, png), ...].
        Telegram admite ALBUM_MAX fotos por álbum: si hay más, se envían varios.
        Un álbum de una sola foto va como foto suelta (la API lo exige).
        """
        if not photos:
            return True
        if not self.is_configured:
            log.info(f"\n[TELEGRAM SIMULADO: álbum de {len(photos)} gráficos] {[c for c, _ in photos]}\n" + "-" * 40)
            return True
        ok = True
        for i in range(0, len(photos), ALBUM_MAX):
            chunk = photos[i:i + ALBUM_MAX]
            if len(chunk) == 1:
                ok = self.send_photo(chunk[0][1], chunk[0][0]) and ok
                continue
            media = [{"type": "photo", "media": f"attach://f{j}", "caption": cap[:CAPTION_MAX]}
                     for j, (cap, _) in enumerate(chunk)]
            files = {f"f{j}": (f"grafico{j}.png", png, "image/png") for j, (_, png) in enumerate(chunk)}
            try:
                res = requests.post(f"https://api.telegram.org/bot{self.bot_token}/sendMediaGroup",
                                    data={"chat_id": self.chat_id, "media": json.dumps(media)},
                                    files=files, timeout=60)
                if res.status_code != 200:
                    log.error(f"Error enviando el álbum a Telegram (HTTP {res.status_code}): {res.text}")
                    ok = False
            except Exception as e:
                log.error(f"Excepción al enviar el álbum a Telegram: {e}")
                ok = False
        return ok

    def send_signal_alert(self, sig: Dict[str, Any]):
        """Notificación cuando el Strategy Engine genera una señal."""
        if not settings.enable_telegram_signals:
            return

        pair = sig.get("pair", "UNKNOWN")
        direction = str(sig.get("direction", "")).upper()
        strategy = sig.get("strategy_name", "N/A")
        price = sig.get("entry_price", "N/A")
        sl = sig.get("stop_loss", "N/A")
        tp = sig.get("take_profit", "N/A")
        conf = (sig.get("confidence") if sig.get("confidence") is not None else 1.0) * 100

        emoji_dir = "🟢 COMPRA (BUY)" if "BUY" in direction else "🔴 VENTA (SELL)"
        from bidask import bid_ask_lines, mt5_levels
        from email_alerts import account_advice, lot_lines

        cuenta, motivo = account_advice(sig)
        cuenta_txt = f"{'🧪' if cuenta == 'DEMO' else '💰'} *Cuenta recomendada:* *{cuenta}* ({motivo})\n"
        levels = tp_levels(price, sl, tp)
        tps = "\n".join(f"🎯 *TP{i}:* `{p:.5f}` ({r:.1f}R){' · aquí cierra' if i == 2 else ''}"
                        for i, (p, r) in enumerate(levels, 1)) or f"🎯 *Take Profit:* `{tp}`"

        text = (
            f"{tag(pair)} 🎯 *NUEVA SEÑAL DETECTADA*\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📊 *Par:* `{pair}`\n"
            f"⚡ *Acción:* *{emoji_dir}*\n"
            f"{cuenta_txt}"
            f"🧠 *Estrategia:* `{strategy}` (Confianza: {conf:.0f}%)\n"
            f"💵 *Precio Estimado:* `{price}`\n"
            f"🛑 *Stop Loss:* `{sl}`\n"
            f"{tps}\n"
            + "".join(f"📦 {line}\n" for line in lot_lines(sig))
            + "".join(f"{line}\n" for line in bid_ask_lines(mt5_levels(sig))) +
            f"━━━━━━━━━━━━━━━━━━\n"
            f"⏳ _Enviado a Risk Manager para validación..._"
        )
        self.send_message(text)

    def send_order_executed_alert(self, order: Dict[str, Any], reply_to: Optional[int] = None):
        """Notificación cuando el Execution Engine envía la orden al broker."""
        if not settings.enable_telegram_orders:
            return

        pair = order.get("pair", "UNKNOWN")
        direction = str(order.get("direction", "")).upper()
        units = order.get("units") or 0
        lots = order.get("volume_lots")
        status = str(order.get("status", "filled")).upper()
        error = order.get("error")
        entry = order.get("entry_price", 0.0)
        ticket = order.get("broker_ticket") or "N/A"
        sl = order.get("stop_loss", "N/A")
        tp = order.get("take_profit", "N/A")
        mode = "🟡 SIMULACIÓN" if settings.dry_run else f"🟢 MT5 {settings.mt5_server}"

        text = (
            f"{tag(pair)} ⚡ *ORDEN {status}*\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🌐 *Ambiente:* `{mode}`\n"
            f"📊 *Par:* `{pair}` | *{direction}*\n"
            f"📦 *Volumen:* `{lots} lotes ({size_text(pair, units)})`\n"
            f"💰 *Precio Entrada:* `{entry}`\n"
            f"🛑 *Stop Loss:* `{sl}`\n"
            f"🎯 *Take Profit:* `{tp}`\n"
            f"🎫 *Ticket ID:* `{ticket}`\n"
            + (f"❗ *Motivo:* `{error}`\n" if error else "")
            + f"━━━━━━━━━━━━━━━━━━\n"
            + ("🛡️ _Operación asegurada con SL y TP activos_" if status == "FILLED" else "⚠️ _La orden NO se abrió_")
        )
        self.send_message(text, reply_to=reply_to)

    def send_trade_closed_alert(self, trade: Dict[str, Any]):
        """Notificación cuando una posición se cierra con su resultado financiero."""
        if not settings.enable_telegram_trades:
            return

        pair = trade.get("pair", "UNKNOWN")
        direction = str(trade.get("direction", "")).upper()
        pnl = float(trade.get("pnl") or 0.0)
        pips = float(trade.get("pips", 0.0))
        roi = float(trade.get("roi_pct", 0.0))
        entry = trade.get("entry_price", 0.0)
        exit_p = trade.get("exit_price", 0.0)
        duration = trade.get("duration_minutes", 0.0)
        reason = str(trade.get("exit_reason", "normal")).upper()

        if pnl >= 0:
            status_emoji = "🎉 *TRADE GANADOR (PROFIT)*"
            pnl_str = f"+${pnl:.2f} USD"
            pip_str = f"+{pips:.1f} pips"
        else:
            status_emoji = "🛑 *TRADE CERRADO (LOSS)*"
            pnl_str = f"-${abs(pnl):.2f} USD"
            pip_str = f"{pips:.1f} pips"

        text = (
            f"{tag(pair)} {status_emoji}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📊 *Par:* `{pair}` ({direction})\n"
            f"🏁 *Motivo Cierre:* `{reason}`\n"
            f"💵 *PnL Realizado:* *{pnl_str}* ({pip_str})\n"
            f"📈 *Resultado / Riesgo:* `{roi:+.1f}% del riesgo asumido`\n"
            f"📥 *Entrada:* `{entry}` ➔ 📤 *Salida:* `{exit_p}`\n"
            f"⏱️ *Duración:* `{duration:.1f} min`\n"
            f"━━━━━━━━━━━━━━━━━━"
        )
        self.send_message(text)

    def send_risk_alert(self, alert: Dict[str, Any], reply_to: Optional[int] = None):
        """Notificación de alerta o violación de riesgo (respondiendo a la señal si se conoce)."""
        reason = alert.get("reason", "Violación de regla")
        pair = alert.get("pair", "N/A")
        strategy = alert.get("strategy", "N/A")
        if alert.get("type") == "limit_expired":
            self.send_message(f"{tag(pair)} ⌛ Orden limitada vencida · {pair}\n{reason}\nNo se abrió nada: no hubo "
                              "pérdida ni ganancia. El OB se dejó de esperar.", markdown=False, reply_to=reply_to)
            return

        text = (
            f"{tag(pair)} ❌ NO SE ABRIÓ · {pair} ({strategy})\n"
            f"Motivo: {reason}\n"
            f"El gestor de riesgo rechazó esta señal: no se opera y no te llegará su cierre."
            + shadow_note(reason)
        )
        self.send_message(text, markdown=False, reply_to=reply_to)
