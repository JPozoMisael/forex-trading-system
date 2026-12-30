"""
Carga centralizada de configuración desde variables de entorno.
Todos los servicios importan este módulo para no duplicar lógica de .env
"""
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

# Al correr los servicios nativos en Windows (obligatorio con MT5/XM) nadie
# inyecta las variables del .env, así que lo cargamos aquí. override=False:
# si Docker Compose ya definió una variable, esa tiene prioridad.
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
except ImportError:
    pass


def _get_list(env_var: str, default: str = "") -> List[str]:
    raw = os.getenv(env_var, default)
    return [item.strip().upper() for item in raw.split(",") if item.strip()]


def _get_bool(env_var: str, default: str = "false") -> bool:
    return os.getenv(env_var, default).strip().lower() in ("true", "1", "yes")


# Minutos por vela para cada granularidad soportada.
GRANULARITY_MINUTES = {
    "M1": 1, "M5": 5, "M15": 15, "M30": 30,
    "H1": 60, "H4": 240, "D": 1440, "D1": 1440, "W1": 10080,
}


@dataclass(frozen=True)
class Settings:
    # OANDA (solo como fuente de datos alternativa; la ejecución real es vía MT5)
    oanda_api_key: str = os.getenv("OANDA_API_KEY", "")
    oanda_account_id: str = os.getenv("OANDA_ACCOUNT_ID", "")
    oanda_environment: str = os.getenv("OANDA_ENVIRONMENT", "practice")  # practice | live

    # Mercado
    forex_pairs: List[str] = field(default_factory=lambda: _get_list("FOREX_PAIRS", "EUR_USD,USD_JPY,GBP_USD,AUD_USD"))
    candle_granularity: str = os.getenv("CANDLE_GRANULARITY", "M5").upper()
    collector_poll_seconds: int = int(os.getenv("COLLECTOR_POLL_SECONDS", "15"))
    # Velas a descargar al arrancar para que las estrategias (EMA 200) tengan historia.
    collector_backfill_candles: int = int(os.getenv("COLLECTOR_BACKFILL_CANDLES", "1000"))
    # Estrategias del strategy-engine: ml (modelo de config.yaml), ma_crossover, mean_reversion.
    # (_get_list pasa a mayúsculas, pensado para pares; los nombres de estrategia van en minúsculas)
    active_strategies: List[str] = field(default_factory=lambda: [s.lower() for s in _get_list("ACTIVE_STRATEGIES", "ml")])

    # Base de datos (TimescaleDB / PostgreSQL)
    postgres_user: str = os.getenv("POSTGRES_USER", "forex")
    postgres_password: str = os.getenv("POSTGRES_PASSWORD", "forex_pw")
    postgres_db: str = os.getenv("POSTGRES_DB", "forex_data")
    postgres_host: str = os.getenv("POSTGRES_HOST", "localhost")
    postgres_port: int = int(os.getenv("POSTGRES_PORT", "5432"))

    # Redis
    redis_host: str = os.getenv("REDIS_HOST", "localhost")
    redis_port: int = int(os.getenv("REDIS_PORT", "6379"))
    redis_db: int = int(os.getenv("REDIS_DB", "0"))
    redis_password: str = os.getenv("REDIS_PASSWORD", "")

    # Gestión de Riesgo (Risk Manager)
    risk_per_trade_pct: float = float(os.getenv("RISK_PER_TRADE_PCT", "1.0"))  # % del balance por trade
    max_open_positions: int = int(os.getenv("MAX_OPEN_POSITIONS", "3"))
    max_daily_drawdown_pct: float = float(os.getenv("MAX_DAILY_DRAWDOWN_PCT", "5.0"))  # Kill-switch
    max_spread_pips: float = float(os.getenv("MAX_SPREAD_PIPS", "3.0"))  # Filtro de spread
    default_stop_loss_pips: float = float(os.getenv("DEFAULT_STOP_LOSS_PIPS", "20.0"))
    default_take_profit_pips: float = float(os.getenv("DEFAULT_TAKE_PROFIT_PIPS", "40.0"))
    min_risk_reward_ratio: float = float(os.getenv("MIN_RISK_REWARD_RATIO", "1.5"))
    # Antigüedad máxima del snapshot de cuenta publicado por el execution-engine.
    # Si es más viejo, el risk-manager rechaza todo (fail-closed).
    account_snapshot_max_age_seconds: int = int(os.getenv("ACCOUNT_SNAPSHOT_MAX_AGE_SECONDS", "60"))
    # Una orden aprobada que no se ejecutó en este tiempo se descarta (evita
    # ejecutar órdenes viejas al reiniciar un servicio).
    order_max_age_seconds: int = int(os.getenv("ORDER_MAX_AGE_SECONDS", "120"))

    # Modo de Ejecución: dry_run=true simula órdenes con datos reales sin tocar el broker.
    dry_run: bool = _get_bool("DRY_RUN", "true")
    # Candado extra: aunque DRY_RUN=false, el sistema se niega a operar una cuenta
    # REAL de MT5 si esto no está en true. Las cuentas demo no lo necesitan.
    allow_live_trading: bool = _get_bool("ALLOW_LIVE_TRADING", "false")
    # Balance inicial de la cuenta simulada (solo DRY_RUN).
    sim_initial_balance: float = float(os.getenv("SIM_INITIAL_BALANCE", "10000"))
    # Simulador: stop, objetivo y llenado de limitadas con velas de 1 minuto de Dukascopy (aviso en 1–2 min)
    sim_minute_candles: bool = _get_bool("SIM_MINUTE_CANDLES", "true")

    # Proveedor de datos y ejecución: "mt5" (XM y cualquier broker MT5) u "oanda" (solo datos).
    market_data_provider: str = os.getenv("MARKET_DATA_PROVIDER", "mt5").lower()

    # MT5 (requiere el terminal MT5 de escritorio abierto en la misma máquina Windows)
    mt5_login: int = int(os.getenv("MT5_LOGIN", "0") or "0")
    mt5_password: str = os.getenv("MT5_PASSWORD", "")
    mt5_server: str = os.getenv("MT5_SERVER", "")
    mt5_path: str = os.getenv("MT5_PATH", "")  # ruta a terminal64.exe si tienes varios terminales
    mt5_timeout: int = int(os.getenv("MT5_TIMEOUT", "60000"))
    # Sufijo de símbolos del broker. XM: Standard ""; Micro "micro"; Ultra Low "#" (verifícalo
    # con scripts/check_mt5.py).
    mt5_symbol_suffix: str = os.getenv("MT5_SYMBOL_SUFFIX", "")
    # Diferencia horaria del servidor MT5 respecto a UTC. "auto" = convención
    # "cierre de Nueva York" (UTC+2 invierno / UTC+3 verano) que usa XM.
    mt5_server_utc_offset: str = os.getenv("MT5_SERVER_UTC_OFFSET", "auto")
    mt5_magic: int = int(os.getenv("MT5_MAGIC", "260113"))
    slippage: int = int(os.getenv("SLIPPAGE", "10"))  # desviación máxima en points

    # Alertas Telegram
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    # Canal para compañeros (monitoring/channel.py): señales sin datos personales, su resultado y alarmas.
    # Vacío = solo el chat privado. El bot tiene que ser administrador del canal con permiso para publicar.
    telegram_channel_id: str = os.getenv("TELEGRAM_CHANNEL_ID", "")
    enable_telegram_signals: bool = _get_bool("ENABLE_TELEGRAM_SIGNALS", "true")
    enable_telegram_orders: bool = _get_bool("ENABLE_TELEGRAM_ORDERS", "true")
    enable_telegram_trades: bool = _get_bool("ENABLE_TELEGRAM_TRADES", "true")

    # Alertas por Email (SMTP, ej. Gmail con "contraseña de aplicación")
    email_smtp_host: str = os.getenv("EMAIL_SMTP_HOST", "smtp.gmail.com")
    email_smtp_port: int = int(os.getenv("EMAIL_SMTP_PORT", "587"))
    email_sender: str = os.getenv("EMAIL_SENDER", "")
    email_app_password: str = os.getenv("EMAIL_APP_PASSWORD", "")
    email_recipient: str = os.getenv("EMAIL_RECIPIENT", "")
    enable_email_signals: bool = _get_bool("ENABLE_EMAIL_SIGNALS", "true")
    enable_email_orders: bool = _get_bool("ENABLE_EMAIL_ORDERS", "true")
    enable_email_trades: bool = _get_bool("ENABLE_EMAIL_TRADES", "true")

    # Avisos de fallo (sistema caído, sin velas nuevas...) y reporte diario (lunes a viernes)
    enable_system_alerts: bool = _get_bool("ENABLE_SYSTEM_ALERTS", "true")
    enable_daily_report: bool = _get_bool("ENABLE_DAILY_REPORT", "true")
    # false = no se envía el reporte (ni correo ni Telegram); a su hora solo se abre la práctica
    send_daily_report: bool = _get_bool("SEND_DAILY_REPORT", "true")
    # Zona horaria del usuario para reportes y avisos (Ecuador = UTC-5, sin horario de verano)
    report_utc_offset_hours: int = int(os.getenv("REPORT_UTC_OFFSET_HOURS", "-5"))
    report_timezone_name: str = os.getenv("REPORT_TIMEZONE_NAME", "Ecuador")
    # Horas de los reportes EN HORA LOCAL (HH:MM separadas por coma): 01:30 antes
    # de Londres (abre 2:00 en Ecuador) y 08:00 con Nueva York abierta.
    report_times: List[str] = field(default_factory=lambda: _get_list("REPORT_TIMES", "01:30,08:00"))
    # Reportes (de REPORT_TIMES) que incluyen el repaso "qué habría pasado" de las últimas 24 h
    report_review_times: List[str] = field(default_factory=lambda: _get_list("REPORT_REVIEW_TIMES", "08:00"))
    # Calendario económico en el reporte (noticias de impacto alto de las monedas operadas)
    enable_econ_calendar: bool = _get_bool("ENABLE_ECON_CALENDAR", "true")
    econ_calendar_url: str = os.getenv("ECON_CALENDAR_URL", "https://nfs.faireconomy.media/ff_calendar_thisweek.json")
    # Operación de práctica en cada reporte: la de mayor probabilidad del modelo aunque no llegue
    # al umbral. Solo con DRY_RUN; se mide aparte y no mueve el balance simulado.
    enable_practice_trades: bool = _get_bool("ENABLE_PRACTICE_TRADES", "true")
    # Práctica de order block con órdenes limitadas (config.yaml, practica_ob). Solo con DRY_RUN.
    enable_ob_practice: bool = _get_bool("ENABLE_OB_PRACTICE", "true")
    # Tu lote en cada señal (solo texto, no cambia lo que opera el sistema): saldo de la cuenta donde
    # copias las señales (0 = no mostrarlo) y % que arriesgas por operación.
    my_balance_usd: float = float(os.getenv("MY_BALANCE_USD") or 0)
    my_risk_pct: float = float(os.getenv("MY_RISK_PCT") or 1)
    # Balance semanal de señales (Telegram + correo): día (0=lunes … 6=domingo) y hora LOCAL
    enable_weekly_balance: bool = _get_bool("ENABLE_WEEKLY_BALANCE", "true")
    weekly_balance_day: int = int(os.getenv("WEEKLY_BALANCE_DAY", "6"))
    weekly_balance_time: str = os.getenv("WEEKLY_BALANCE_TIME", "16:00")
    # Examen de reentrenamiento cada trimestre (config.yaml, reentrenamiento): solo medición
    enable_retrain_exam: bool = _get_bool("ENABLE_RETRAIN_EXAM", "true")
    # Desafío de cuenta pequeña en el reporte: cómo iría una cuenta de CHALLENGE_START_BALANCE que
    # copiara las operaciones cerradas (modelo y práctica) arriesgando CHALLENGE_RISK_PCT % de su saldo.
    # Solo informativo: no abre órdenes. CHALLENGE_START (AAAA-MM-DD) = desde cuándo contar; vacío = todas.
    enable_challenge: bool = _get_bool("ENABLE_CHALLENGE", "true")
    challenge_start_balance: float = float(os.getenv("CHALLENGE_START_BALANCE", "20"))
    challenge_target: float = float(os.getenv("CHALLENGE_TARGET", "300"))
    challenge_risk_pct: float = float(os.getenv("CHALLENGE_RISK_PCT", "5"))
    challenge_start: str = os.getenv("CHALLENGE_START", "")
    # Resumen de noticias del mundo en el reporte, escrito por Claude (API de Anthropic, se paga por uso:
    # es aparte de la suscripción de claude.ai). Sin ANTHROPIC_API_KEY la sección no sale.
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    enable_news_digest: bool = _get_bool("ENABLE_NEWS_DIGEST", "true")
    news_model: str = os.getenv("NEWS_MODEL", "claude-opus-5-5")
    # URLs RSS separadas por coma (sin pasar a mayúsculas como _get_list)
    news_feeds: List[str] = field(default_factory=lambda: [u.strip() for u in os.getenv("NEWS_FEEDS", ",".join([
        "https://www.fxstreet.com/rss/news",
        "https://www.investing.com/rss/news_1.rss",
        "https://www.investing.com/rss/news_14.rss",
        "https://www.cnbc.com/id/100727362/device/rss/rss.html",
    ])).split(",") if u.strip()])

    # Alarmas en tiempo real (monitoring/live_alerts.py): solo avisan y marcan las señales; no operan.
    # Alarma de mercado: vela de 10 min anormal (≥ MARKET_ALARM_FACTOR veces lo normal) o spread disparado.
    enable_market_alarm: bool = _get_bool("ENABLE_MARKET_ALARM", "true")
    market_alarm_interval_min: int = int(os.getenv("MARKET_ALARM_INTERVAL_MIN", "5"))
    market_alarm_factor: float = float(os.getenv("MARKET_ALARM_FACTOR", "4"))
    # Vigía de noticias: marca los titulares nuevos de impacto alto. NEWS_ALERT_METHOD: auto (Claude si hay
    # ANTHROPIC_API_KEY, si no palabras clave), claude o palabras (gratis, sin IA)
    news_alert_method: str = os.getenv("NEWS_ALERT_METHOD", "auto")
    enable_news_alerts: bool = _get_bool("ENABLE_NEWS_ALERTS", "true")
    news_alert_interval_min: int = int(os.getenv("NEWS_ALERT_INTERVAL_MIN", "20"))
    news_alert_model: str = os.getenv("NEWS_ALERT_MODEL", os.getenv("NEWS_MODEL", "claude-opus-5-5"))

    # Streams de Redis (persistentes: un servicio caído no pierde mensajes)
    channel_market_candle: str = "market:candle"          # Nueva vela cerrada (sufijo :PAR)
    channel_signals_new: str = "signals:new"              # Señal de estrategia
    channel_orders_approved: str = "orders:approved"      # Orden aprobada por Risk Manager
    channel_orders_executed: str = "orders:executed"      # Orden ejecutada en broker
    channel_orders_closed: str = "orders:closed"          # Posición cerrada
    channel_risk_alerts: str = "risk:alerts"              # Alerta de riesgo / sistema

    # Claves de estado en Redis publicadas por el execution-engine
    key_account_snapshot: str = "state:account"
    key_symbol_spec_prefix: str = "state:symbol:"
    # Última vela evaluada por el strategy-engine y lo que vio cada estrategia (sufijo PAR)
    key_strategy_state_prefix: str = "state:strategy:"
    key_daily_report_sent: str = "state:daily_report:last_sent"
    key_weekly_balance_sent: str = "state:weekly_balance:last_sent"
    key_retrain_exam_done: str = "state:retrain_exam:last_done"
    # Atraso de los datos: lista por par con cuántos minutos después del cierre llegó cada vela
    key_data_lag_prefix: str = "state:data_lag:"

    # General
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    environment: str = os.getenv("ENVIRONMENT", "development")

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def granularity_minutes(self) -> int:
        return GRANULARITY_MINUTES.get(self.candle_granularity, 5)

    @property
    def executes_on_broker(self) -> bool:
        """True si las órdenes van al broker real (cuenta demo o real de MT5)."""
        return self.market_data_provider == "mt5" and not self.dry_run


