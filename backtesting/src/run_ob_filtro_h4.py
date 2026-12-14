"""
Prueba ÚNICA de la práctica de order block con y sin el filtro de tendencia de 4 horas,
PRE-REGISTRADA en config.yaml (sección ob_filtro_h4, 2026-12-14).

    python backtesting/src/run_ob_filtro_h4.py               # desde no_correr_antes
    python backtesting/src/run_ob_filtro_h4.py --adelantar   # antes, solo si el usuario lo decide

Descarga de Dukascopy lo que falte y escribe reports/<fecha>_ob_filtro_h4/: informe.md y
operaciones.csv. No envía órdenes.
"""
import argparse
import os
import sys
from datetime import datetime, timezone

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
sys.path.insert(0, os.path.join(ROOT, "services/strategy-engine/src"))
sys.path.insert(0, os.path.join(ROOT, "services/risk-manager/src"))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

import pandas as pd

from ob_filtro import HISTORY, Params, simulate
from run_instrumentos import PAPER_VERDICTS
from run_tendencia import stats
from shared.config import load_trading_config

VARIANTS = {"con_filtro": True, "sin_filtro": False}
NAMES = {"con_filtro": "Con filtro de 4 h (hoy)", "sin_filtro": "Sin filtro"}


def passes(dev: dict, fin: dict) -> bool:
    return all(s["v"].label in PAPER_VERDICTS and s["ret"] > 0 for s in (dev, fin))


def decide(res: dict) -> str:
    """La decisión fijada en config.yaml. `res[variante]` = (desarrollo, final), salidas de stats()."""
    a, b = res["con_filtro"], res["sin_filtro"]
    if any(s["n"] == 0 for s in (*a, *b)):
        return "SIN CONCLUSIÓN"
    if passes(*b) and all(y["exp"] > x["exp"] for x, y in zip(a, b)):
        return "QUITAR"
    if all(x["exp"] >= y["exp"] for x, y in zip(a, b)):
        return "MANTENER"
    return "SIN CONCLUSIÓN"


def split(trades: pd.DataFrame, cutoff: pd.Timestamp):
    return trades[trades["entry_time"] < cutoff], trades[trades["entry_time"] >= cutoff]


def build_report(trades: dict, counts: dict, cfg: dict) -> str:
    """`trades[variante]` = operaciones de la cartera; `counts[variante]` = señales, órdenes y vencidas."""
    val, sec = cfg["validacion"], cfg["ob_filtro_h4"]
    cutoff = pd.Timestamp(val["inicio_prueba_final"], tz="UTC")
    limit = 0.05 / (int(sec["pruebas_previas"]) + len(VARIANTS))
    res = {v: tuple(stats(part, val) for part in split(t, cutoff)) for v, t in trades.items()}

    md = [f"# Order block con y sin filtro de 4 horas · {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC", "",
          "Pre-registrado en `config.yaml` (sección `ob_filtro_h4`). Una cartera: "
          f"{', '.join(sec['instrumentos'])}. Después de spread, slippage, comisión y swap.", "",
          "| variante | periodo | operaciones | aciertos | R medio | R total | cuenta (1 % por op.) | peor caída | p | "
          "veredicto |", "|---|---|---|---|---|---|---|---|---|---|"]
    for v, pair in res.items():
        for name, s in zip(("Desarrollo", "Prueba final"), pair):
            md.append(f"| {NAMES[v]} | {name} | {s['n']} | {s['win'] * 100:.0f} % | {s['exp']:+.3f} | {s['r_total']:+.1f} | "
                      f"{s['ret']:+.1f} % | {s['dd']:.1f} % | {s['v'].p_value:.4f} | {s['v'].label} |")
    md += ["", f"**Decisión sobre el filtro (regla fijada antes): {decide(res)}.**", ""]
    for v, (dev, fin) in res.items():
        real = passes(dev, fin) and fin["v"].label == "VENTAJA CON EVIDENCIA" and fin["v"].p_value < limit
        n = counts[v]
        md.append(f"- {NAMES[v]}: ¿cumple? {'SÍ' if passes(dev, fin) else 'NO'}. Dinero real (p < {limit:.5f}): "
                  f"{'SÍ' if real else 'NO'}. {n['señales']} señales, {n['ordenes']} órdenes, {n['vencidas']} vencidas.")

    md += ["", "## Desglose (solo información: no se elige nada de aquí)", "",
           "| variante | grupo | desarrollo | prueba final |", "|---|---|---|---|"]
    for v, t in trades.items():
        groups = [(p, t["pair"] == p) for p in sec["instrumentos"]]
        groups += [("compras", t["side"] == "buy"), ("ventas", t["side"] == "sell")]
        if v == "sin_filtro":
            favor = t["a_favor"].astype(bool)
            groups += [("a favor de 4 h", favor), ("4 h mixta", t["tendencia_h4"] == "mixta"),
                       ("en contra de 4 h", ~favor & (t["tendencia_h4"] != "mixta"))]
        for name, mask in groups:
            cells = [f"{len(g)} · {g['r'].mean():+.3f} R" if len(g) else "0" for g in split(t[mask], cutoff)]
            md.append(f"| {NAMES[v]} | {name} | {cells[0]} | {cells[1]} |")
    return "\n".join(md)


