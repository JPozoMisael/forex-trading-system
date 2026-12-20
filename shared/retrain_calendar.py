"""
Calendario del examen de reentrenamiento (config.yaml, sección reentrenamiento): qué trimestre
se examina y con qué fechas se entrena cada modelo. Sin dependencias pesadas: lo usan el
monitoring (para saber cuándo lanzarlo) y ml/retrain_exam.py (para hacerlo).
"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pandas as pd


@dataclass(frozen=True)
class ExamPlan:
    nombre: str                  # p. ej. "2026-T3"
    examen_desde: pd.Timestamp   # inicio del trimestre examinado (= fin de los datos del retador)
    examen_hasta: pd.Timestamp   # fin del trimestre examinado (excluido)
    campeon_hasta: pd.Timestamp  # fin de los datos del campeón (excluido): un trimestre antes

    @property
    def retador_hasta(self) -> pd.Timestamp:
        return self.examen_desde


def quarter_start(ts: Any) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    return pd.Timestamp(year=ts.year, month=(ts.month - 1) // 3 * 3 + 1, day=1, tz="UTC")


def _plan(start: pd.Timestamp) -> ExamPlan:
    return ExamPlan(nombre=f"{start.year}-T{(start.month - 1) // 3 + 1}", examen_desde=start,
                    examen_hasta=start + pd.DateOffset(months=3), campeon_hasta=start - pd.DateOffset(months=3))


def last_complete_quarter(now: Optional[datetime] = None) -> ExamPlan:
    """El último trimestre ya terminado a `now`."""
    return _plan(quarter_start(now or datetime.now(timezone.utc)) - pd.DateOffset(months=3))


def plan_from_name(nombre: str) -> ExamPlan:
    m = re.fullmatch(r"(\d{4})-T([1-4])", nombre.strip().upper())
    if not m:
        raise ValueError(f"Trimestre '{nombre}' no válido: usa AAAA-T1 … AAAA-T4 (p. ej. 2026-T3)")
    return _plan(pd.Timestamp(year=int(m.group(1)), month=(int(m.group(2)) - 1) * 3 + 1, day=1, tz="UTC"))


def is_ready(plan: ExamPlan, now: datetime, dias_espera: float) -> bool:
    """Hace falta el futuro de las últimas velas (horizonte del modelo): se esperan unos días."""
    return pd.Timestamp(now) >= plan.examen_hasta + timedelta(days=float(dias_espera))
