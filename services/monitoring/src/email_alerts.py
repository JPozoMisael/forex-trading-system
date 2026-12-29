"""
Cliente de notificaciones por correo (SMTP, ej. Gmail con "contraseña de aplicación").
Espejo de telegram_alerts.py: mismos eventos, mismo criterio de qué informar,
pero como email en texto plano para quien prefiera revisar su bandeja de entrada.
"""
import re
import smtplib
import time
from datetime import datetime, timezone
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional

from shared.config import settings
from shared.fx import MIN_LOT, lot_for_risk, size_text
from shared.logger import get_logger
from shared.timefmt import fmt_local, zona
from shadow import shadow_note
from msg_links import tag

log = get_logger(__name__)

# Reintentos del envío SMTP: Gmail a veces corta la conexión ("Connection unexpectedly closed") cuando
# llegan varios correos seguidos. Esperas entre intentos, en segundos.
SMTP_RETRY_WAITS = (15, 45)
_sleep = time.sleep


def parse_recipients(raw: str) -> List[str]:
    """
    Direcciones de EMAIL_RECIPIENT. Separadas por coma, punto y coma, espacios o
    saltos de línea; sin comillas ni <>. Así un formato distinto a "a, b" no se
    convierte en una sola dirección inválida que hace fallar todos los correos.
    """
    parts = re.split(r"[,;\s]+", raw.replace('"', " ").replace("'", " ").replace("<", " ").replace(">", " "))
    out: List[str] = []
    for p in parts:
        if not p:
            continue
        if "@" not in p:
            log.warning(f"EMAIL_RECIPIENT: se ignora '{p}' (no parece una dirección de correo)")
        elif p.lower() not in (o.lower() for o in out):
            out.append(p)
    return out


