"""
Adaptadores de broker para el execution-engine.

  - MT5Broker: XM (o cualquier broker MT5), cuenta demo o real.
  - SimulatedBroker: paper trading con los precios reales guardados en la BD.

Órdenes limitadas (place_limit / limit_status): solo el simulador. MT5 las rechaza
(fail-closed) hasta que se implementen y prueben con órdenes pendientes reales.

Ambos exponen la misma interfaz, así el resto del servicio (ejecución,
reconciliación, snapshot de cuenta) no sabe contra cuál está operando.
"""
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set

import psycopg2
from psycopg2.extras import RealDictCursor

from shared.config import GRANULARITY_MINUTES, settings
from shared.fx import get_pip_size, instrument_costs, pnl_in_usd, simulated_symbol_spec
from shared.logger import get_logger
from shared.models import SIDE_STRATEGIES, AccountSummary, OrderRequest, OrderSide, SymbolSpec

log = get_logger(__name__)


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _parse_ts(v: Any) -> Optional[datetime]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return _utc(v)
    try:
        return _utc(datetime.fromisoformat(str(v).replace("Z", "+00:00")))
    except ValueError:
        return None


def _signal_meta(row: Dict[str, Any]) -> Dict[str, Any]:
    """La señal original guardada en orders.metadata (la escribe el risk-manager al reservar)."""
    meta = row.get("metadata") or {}
    if isinstance(meta, str):
        import json

        try:
            meta = json.loads(meta)
        except ValueError:
            return {}
    return (meta or {}).get("signal") or {}


def order_comment(order_id: int) -> str:
    """Comentario que identifica la posición en MT5 (permite recuperarla tras un reinicio)."""
    return f"fx#{order_id}"