settings = Settings()

# config.yaml: parámetros del modelo, backtest, validación y paper trading
# (sin secretos; las claves siguen viniendo del .env vía Settings).
CONFIG_YAML_PATH = Path(__file__).resolve().parent.parent / "config.yaml"


def load_trading_config(path: Optional[Path] = None) -> Dict[str, Any]:
    import yaml

    with open(path or CONFIG_YAML_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def ob_practice_pairs(cfg: dict) -> List[str]:
    """Instrumentos de la práctica OB (config.yaml, practica_ob.instrumentos); por defecto los de producción."""
    return list((cfg.get("practica_ob") or {}).get("instrumentos") or (cfg.get("produccion") or {}).get("activos") or [])


def followed_pairs(cfg: dict) -> List[str]:
    """Todos los que operan de alguna forma: los del modelo y los de la práctica OB, sin repetir."""
    return list(dict.fromkeys(((cfg.get("produccion") or {}).get("activos") or []) + ob_practice_pairs(cfg)))


def instrument_config(cfg: Dict[str, Any], pair: str, granularity: Optional[str] = None) -> Dict[str, Any]:
    """
    config.yaml para un instrumento: `mercado.par` (y la temporalidad si se da) y
    sus costes de shared/fx.py (INSTRUMENT_COSTS). El resto (modelo, riesgo,
    validación) es el mismo para todos.
    """
    import copy

    from shared.fx import instrument_costs, normalize_pair

    out = copy.deepcopy(cfg)
    out["mercado"]["par"] = normalize_pair(pair)
    if granularity:
        out["mercado"]["temporalidad"] = granularity.upper()
    out["costes"].update(instrument_costs(pair))
    return out