class EmailNotifier:
    def __init__(
        self,
        sender: Optional[str] = None,
        app_password: Optional[str] = None,
        recipient: Optional[str] = None,
    ):
        self.sender = sender or settings.email_sender
        self.app_password = app_password or settings.email_app_password
        # Uno o varios destinatarios: "a@x.com, b@y.com" (también vale ";", espacios, saltos de línea o comillas)
        raw = recipient or settings.email_recipient or self.sender or ""
        self.recipients = parse_recipients(raw)
        self.recipient = ", ".join(self.recipients)
        self.smtp_host = settings.email_smtp_host
        self.smtp_port = settings.email_smtp_port
        self.is_configured = bool(self.sender and self.app_password and self.recipients)

        if self.is_configured:
            log.info(f"Notificador Email inicializado y habilitado (destino: {self.recipient}).")
        else:
            log.warning("EMAIL_SENDER, EMAIL_APP_PASSWORD o EMAIL_RECIPIENT no configurados. Las alertas se registrarán en los logs del contenedor.")

    def send_message(self, subject: str, body: str) -> bool:
        """Envía un correo de texto plano vía SMTP."""
        # Hora local del usuario al pie de cada aviso (el sistema trabaja en UTC)
        body = body + f"\n\nEnviado el {fmt_local(datetime.now(timezone.utc))} ({zona()})."
        if not self.is_configured:
            log.info(f"\n[EMAIL SIMULADO] {subject}\n{body}\n" + "-" * 40)
            return True

        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = self.sender
        msg["To"] = self.recipient

        if self._smtp_send(msg, subject, timeout=10):
            log.debug(f"Correo '{subject}' enviado exitosamente.")
            return True
        return False

    def _smtp_send(self, msg, subject: str, timeout: int) -> bool:
        """Envía por SMTP con reintentos (SMTP_RETRY_WAITS). Devuelve si salió."""
        for attempt in range(len(SMTP_RETRY_WAITS) + 1):
            try:
                with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=timeout) as server:
                    server.starttls()
                    server.login(self.sender, self.app_password)
                    server.sendmail(self.sender, self.recipients, msg.as_string())
                if attempt:
                    log.info(f"Correo '{subject}' enviado en el intento {attempt + 1}.")
                return True
            except Exception as e:
                if attempt < len(SMTP_RETRY_WAITS):
                    log.warning(f"Correo '{subject}' falló ({e}); se reintenta en {SMTP_RETRY_WAITS[attempt]} s.")
                    _sleep(SMTP_RETRY_WAITS[attempt])
                else:
                    log.error(f"Error enviando correo '{subject}' tras {attempt + 1} intentos: {e}")
        return False

    def send_html(self, subject: str, html: str, text: str, images: Optional[Dict[str, bytes]] = None) -> bool:
        """Correo HTML con versión en texto plano e imágenes PNG incrustadas (en el HTML: src="cid:<nombre>")."""
        if not self.is_configured:
            log.info(f"\n[EMAIL SIMULADO] {subject}\n{text}\n" + "-" * 40)
            return True

        msg = MIMEMultipart("related")
        msg["Subject"] = subject
        msg["From"] = self.sender
        msg["To"] = self.recipient
        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(text, "plain", "utf-8"))
        alt.attach(MIMEText(html, "html", "utf-8"))
        msg.attach(alt)
        for name, data in (images or {}).items():
            img = MIMEImage(data, "png")
            img.add_header("Content-ID", f"<{name}>")
            img.add_header("Content-Disposition", "inline", filename=f"{name}.png")
            msg.attach(img)

        if self._smtp_send(msg, subject, timeout=20):
            log.info(f"Correo '{subject}' enviado a {self.recipient}.")
            return True
        return False

    def send_system_alert(self, failing: str, recovered: bool = False):
        """Aviso de fallo o recuperación de componentes del sistema."""
        if not settings.enable_system_alerts:
            return
        if recovered:
            self.send_message("[Sistema recuperado] Todos los componentes funcionan",
                              "El sistema volvió a funcionar con normalidad.")
        else:
            self.send_message("[ALERTA] Fallo en el sistema de trading",
                              "Uno o más componentes fallan desde hace al menos 3 minutos:\n\n"
                              f"{failing}\n\nRevisa los logs en Dokploy.")

    def send_signal_alert(self, sig: Dict[str, Any]):
        """Notificación cuando el Strategy Engine genera una señal."""
        if not settings.enable_email_signals:
            return

        from bidask import bid_ask_lines, mt5_levels

        subject, body = signal_message(sig)
        self.send_message(subject, "\n".join([body] + bid_ask_lines(mt5_levels(sig))))

    def send_order_executed_alert(self, order: Dict[str, Any]):
        """Notificación cuando el Execution Engine envía la orden al broker."""
        if not settings.enable_email_orders:
            return

        subject, body = order_executed_message(order)
        self.send_message(subject, body)

    def send_trade_closed_alert(self, trade: Dict[str, Any]):
        """Notificación cuando una posición se cierra con su resultado financiero."""
        if not settings.enable_email_trades:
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
            status = "TRADE GANADOR (PROFIT)"
            pnl_str = f"+${pnl:.2f} USD"
            pip_str = f"+{pips:.1f} pips"
        else:
            status = "TRADE CERRADO (LOSS)"
            pnl_str = f"-${abs(pnl):.2f} USD"
            pip_str = f"{pips:.1f} pips"

        subject = f"{tag(pair)} [{status}] {pair} {pnl_str}"
        body = (
            f"{status}\n"
            f"----------------------------------------\n"
            f"Par: {pair} ({direction})\n"
            f"Motivo Cierre: {reason}\n"
            f"PnL Realizado: {pnl_str} ({pip_str})\n"
            f"Resultado / Riesgo: {roi:+.1f}% del riesgo asumido\n"
            f"Entrada: {entry} -> Salida: {exit_p}\n"
            f"Duración: {duration:.1f} min\n"
            f"----------------------------------------"
        )
        self.send_message(subject, body)

    def send_risk_alert(self, alert: Dict[str, Any]):
        """Notificación de alerta o violación de riesgo."""
        reason = alert.get("reason", "Violación de regla")
        pair = alert.get("pair", "N/A")
        strategy = alert.get("strategy", "N/A")
        if alert.get("type") == "limit_expired":
            self.send_message(f"{tag(pair)} [Orden limitada vencida] {pair}",
                              f"{reason}\nNo se abrió nada: no hubo pérdida ni ganancia. El OB se dejó de esperar.")
            return

        subject = f"{tag(pair)} [No se abrió] {pair} ({strategy})"
        body = (
            f"NO SE ABRIÓ: {pair} ({strategy})\n"
            f"----------------------------------------\n"
            f"Motivo: {reason}\n"
            f"----------------------------------------\n"
            f"El gestor de riesgo rechazó esta señal: no se opera y no te llegará su cierre."
            + shadow_note(reason)
        )
        self.send_message(subject, body)