def main():
    from data_loader import load_from_dukascopy
    from report import REPORTS_DIR

    parser = argparse.ArgumentParser(description="Order block con y sin filtro de 4 horas (pre-registrada)")
    parser.add_argument("--adelantar", action="store_true", help="correrla antes de la fecha acordada")
    args = parser.parse_args()
    cfg = load_trading_config()
    sec, p = cfg["ob_filtro_h4"], Params.from_config(cfg)
    if sec["estado"] != "pendiente":
        sys.exit(f"[x] Esta prueba ya se corrió (estado: {sec['estado']}). Es de una sola pasada.")
    if not args.adelantar and datetime.now(timezone.utc) < pd.Timestamp(sec["no_correr_antes"], tz="UTC"):
        sys.exit(f"[x] Acordada para el {sec['no_correr_antes']} o después. Para adelantarla: --adelantar")

    parts = {v: [] for v in VARIANTS}
    for pair in sec["instrumentos"]:
        df = load_from_dukascopy(pair, "H1", years=float(sec["anios"]))
        df = df[df.index < pd.Timestamp(sec["hasta"], tz="UTC")]
        if len(df) <= HISTORY:
            sys.exit(f"[x] {pair}: sin datos suficientes ({len(df)} velas). No se calcula nada a medias.")
        print(f"[v] {pair}: {len(df):,} velas [{df.index[0]:%Y-%m-%d} a {df.index[-1]:%Y-%m-%d}]")
        for v, flt in VARIANTS.items():
            parts[v].append(simulate(df, pair, p, flt))
    counts = {v: {k: sum(t.attrs[k] for t in ts) for k in ("señales", "ordenes", "vencidas")} for v, ts in parts.items()}
    trades = {}
    for v, ts in parts.items():
        for t in ts:
            t.attrs = {}
        trades[v] = pd.concat(ts, ignore_index=True).sort_values("entry_time").reset_index(drop=True)

    md = build_report(trades, counts, cfg)
    out = REPORTS_DIR / f"{datetime.now(timezone.utc):%Y%m%d_%H%M}_ob_filtro_h4"
    out.mkdir(parents=True, exist_ok=True)
    pd.concat([t.assign(variante=v) for v, t in trades.items()]).to_csv(out / "operaciones.csv", index=False)
    (out / "informe.md").write_text(md, encoding="utf-8")
    print("\n" + md + f"\n\n[v] Informe: {out / 'informe.md'}")
    print("[!] Anotar el resultado en config.yaml (ob_filtro_h4.estado) y en docs/BITACORA.md.")


if __name__ == "__main__":
    main()
