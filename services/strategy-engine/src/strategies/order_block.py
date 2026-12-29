"""
Práctica de order block con ORDEN LIMITADA (reglas fijas en config.yaml, sección practica_ob).

En cada vela de 1 hora busca el OB más reciente que esté SIN TOCAR, a favor de la
tendencia de 4 horas y con menos de `edad_max_velas` velas. Si lo encuentra (y no se
avisó antes), emite una señal con order_type="limit":

- entrada (precio límite): el borde del OB más cercano al precio;
- stop: el otro borde más `buffer_stop_atr` ATR; objetivo: `rr` veces el riesgo;
- expires_at: cuando el OB cumple `edad_max_velas` velas.

Es práctica (estrategia "practica_ob", solo simulación): no está validada y se mide aparte.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Set, Tuple

import pandas as pd

from shared.models import OB_PRACTICE_STRATEGY, OrderType, Signal, SignalDirection
from shared.smc_core import atr_series, impulse_gap, order_blocks, trend

from strategies.base_strategy import BaseStrategy

DEFAULTS = {"temporalidad": "H1", "edad_max_velas": 48, "buffer_stop_atr": 0.1, "rr": 2.0,
            "exigir_tendencia_h4": True}


def h4_trend(df: pd.DataFrame) -> str:
    """Tendencia de 4 horas con las velas de 1 hora agrupadas (la vela de 4 h en curso se descarta)."""
    h4 = df.resample("4h", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    if len(h4) > 1 and df.index[-1] < h4.index[-1] + pd.Timedelta(hours=3):
        h4 = h4.iloc[:-1]  # la última vela de 4 horas aún no cerró
    if len(h4) < 50:
        return "mixta"
    return trend(h4, float(df["close"].iloc[-1]))


class OrderBlockPracticeStrategy(BaseStrategy):
    def __init__(self, pairs, params: Optional[Dict[str, Any]] = None):
        super().__init__(OB_PRACTICE_STRATEGY, {**DEFAULTS, **(params or {})})
        self.pairs = set(pairs)
        self.sent: Set[Tuple[str, Any]] = set()  # OB ya avisados (par, vela del OB en UTC)

    @staticmethod
    def _key(pair: str, when: Any) -> Tuple[str, Any]:
        t = pd.Timestamp(when)
        return pair, (t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC"))

    def remember(self, rows) -> int:
        """
        OB ya avisados antes de arrancar [(par, vela del OB)], leídos de la tabla signals. Sin esto, cada
        redeploy repetía las señales de los OB aún vigentes (el 2026-12-29 se repitieron EUR_USD y USD_JPY;
        el gestor las rechazaba por "posición activa" y ensuciaban el seguimiento en sombra).
        """
        before = len(self.sent)
        for pair, vela in rows:
            try:
                self.sent.add(self._key(pair, vela))
            except Exception:
                continue
        return len(self.sent) - before

    @property
    def min_candles_required(self) -> int:
        return 300  # x3 = 900 velas H1: ~225 velas de 4 horas para la EMA 200

    def supports(self, pair: str, granularity: str) -> bool:
        return pair in self.pairs and granularity.upper() == str(self.params["temporalidad"]).upper()

    def evaluate(self, df: pd.DataFrame, pair: str) -> Optional[Signal]:
        self.last_state = None
        if not self.validate_dataframe(df):
            return None
        p = self.params
        n = len(df)
        max_age = int(p["edad_max_velas"])
        # Duración de una vela: la menor distancia reciente. La de las dos últimas no sirve: en la
        # primera vela tras el fin de semana son ~49 h y la orden vencería meses después.
        bars = pd.Timedelta(min(df.index[-10:].diff().dropna())) if n > 1 else pd.Timedelta(hours=1)
        tf4 = h4_trend(df) if p["exigir_tendencia_h4"] else None
        atr = float(atr_series(df)[-1])
        price = float(df["close"].iloc[-1])

        cands = [ob for ob in order_blocks(df) if not ob["tocado"] and ob["idx"] >= n - max_age]
        if tf4 is not None:
            cands = [ob for ob in cands if ob["dir"] == tf4]
        cands = [ob for ob in cands if self._key(pair, ob["time"]) not in self.sent]
        # Con el fin de semana en medio, un OB de menos de 48 velas puede tener ya más de 48 horas
        cands = [ob for ob in cands if ob["time"] + bars * max_age > df.index[-1] + bars]
        self.last_state = {"tendencia_h4": tf4, "ob_candidatos": len(cands)}
        if not cands or not atr > 0:
            return None
        ob = max(cands, key=lambda o: o["idx"])  # el más reciente
        bull = ob["dir"] == "alcista"
        entry = ob["top"] if bull else ob["bottom"]
        # El precio ya está del otro lado del borde: el OB no está "sin tocar" (no debería pasar)
        if (bull and price <= entry) or (not bull and price >= entry):
            return None
        buffer = float(p["buffer_stop_atr"]) * atr
        sl = ob["bottom"] - buffer if bull else ob["top"] + buffer
        risk = abs(entry - sl)
        tp = entry + float(p["rr"]) * risk if bull else entry - float(p["rr"]) * risk
        ts = df.index[-1].to_pydatetime() if hasattr(df.index[-1], "to_pydatetime") else datetime.now(timezone.utc)
        expires = (ob["time"] + bars * max_age).to_pydatetime() if hasattr(ob["time"], "to_pydatetime") \
            else ts + timedelta(hours=max_age)
        self.sent.add(self._key(pair, ob["time"]))
        impulse = int(ob["fin"] - ob["idx"])
        gap = impulse_gap(df["high"].iloc[ob["idx"]:], df["low"].iloc[ob["idx"]:], bull, impulse)
        return Signal(
            pair=pair,
            strategy_name=self.name,
            direction=SignalDirection.BUY if bull else SignalDirection.SELL,
            confidence=0.5,  # sin probabilidad propia: no es un modelo
            timestamp=ts,
            entry_price=round(entry, 5),
            stop_loss=round(sl, 5),
            take_profit=round(tp, 5),
            order_type=OrderType.LIMIT,
            expires_at=expires,
            metadata={"practica_ob": True, "ob": {"dir": ob["dir"], "top": ob["top"], "bottom": ob["bottom"],
                                                  "vela": ob["time"].isoformat(), "impulso": impulse,
                                                  "fvg": None if gap is None else bool(gap)},
                      "tendencia_h4": tf4, "atr": atr, "rr": float(p["rr"])},
        )