_ORDER_STATUS_ES = {"FILLED": "ABIERTA", "REJECTED": "RECHAZADA", "CANCELLED": "CANCELADA"}
_KIND = {"practica": " · práctica", "prueba": " · prueba", "practica_ob": " · práctica OB"}
_SIDE_ES = {"BUY": "COMPRA", "SELL": "VENTA"}


def order_executed_message(order: Dict[str, Any]):
    """(asunto, cuerpo) del aviso de orden ejecutada, en palabras y con los precios redondeados."""
    from charts import digits, move_text

    pair = order.get("pair", "UNKNOWN")
    side = _SIDE_ES.get(str(order.get("direction", "")).upper(), str(order.get("direction", "")).upper())
    raw_status = str(order.get("status", "filled")).upper()
    status = _ORDER_STATUS_ES.get(raw_status, raw_status)
    strategy = order.get("strategy_name") or ""
    kind = _KIND.get(strategy, "")
    if (order.get("metadata") or {}).get("limitada") and raw_status == "FILLED":
        kind += " · orden limitada llenada"
    mode = "simulación" if settings.dry_run else f"MT5 {settings.mt5_server}"
    d = digits(pair)
    units = order.get("units") or 0
    lots = order.get("volume_lots")
    size = size_text(pair, units)

    def px(key):
        v = order.get(key)
        return f"{float(v):.{d}f}" if isinstance(v, (int, float)) else "-"

    def dist(key):
        v, e = order.get(key), order.get("entry_price")
        return f" ({move_text(pair, float(v) - float(e))} de la entrada)" if isinstance(v, (int, float)) and e else ""

    subject = f"{tag(pair)} [Orden {status}] {pair} {side}{kind} · {mode}"
    opened = raw_status == "FILLED"
    head = (f"ORDEN {status}: la operación ya está en curso. Te llega otro correo cuando se cierre "
            f"(en el stop o en el objetivo)." if opened else f"ORDEN {status}: la operación NO se abrió.")
    body = (
        f"{head}\n"
        f"----------------------------------------\n"
        f"Ambiente: {mode}\n"
        f"Instrumento: {pair} | {side}{kind}\n"
        f"Tamaño{' en la cuenta simulada' if settings.dry_run else ''}: {lots} lotes ({size})\n"
        f"Entrada: {px('entry_price')}\n"
        f"Stop Loss: {px('stop_loss')}{dist('stop_loss')}\n"
        f"Take Profit: {px('take_profit')}{dist('take_profit')}\n"
        f"Ticket: {order.get('broker_ticket') or '-'}\n"
        + (f"Motivo: {order['error']}\n" if order.get("error") else "")
        + "----------------------------------------\n"
        + ("Protegida con Stop Loss y Take Profit desde que se abrió." if opened else "")
    )
    return subject, body


def why_lines(factores: Any) -> List[str]:
    """Los datos que más movieron la probabilidad, en palabras: '↑ en las últimas 24 horas el precio bajó 0.40 %'."""
    from daily_report import _factor_text

    lines, seen = [], set()
    for f in factores or []:
        try:
            text = (f"{f['dato']}: sin dato todavía" if f.get("valor") is None
                    else _factor_text(f["dato"], float(f["valor"]), settings.granularity_minutes))
            up = float(f["aporte"]) > 0
        except (KeyError, TypeError, ValueError):
            continue
        if text in seen:  # hora_sin y hora_cos son el mismo dato para el usuario
            continue
        seen.add(text)
        lines.append(f"{'↑ a favor' if up else '↓ en contra'}: {text}")
    return lines


