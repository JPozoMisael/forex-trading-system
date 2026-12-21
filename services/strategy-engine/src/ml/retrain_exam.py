"""
Examen de reentrenamiento: ¿el modelo aprende de lo que pasó? SOLO MEDICIÓN.

Reglas fijas en config.yaml (sección reentrenamiento, 2026-12-20). Cada trimestre:

- campeón: entrenado con los años anteriores al inicio del trimestre PASADO (el modelo
  que habría si no se reentrena);
- retador: lo mismo, con 3 meses más de datos (hasta el inicio del trimestre examinado);
- examen: cada vela H1 del trimestre examinado, que ninguno de los dos vio.

Se compara el error (Brier) de sus probabilidades contra lo que pasó. Nunca reemplaza el
modelo en vivo: solo informa si lo habría reemplazado.

Funciones puras sobre DataFrames (sin BD ni red): el script
scripts/examen_reentrenamiento.py descarga los datos, guarda y avisa.
"""
from datetime import timedelta
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from indicators import calculate_atr
from ml.labels import triple_barrier_outcomes
from shared.retrain_calendar import (  # noqa: F401  (se re-exportan para el script y los tests)
    ExamPlan, is_ready, last_complete_quarter, plan_from_name, quarter_start)
from strategies.ml_strategy import MLStrategy

MEJOR = "EL NUEVO ACIERTA MÁS"
PEOR = "EL NUEVO ACIERTA MENOS"
IGUAL = "SIN DIFERENCIA CLARA"


class ExamNotReady(Exception):
    """Faltan velas: el examen no se puede hacer todavía (o la descarga vino incompleta)."""


# ------------------------------------------------------------------ examen

def train_until(df: pd.DataFrame, cfg: Dict[str, Any], pair: str, cutoff: pd.Timestamp) -> MLStrategy:
    """Como el servidor al arrancar: los últimos anios_historia años, pero solo velas antes de `cutoff`."""
    years = float(cfg["mercado"]["anios_historia"])
    train = df[(df.index < cutoff) & (df.index >= cutoff - timedelta(days=365.25 * years))]
    return MLStrategy.train(train, cfg, pair)


def exam_frame(df: pd.DataFrame, cfg: Dict[str, Any], pair: str, plan: ExamPlan,
               champion: MLStrategy, challenger: MLStrategy) -> pd.DataFrame:
    """
    Por cada vela del trimestre examinado: probabilidades de los dos modelos (calculadas solo
    con velas hasta ella) y lo que pasó después con la compra y la venta (tp / sl / ninguno).
    """
    r, m, c = cfg["riesgo"], cfg["modelo"], cfg["costes"]
    seen = df[df.index < plan.examen_hasta]
    in_exam = seen.index >= plan.examen_desde
    if not in_exam.any():
        raise ExamNotReady(f"{pair}: no hay velas entre {plan.examen_desde:%Y-%m-%d} y {plan.examen_hasta:%Y-%m-%d}")

    camp = champion.model.predict_proba(champion._features(seen))[in_exam]
    ret = challenger.model.predict_proba(challenger._features(seen))[in_exam]

    atr = calculate_atr(df["high"], df["low"], df["close"], int(r["atr_periodo"]))
    res = triple_barrier_outcomes(df, atr, int(m["horizonte_velas"]), float(r["sl_atr"]), float(r["tp_atr"]),
                                  pair, float(c["spread_pips"]), float(c["slippage_pips"]))
    res = res.loc[camp.index]
    if res.isna().any().any():
        raise ExamNotReady(f"{pair}: faltan las velas posteriores al {plan.examen_hasta:%Y-%m-%d} para saber qué "
                           f"pasó con las últimas horas del trimestre")
    return pd.DataFrame({
        "p_long_campeon": camp["p_long"], "p_short_campeon": camp["p_short"],
        "p_long_retador": ret["p_long"], "p_short_retador": ret["p_short"],
        "res_long": res["long"], "res_short": res["short"],
    }, index=camp.index)


def hourly_error(data: pd.DataFrame, who: str) -> pd.Series:
    """Brier de cada hora: promedio de compra y venta de (probabilidad - acertó)^2."""
    hit_l = (data["res_long"] == "tp").astype(float)
    hit_s = (data["res_short"] == "tp").astype(float)
    return ((data[f"p_long_{who}"] - hit_l) ** 2 + (data[f"p_short_{who}"] - hit_s) ** 2) / 2