class Broker(ABC):
    mode: str = ""

    @abstractmethod
    def connect(self) -> bool: ...

    @abstractmethod
    def account_summary(self) -> Optional[AccountSummary]: ...

    @abstractmethod
    def symbol_spec(self, pair: str) -> Optional[SymbolSpec]: ...

    @abstractmethod
    def market_order(self, req: OrderRequest) -> Dict[str, Any]:
        """Retorna {"ok", "ticket", "price", "sl", "tp", "volume", "error"}."""

    @abstractmethod
    def open_tickets(self) -> Set[str]:
        """Tickets de posiciones abiertas por el sistema. Lanza excepción si no se puede consultar."""

    @abstractmethod
    def closed_result(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Resultado de una posición cerrada {"exit_price","pnl","exit_reason","closed_at"} o None si sigue abierta."""

    @abstractmethod
    def find_position_by_order(self, order_id: int) -> Optional[Dict[str, Any]]:
        """Busca la posición abierta para una orden cuyo envío quedó a medias."""

    def place_limit(self, req: OrderRequest) -> Dict[str, Any]:
        """
        Coloca una orden limitada. {"ok", "ticket", "filled", "error"}; si el precio ya está
        del lado del límite se llena al instante: {"filled": True, "price", "sl", "tp", "volume"}.
        """
        return {"ok": False, "error": "Órdenes limitadas solo en simulación (DRY_RUN); este broker no las soporta"}

    def limit_status(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Orden limitada en espera: {"fill": precio, "at": cuándo}, {"cancel": motivo} o None si sigue."""
        return {"cancel": "Este broker no soporta órdenes limitadas"}

    def close(self):
        pass


class MT5Broker(Broker):
    mode = "mt5"

    def __init__(self):
        from shared.mt5_client import MT5Client

        self.client = MT5Client()

    def connect(self) -> bool:
        return self.client.connect()

    @property
    def is_real_account(self) -> bool:
        return self.client.is_real_account

    def account_summary(self) -> Optional[AccountSummary]:
        return self.client.get_account_summary()

    def symbol_spec(self, pair: str) -> Optional[SymbolSpec]:
        return self.client.get_symbol_spec(pair)

    def market_order(self, req: OrderRequest) -> Dict[str, Any]:
        if req.entry_price is None or req.stop_loss is None or req.take_profit is None:
            return {"ok": False, "error": "Orden sin entrada/SL/TP"}
        return self.client.market_order(
            pair=req.pair,
            side=req.direction,
            volume_lots=req.volume_lots,
            sl_distance=abs(req.entry_price - req.stop_loss),
            tp_distance=abs(req.take_profit - req.entry_price),
            comment=order_comment(req.order_id),
        )

    def open_tickets(self) -> Set[str]:
        return set(self.client.get_open_positions().keys())

    def closed_result(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return self.client.get_closed_position(row["broker_ticket"])

    def find_position_by_order(self, order_id: int) -> Optional[Dict[str, Any]]:
        p = self.client.find_position_by_comment(order_comment(order_id))
        if p is None:
            return None
        return {"ticket": str(p.ticket), "price": p.price_open, "sl": p.sl, "tp": p.tp, "volume": p.volume}

    def close(self):
        self.client.disconnect()


def _hit(c: Dict[str, Any], buy: bool, sl: float, tp: float, half_spread: float, allow_tp: bool = True):
    """
    ("sl"|"tp", precio) si la vela toca el stop o el objetivo con la línea que usa MT5, o None. Las velas son de
    precio medio: una compra se cierra con el BID (medio − medio spread) y una venta con el ASK (medio + medio
    spread). Stop y objetivo en la misma vela = stop (conservador).
    """
    if buy:
        if c["low"] - half_spread <= sl:
            return "sl", sl
        if allow_tp and c["high"] - half_spread >= tp:
            return "tp", tp
    else:
        if c["high"] + half_spread >= sl:
            return "sl", sl
        if allow_tp and c["low"] + half_spread <= tp:
            return "tp", tp
    return None


class MinuteFeed:
    """
    Velas de 1 minuto recientes de Dukascopy (precio medio, incluida la que se está formando), por par y en
    memoria, para que el simulador vea el stop, el objetivo y el llenado de una orden limitada en 1–2 minutos y
    no al cerrar la vela de 1 hora. Como mucho una descarga por par cada `refresh_s`. Si Dukascopy falla o la
    operación es más vieja que `max_days`, devuelve None y el simulador usa las velas de 1 hora de la BD.
    """

    def __init__(self, fetch: Optional[Callable] = None, refresh_s: int = 60, max_days: int = 10,
                 clock: Optional[Callable[[], datetime]] = None):
        self.fetch = fetch
        self.refresh_s, self.max_days = refresh_s, max_days
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._data: Dict[str, Any] = {}     # par -> DataFrame
        self._from: Dict[str, datetime] = {}
        self._at: Dict[str, datetime] = {}  # última descarga (o intento)

    def _download(self, pair: str, start: datetime, end: datetime):
        fetch = self.fetch
        if fetch is None:
            from shared.dukascopy import fetch_mid_candles as fetch
        return fetch(pair, "M1", start, end)

    def candles(self, pair: str, since: datetime) -> Optional[List[Dict[str, Any]]]:
        import pandas as pd

        now, since = self.clock(), _utc(since)
        if now - since > timedelta(days=self.max_days):
            return None
        df, last = self._data.get(pair), self._at.get(pair)
        stale = last is None or (now - last).total_seconds() >= self.refresh_s
        try:
            if df is None or since < self._from[pair]:
                if last is not None and not stale:
                    return None  # el intento anterior falló hace poco: no martillar a Dukascopy
                self._at[pair] = now
                df = self._download(pair, since - timedelta(minutes=1), now + timedelta(minutes=1))
                if df is None or df.empty:
                    return None
                self._data[pair], self._from[pair] = df, since
            elif stale:
                self._at[pair] = now
                new = self._download(pair, df.index[-1] - timedelta(minutes=2), now + timedelta(minutes=1))
                if new is not None and not new.empty:
                    df = pd.concat([df, new])
                    df = df[~df.index.duplicated(keep="last")].sort_index()
                    df = df[df.index >= now - timedelta(days=self.max_days)]
                    self._data[pair] = df
        except Exception as e:
            log.warning(f"Simulador: sin velas de 1 minuto de {pair} ({type(e).__name__}); se usan las de 1 hora")
            return None
        df = df[df.index >= since]
        if df.empty:
            return None
        return [{"timestamp": t.to_pydatetime(), "high": float(h), "low": float(lo)}
                for t, h, lo in zip(df.index, df["high"], df["low"])]


class SimulatedBroker(Broker):
    """
    Paper trading: ejecuta al último cierre de la BD (+ medio spread) y detecta
    SL/TP recorriendo las velas posteriores a la apertura (si en la misma vela
    se tocan ambos, se asume SL: criterio conservador). Cuenta en USD.
    Stop y objetivo se miden con la línea de MT5 (bid en compras, ask en ventas: _hit), y con
    `minutes` (MinuteFeed) en velas de 1 minuto; sin ellas, en las de 1 hora de la BD.
    """

    mode = "sim"

    def __init__(self, dsn: Optional[str] = None, minutes: Optional[MinuteFeed] = None):
        self.dsn = dsn or settings.postgres_dsn
        self._conn = None
        self.minutes = minutes

    def _minute_candles(self, pair: str, since: datetime) -> Optional[List[Dict[str, Any]]]:
        if self.minutes is None:
            return None
        try:
            return self.minutes.candles(pair, since)
        except Exception:
            log.exception("Simulador: fallaron las velas de 1 minuto; se usan las de 1 hora")
            return None

    def _cursor(self):
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self.dsn, connect_timeout=5)
            self._conn.autocommit = True
        return self._conn.cursor(cursor_factory=RealDictCursor)

    def connect(self) -> bool:
        try:
            with self._cursor() as cur:
                cur.execute("SELECT 1;")
            log.info("Execution Engine en modo SIMULACIÓN / PAPER TRADING (sin riesgo real).")
            return True
        except Exception as e:
            log.error(f"Simulador sin acceso a la BD: {e}")
            return False

    def _last_close(self, pair: str) -> Optional[float]:
        with self._cursor() as cur:
            cur.execute(
                "SELECT close FROM candles WHERE pair = %s AND granularity = %s ORDER BY timestamp DESC LIMIT 1;",
                (pair, settings.candle_granularity),
            )
            r = cur.fetchone()
        return float(r["close"]) if r else None

    def account_summary(self) -> Optional[AccountSummary]:
        with self._cursor() as cur:
            # Las operaciones de prueba y de práctica no mueven la cuenta simulada
            model_only = "AND (strategy_name IS NULL OR NOT strategy_name = ANY(%s))"
            cur.execute("SELECT COALESCE(SUM(pnl), 0) AS pnl FROM orders WHERE status = 'closed' AND execution_mode = 'sim' "
                        f"{model_only};", (SIDE_STRATEGIES,))
            realized = float(cur.fetchone()["pnl"])
            cur.execute(
                "SELECT pair, direction, units, entry_price FROM orders WHERE status = 'filled' AND execution_mode = 'sim' "
                f"{model_only};", (SIDE_STRATEGIES,)
            )
            open_rows = cur.fetchall()

        floating = 0.0
        for r in open_rows:
            price = self._last_close(r["pair"])
            if price is None:
                continue
            diff = price - r["entry_price"] if r["direction"] == OrderSide.BUY.value else r["entry_price"] - price
            floating += pnl_in_usd(r["pair"], diff, r["units"], price) or 0.0

        balance = settings.sim_initial_balance + realized
        return AccountSummary(
            balance=round(balance, 2),
            equity=round(balance + floating, 2),
            unrealized_pnl=round(floating, 2),
            realized_pnl=round(realized, 2),
            open_positions_count=len(open_rows),
            currency="USD",
            source="simulated",
        )

    def symbol_spec(self, pair: str) -> Optional[SymbolSpec]:
        price = self._last_close(pair)
        if price is None:
            return None
        return simulated_symbol_spec(pair, price)  # spread típico del instrumento (shared/fx.py)

    def market_order(self, req: OrderRequest) -> Dict[str, Any]:
        price = self._last_close(req.pair)
        if price is None or req.entry_price is None or req.stop_loss is None or req.take_profit is None:
            return {"ok": False, "error": "Sin precio en BD o la orden no trae SL/TP"}
        half_spread = instrument_costs(req.pair)["spread_pips"] * get_pip_size(req.pair) / 2
        sl_dist = abs(req.entry_price - req.stop_loss)
        tp_dist = abs(req.take_profit - req.entry_price)
        if req.direction == OrderSide.BUY:
            fill = price + half_spread
            sl, tp = fill - sl_dist, fill + tp_dist
        else:
            fill = price - half_spread
            sl, tp = fill + sl_dist, fill - tp_dist
        return {
            "ok": True,
            "ticket": f"SIM_{uuid.uuid4().hex[:8].upper()}",
            "price": round(fill, 5),
            "sl": round(sl, 5),
            "tp": round(tp, 5),
            "volume": req.volume_lots,
        }

    def place_limit(self, req: OrderRequest) -> Dict[str, Any]:
        price = self._last_close(req.pair)
        if price is None or req.entry_price is None or req.stop_loss is None or req.take_profit is None:
            return {"ok": False, "error": "Sin precio en BD o la orden limitada no trae precio, SL o TP"}
        if req.expires_at is not None and _utc(req.expires_at) <= datetime.now(timezone.utc):
            return {"ok": False, "error": "La orden limitada ya venció antes de colocarse"}
        half_spread = instrument_costs(req.pair)["spread_pips"] * get_pip_size(req.pair) / 2
        buy = req.direction == OrderSide.BUY
        fill = price + half_spread if buy else price - half_spread
        if (buy and fill <= req.entry_price) or (not buy and fill >= req.entry_price):
            # El precio ya está del lado del límite: se llena ahora, a un precio igual o mejor
            if not ((req.stop_loss < fill < req.take_profit) if buy else (req.take_profit < fill < req.stop_loss)):
                return {"ok": False, "error": "El precio actual ya está fuera del stop o del objetivo"}
            return {"ok": True, "filled": True, "ticket": f"SIM_{uuid.uuid4().hex[:8].upper()}",
                    "price": round(fill, 5), "sl": req.stop_loss, "tp": req.take_profit, "volume": req.volume_lots}
        return {"ok": True, "filled": False, "ticket": f"SIM_LMT_{uuid.uuid4().hex[:8].upper()}"}

    def limit_status(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Recorre las velas posteriores a la de la señal: se llena al precio límite cuando el
        precio de ejecución lo alcanza (compra: el ask = medio + medio spread baja hasta el
        límite; venta: el bid sube hasta él). Vence si llega expires_at sin llenarse.
        """
        sig = _signal_meta(row)
        since = _parse_ts(sig.get("timestamp")) or _utc(row.get("created_at") or datetime.now(timezone.utc))
        expires = _parse_ts(sig.get("expires_at"))
        # La señal sale al cerrar su vela: en velas de 1 minuto se mira desde ese cierre
        gran_min = GRANULARITY_MINUTES.get(settings.candle_granularity.upper(), 60)
        candles = self._minute_candles(row["pair"], since + timedelta(minutes=gran_min))
        if candles is None:
            with self._cursor() as cur:
                cur.execute(
                    "SELECT timestamp, high, low FROM candles WHERE pair = %s AND granularity = %s AND timestamp > %s "
                    "ORDER BY timestamp ASC;",
                    (row["pair"], settings.candle_granularity, since),
                )
                candles = cur.fetchall()
        limit = float(row["entry_price"])
        half_spread = instrument_costs(row["pair"])["spread_pips"] * get_pip_size(row["pair"]) / 2
        buy = row["direction"] == OrderSide.BUY.value
        for c in candles:
            if expires is not None and _utc(c["timestamp"]) >= expires:
                break
            if (buy and c["low"] + half_spread <= limit) or (not buy and c["high"] - half_spread >= limit):
                return {"fill": limit, "at": c["timestamp"]}
        if expires is not None and datetime.now(timezone.utc) >= expires:
            return {"cancel": f"Vencida: el precio no llegó a {limit} antes del {expires:%d/%m %H:%M} UTC"}
        return None

    def open_tickets(self) -> Set[str]:
        return set()  # se determina vela a vela en closed_result()

    def closed_result(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        is_buy = row["direction"] == OrderSide.BUY.value
        sl, tp = row["stop_loss"], row["take_profit"]
        half_spread = instrument_costs(row["pair"])["spread_pips"] * get_pip_size(row["pair"]) / 2
        opened = _utc(row["opened_at"])
        # Orden limitada: en la vela en que se llenó no se sabe si el objetivo llegó antes o después
        # de la entrada; solo cuenta el stop (criterio conservador, como SL y TP en la misma vela)
        limit_fill = _signal_meta(row).get("order_type") == "limit"
        candles = self._minute_candles(row["pair"], opened.replace(second=0, microsecond=0))
        if candles is not None:
            if limit_fill:
                # Llenada con velas de 1 hora (antes de este cambio): la hora entera es "la vela del llenado"
                hour_fill = opened.minute == 0 and opened.second == 0 and opened.microsecond == 0
                guard_until = opened + (timedelta(hours=1) if hour_fill else timedelta(minutes=1))
            else:
                # A mercado: desde el minuto siguiente al de la entrada (el de la entrada tiene precios de antes)
                candles = [c for c in candles if _utc(c["timestamp"]) > opened.replace(second=0, microsecond=0)]
                guard_until = opened
        else:
            with self._cursor() as cur:
                cur.execute(
                    """
                    SELECT timestamp, high, low FROM candles
                    WHERE pair = %s AND granularity = %s AND timestamp >= %s
                    ORDER BY timestamp ASC;
                    """,
                    (row["pair"], settings.candle_granularity, row["opened_at"]),
                )
                candles = cur.fetchall()
            guard_until = None

        for c in candles:
            ts = _utc(c["timestamp"])
            if guard_until is None:
                first = limit_fill and ts == opened
            else:
                first = limit_fill and ts < guard_until
            hit = _hit(c, is_buy, sl, tp, half_spread, allow_tp=not first)
            if hit:
                reason, exit_price = hit
                diff = exit_price - row["entry_price"] if is_buy else row["entry_price"] - exit_price
                pnl = pnl_in_usd(row["pair"], diff, row["units"], exit_price)
                return {
                    "exit_price": exit_price,
                    "pnl": round(pnl, 2) if pnl is not None else None,
                    "exit_reason": reason,
                    "closed_at": c["timestamp"],
                }
        return None

    def find_position_by_order(self, order_id: int) -> Optional[Dict[str, Any]]:
        return None

    def close(self):
        if self._conn and not self._conn.closed:
            self._conn.close()
        self._conn = None