def ob_practice_lines(sig: Dict[str, Any]) -> List[str]:
    """POR QUÉ de la práctica OB: qué OB es, dónde espera la orden y hasta cuándo."""
    from charts import digits
    from shared.timefmt import fmt_local

    meta = sig.get("metadata") or {}
    ob = meta.get("ob") or {}
    d = digits(sig.get("pair", ""))
    buy = str(sig.get("direction", "")).lower() == "buy"
    lines = []
    if ob:
        lines.append(f"POR QUÉ: hay un order block {ob.get('dir', '')} SIN TOCAR de 1 hora en "
                     f"{float(ob['bottom']):.{d}f}–{float(ob['top']):.{d}f} (vela del {fmt_local(ob['vela'])}), "
                     f"a favor de la tendencia de 4 horas ({meta.get('tendencia_h4') or '-'}).")
    if "fvg" in ob:
        lines.append("HUECO (FVG) en el impulso: " + {
            True: "sí, el precio salió con fuerza.", False: "no.",
        }.get(ob["fvg"], "aún no se sabe, falta que cierre la próxima vela.") + " Solo se mide; no decide la entrada.")
    entry = sig.get("entry_price")
    entry_txt = f"{float(entry):.{d}f}" if isinstance(entry, (int, float)) else "-"
    lines.append(f"ORDEN LIMITADA: entra solo si el precio vuelve al borde del OB ({entry_txt}). "
                 f"Stop al otro lado del OB y objetivo a {meta.get('rr', 2)} veces el riesgo.")
    if sig.get("expires_at"):
        lines.append(f"Vence el {fmt_local(sig['expires_at'])}: si el precio no llega antes, se cancela sin "
                     "pérdida y te llega un aviso.")
    lines.append(f"Es práctica: mide si {'comprar' if buy else 'vender'} en un OB así funciona. No es una "
                 "estrategia validada y se cuenta aparte.")
    return lines


def tp_lines(sig: Dict[str, Any]) -> List[str]:
    """Los 3 objetivos de la señal (shared/targets.py) y en cuál cierra el sistema."""
    from charts import digits, move_text
    from shared.targets import tp_levels

    pair, entry, tp = sig.get("pair", "UNKNOWN"), sig.get("entry_price"), sig.get("take_profit")
    d = digits(pair)
    levels = tp_levels(entry, sig.get("stop_loss"), tp)
    if not levels:
        return [f"Take Profit: {float(tp):.{d}f}" if isinstance(tp, (int, float)) else "Take Profit: -"]
    notes = ("", " ← aquí cierra el sistema", "")
    return [f"TP{i}: {p:.{d}f} ({move_text(pair, p - float(entry))} · {r:.1f}R){note}"
            for i, ((p, r), note) in enumerate(zip(levels, notes), 1)] + [
        "TP1 y TP3 son referencias: se mide cuántas veces se tocan, pero el sistema no cierra por partes."]


def lot_lines(sig: Dict[str, Any]) -> List[str]:
    """Tu lote para esta señal según MY_BALANCE_USD y MY_RISK_PCT; vacío si no hay saldo configurado."""
    from shared.targets import tp_levels

    entry, sl, balance, pct = sig.get("entry_price"), sig.get("stop_loss"), settings.my_balance_usd, settings.my_risk_pct
    if balance <= 0 or not all(isinstance(v, (int, float)) for v in (entry, sl)):
        return []
    res = lot_for_risk(sig.get("pair", ""), balance, pct, float(entry), float(sl))
    if res is None:
        return []
    head = f"TU LOTE (saldo ${balance:,.2f}, riesgo {pct:g} % = ${balance * pct / 100:,.2f}): "
    if res["lots"] <= 0:
        return [head + f"no alcanza. El mínimo ({MIN_LOT}) perdería ${res['loss_min']:,.2f} en el stop "
                f"({res['loss_min'] / balance * 100:.1f} % de tu saldo): mejor no tomarla en esa cuenta."]
    levels = tp_levels(entry, sl, sig.get("take_profit"))
    gain = f" · en TP2 ganas ~${res['loss'] * levels[1][1]:,.2f}" if levels else ""
    return [head + f"{res['lots']:.2f} lotes", f"En el stop pierdes ~${res['loss']:,.2f}{gain} (sin contar spread ni "
            "comisión). Confirma en tu bróker cuánto vale 1 lote."]