def week_bootstrap_ci(diff: pd.Series, n_boot: int, seed: int) -> tuple:
    """IC del 95 % de la media de `diff` remuestreando semanas completas (horas seguidas no son independientes)."""
    weeks = diff.groupby(diff.index.tz_convert(None).to_period("W"))
    sums, counts = weeks.sum().to_numpy(), weeks.count().to_numpy()
    if len(sums) < 2:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    pick = rng.integers(0, len(sums), size=(n_boot, len(sums)))
    means = sums[pick].sum(axis=1) / counts[pick].sum(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def verdict(ci_low: float, ci_high: float) -> str:
    if ci_high < 0:
        return MEJOR
    if ci_low > 0:
        return PEOR
    return IGUAL


def trades_summary(data: pd.DataFrame, who: str, threshold: float, rr: float) -> Dict[str, Any]:
    """Horas en que el modelo habría operado (probabilidad >= umbral), juntando compra y venta."""
    out = {"n": 0, "tp": 0, "sl": 0}
    for side in ("long", "short"):
        mask = data[f"p_{side}_{who}"] >= threshold
        res = data.loc[mask, f"res_{side}"]
        out["n"] += int(mask.sum())
        out["tp"] += int((res == "tp").sum())
        out["sl"] += int((res == "sl").sum())
    n = out["n"]
    out["pct_tp"] = out["tp"] / n if n else None
    out["r_aprox"] = (out["tp"] * rr - out["sl"]) / n if n else None
    return out


def retrainer_hours(data: pd.DataFrame, threshold: float, rr: float) -> List[Dict[str, Any]]:
    """
    Horas en que el reentrenado (retador) habría operado, agrupadas en tramos: horas seguidas
    del mismo lado. Por tramo: qué pasó en cada hora (objetivo / stop / ninguno) y en cuántas
    habría operado también el modelo sin reentrenar (campeón).
    """
    step = pd.Timedelta(hours=1) if len(data) < 2 else min(data.index[1:] - data.index[:-1])
    out: List[Dict[str, Any]] = []
    for side, name in (("long", "compra"), ("short", "venta")):
        hours = data[data[f"p_{side}_retador"] >= threshold]
        if hours.empty:
            continue
        block = (hours.index.to_series().diff() != step).cumsum()
        for _, g in hours.groupby(block.to_numpy()):
            res = g[f"res_{side}"]
            tp, sl = int((res == "tp").sum()), int((res == "sl").sum())
            out.append({"desde": g.index[0].isoformat(), "hasta": g.index[-1].isoformat(), "lado": name,
                        "horas": len(g), "objetivo": tp, "stop": sl, "ninguno": len(g) - tp - sl,
                        "r_aprox": (tp * rr - sl) / len(g),
                        "prob_max": float(g[f"p_{side}_retador"].max()),
                        "tambien_campeon": int((g[f"p_{side}_campeon"] >= threshold).sum())})
    return sorted(out, key=lambda t: t["desde"])


def compare(data: pd.DataFrame, champion: MLStrategy, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Resultado del examen de un instrumento (todo lo que se guarda y se informa)."""
    sec = cfg.get("reentrenamiento") or {}
    err_c, err_r = hourly_error(data, "campeon"), hourly_error(data, "retador")
    lo, hi = week_bootstrap_ci(err_r - err_c, int(sec.get("n_bootstrap", 2000)), int(sec.get("semilla", 42)))

    # "Adivinar siempre el promedio": la tasa de aciertos con la que se entrenó el campeón
    meta = champion.model.meta
    base_l, base_s = float(meta.get("tasa_base_long", np.nan)), float(meta.get("tasa_base_short", np.nan))
    hit_l, hit_s = (data["res_long"] == "tp").astype(float), (data["res_short"] == "tp").astype(float)
    err_ref = float((((base_l - hit_l) ** 2 + (base_s - hit_s) ** 2) / 2).mean())

    r = cfg["riesgo"]
    rr, threshold = float(r["tp_atr"]) / float(r["sl_atr"]), float(cfg["modelo"]["umbral_probabilidad"])
    return {
        "horas": int(len(data)),
        "semanas": int(data.index.tz_convert(None).to_period("W").nunique()),
        "error_campeon": float(err_c.mean()),
        "error_retador": float(err_r.mean()),
        "error_promedio": err_ref,
        "diferencia": float((err_r - err_c).mean()),
        "ic_bajo": lo,
        "ic_alto": hi,
        "veredicto": verdict(lo, hi),
        "aciertos_reales": {"compra": float(hit_l.mean()), "venta": float(hit_s.mean())},
        "operaria": {"campeon": trades_summary(data, "campeon", threshold, rr),
                     "retador": trades_summary(data, "retador", threshold, rr)},
        "horas_retador": retrainer_hours(data, threshold, rr),
    }


def run_exam(df: pd.DataFrame, cfg: Dict[str, Any], pair: str, plan: ExamPlan, log=print) -> Dict[str, Any]:
    """Entrena los dos modelos y los examina. `cfg` ya es el del instrumento (instrument_config)."""
    log(f"  {pair}: entrenando el campeón (datos hasta {plan.campeon_hasta:%Y-%m-%d})...")
    champion = train_until(df, cfg, pair, plan.campeon_hasta)
    log(f"  {pair}: entrenando el retador (datos hasta {plan.retador_hasta:%Y-%m-%d})...")
    challenger = train_until(df, cfg, pair, plan.retador_hasta)
    data = exam_frame(df, cfg, pair, plan, champion, challenger)
    out = compare(data, champion, cfg)
    out["modelos"] = {"campeon": {k: champion.model.meta.get(k) for k in ("desde", "hasta", "muestras")},
                      "retador": {k: challenger.model.meta.get(k) for k in ("desde", "hasta", "muestras")}}
    return out