def account_advice(sig: Dict[str, Any], now: Optional[datetime] = None,
                   cfg: Optional[Dict[str, Any]] = None) -> tuple:
    """
    ("DEMO" | "REAL", motivo) según config.yaml (recomendacion_cuenta). Fail-closed: REAL solo
    si la pausa terminó, la estrategia tiene evidencia y el lote cabe; cualquier duda → DEMO.
    """
    try:
        if cfg is None:
            from shared.config import load_trading_config
            cfg = load_trading_config()
        rule = (cfg or {}).get("recomendacion_cuenta") or {}
        desde = datetime.fromisoformat(str(rule["real_desde"])).replace(tzinfo=timezone.utc)
        validas = [str(s) for s in (rule.get("estrategias_real") or [])]
    except Exception as e:
        log.warning(f"recomendacion_cuenta no se pudo leer ({e}): se recomienda DEMO")
        return "DEMO", "no se pudo leer la regla de recomendación"

    now = now or datetime.now(timezone.utc)
    strategy = str(sig.get("strategy_name") or "")
    reasons = []
    if strategy == "prueba":
        return "DEMO", "es una prueba del circuito, no un análisis"
    if strategy not in validas:
        tipo = "es práctica y " if strategy in ("practica", "practica_ob") else ""
        reasons.append(f"{tipo}esta estrategia aún no tiene la evidencia de ventaja exigida para dinero real")
    if now < desde:
        reasons.append(f"la cuenta real está en pausa hasta el {desde:%d/%m/%Y}")
    entry, sl, balance = sig.get("entry_price"), sig.get("stop_loss"), settings.my_balance_usd
    if balance > 0 and all(isinstance(v, (int, float)) for v in (entry, sl)):
        res = lot_for_risk(sig.get("pair", ""), balance, settings.my_risk_pct, float(entry), float(sl))
        if res is not None and res["lots"] <= 0:
            reasons.append("con tu saldo el lote mínimo arriesga más de lo permitido")
    if reasons:
        return "DEMO", "; ".join(reasons)
    return "REAL", "estrategia validada y fuera de la pausa: usa el lote indicado y el stop siempre"


def account_line(sig: Dict[str, Any], now: Optional[datetime] = None) -> str:
    cuenta, motivo = account_advice(sig, now)
    return f"CUENTA RECOMENDADA: {cuenta} ({motivo})"


def signal_message(sig: Dict[str, Any]):
    """(asunto, cuerpo) del aviso de señal: qué operar, niveles redondeados y por qué lo cree el modelo."""
    from charts import digits, move_text

    pair = sig.get("pair", "UNKNOWN")
    side = _SIDE_ES.get(str(sig.get("direction", "")).upper(), str(sig.get("direction", "")).upper())
    strategy = sig.get("strategy_name") or ""
    kind = _KIND.get(strategy, "")
    conf = sig.get("confidence")
    limit = str(sig.get("order_type") or "market").lower() == "limit"
    meta = sig.get("metadata") or {}
    umbral = meta.get("umbral")
    d = digits(pair)

    def px(key):
        v = sig.get(key)
        return f"{float(v):.{d}f}" if isinstance(v, (int, float)) else "-"

    def dist(key):
        v, e = sig.get(key), sig.get("entry_price")
        return f" ({move_text(pair, float(v) - float(e))})" if isinstance(v, (int, float)) and e else ""

    conf_txt = f"{float(conf) * 100:.0f} %" if isinstance(conf, (int, float)) else "-"
    subject = f"{tag(pair)} [Señal] {pair} {side}{kind} · {conf_txt}"
    if limit:
        subject = f"{tag(pair)} [Señal] {pair} {side} LIMITADA{kind}"
    lines = [
        f"{tag(pair)} SEÑAL: {side} {'LIMITADA ' if limit else ''}{pair}{kind}",
        account_line(sig),
        "----------------------------------------",
        f"Entrada (orden limitada, espera el precio): {px('entry_price')}" if limit else
        f"Entrada aprox.: {px('entry_price')}",
        f"Stop Loss: {px('stop_loss')}{dist('stop_loss')}",
        *tp_lines(sig),
        *lot_lines(sig),
        "----------------------------------------",
    ]
    if strategy == "prueba":
        lines.append("POR QUÉ: es una operación de prueba enviada a mano para revisar el circuito; no es un análisis.")
    elif strategy == "practica_ob":
        lines += ob_practice_lines(sig)
    else:
        lines.append(f"POR QUÉ: confianza {conf_txt}. En 15 años de historia, de las situaciones parecidas a esta, "
                     f"~{conf_txt} tocaron el objetivo antes que el stop.")
        if strategy == "practica" and isinstance(umbral, (int, float)):
            lines.append(f"No llega al {float(umbral) * 100:.0f} % que exige el modelo: es la mejor del momento, "
                         f"se abre como práctica para medir.")
        why = why_lines(meta.get("por_que"))
        if why:
            lines.append("Lo que más pesó:")
            lines += [f"  {w}" for w in why]
        lines.append("Lo que el modelo NO mira: noticias, soportes y resistencias dibujados ni otros mercados; "
                     "solo los datos de las últimas velas.")
    lines += ["----------------------------------------", "Enviada al gestor de riesgo para validar el lote."]
    return subject, "\n".join(lines)
