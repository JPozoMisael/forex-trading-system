"""
Examen de reentrenamiento (SOLO MEDICIÓN; reglas en config.yaml, sección reentrenamiento):
¿un modelo entrenado con 3 meses más de datos predice mejor que el que había?

    python scripts/examen_reentrenamiento.py                       # último trimestre terminado
    python scripts/examen_reentrenamiento.py --trimestre 2026-T3
    python scripts/examen_reentrenamiento.py --datos-locales       # data/dukascopy_<PAR>_H1.parquet, sin descargar
    python scripts/examen_reentrenamiento.py --enviar              # además Telegram y correo

En el servidor lo lanza solo el monitoring cada trimestre (ENABLE_RETRAIN_EXAM). Guarda el
resultado en la tabla retrain_exams (si hay BD) y el informe en reports/. Nunca cambia el
modelo en vivo.
"""
import argparse
import json
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "services/strategy-engine/src"), os.path.join(ROOT, "services/monitoring/src")):
    sys.path.insert(0, p)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import pandas as pd

from ml.retrain_exam import MEJOR, PEOR, ExamNotReady, ExamPlan, last_complete_quarter, plan_from_name, run_exam
from shared.config import instrument_config, load_trading_config, settings
from shared.timefmt import zona

WARMUP_DAYS = 120
TELEGRAM_MAX_TRAMOS = 8  # por instrumento; el correo y el informe llevan todos  # velas antes del entrenamiento para los indicadores (EMA 200, etc.)

UPSERT = """
INSERT INTO retrain_exams (trimestre, pair, granularity, examen_desde, examen_hasta, campeon_hasta, retador_hasta,
                           horas, error_campeon, error_retador, error_promedio, diferencia, ic_bajo, ic_alto,
                           veredicto, detalle)
VALUES (%(trimestre)s, %(pair)s, %(granularity)s, %(examen_desde)s, %(examen_hasta)s, %(campeon_hasta)s,
        %(retador_hasta)s, %(horas)s, %(error_campeon)s, %(error_retador)s, %(error_promedio)s, %(diferencia)s,
        %(ic_bajo)s, %(ic_alto)s, %(veredicto)s, %(detalle)s)
ON CONFLICT (trimestre, pair, granularity) DO UPDATE SET
    examen_desde = EXCLUDED.examen_desde, examen_hasta = EXCLUDED.examen_hasta,
    campeon_hasta = EXCLUDED.campeon_hasta, retador_hasta = EXCLUDED.retador_hasta, horas = EXCLUDED.horas,
    error_campeon = EXCLUDED.error_campeon, error_retador = EXCLUDED.error_retador,
    error_promedio = EXCLUDED.error_promedio, diferencia = EXCLUDED.diferencia, ic_bajo = EXCLUDED.ic_bajo,
    ic_alto = EXCLUDED.ic_alto, veredicto = EXCLUDED.veredicto, detalle = EXCLUDED.detalle, created_at = now();
"""


# ------------------------------------------------------------------ datos

def load_candles(pair: str, gran: str, plan: ExamPlan, years: float, local: bool) -> pd.DataFrame:
    """Velas cerradas desde los años de entrenamiento del campeón hasta hoy."""
    start = plan.campeon_hasta - timedelta(days=365.25 * years + WARMUP_DAYS)
    now = datetime.now(timezone.utc)
    if local:
        path = Path(ROOT) / "data" / f"dukascopy_{pair}_{gran}.parquet"
        if not path.exists():
            raise ExamNotReady(f"{pair}: no existe {path} (descárgalo con scripts/descargar_datos.py)")
        df = pd.read_parquet(path)
    else:
        from shared.dukascopy import fetch_mid_candles, only_closed

        df = only_closed(fetch_mid_candles(pair, gran, start.to_pydatetime(), now), gran, now)
    df = df[df.index >= start]
    if df.empty:
        raise ExamNotReady(f"{pair}: sin velas desde {start:%Y-%m-%d}")
    return df


# ------------------------------------------------------------------ textos

def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.0f} %"


def _ops(o: dict) -> str:
    if not o["n"]:
        return "no habría operado"
    return f"{o['n']} horas · objetivo {_pct(o['pct_tp'])} · R aprox. {o['r_aprox']:+.2f}"


def tramo_text(t: dict) -> str:
    """Un tramo de horas seguidas en que el reentrenado habría operado, en palabras."""
    from shared.timefmt import fmt_local

    icon = "🟢" if t["lado"] == "compra" else "🔴"
    res = [f"objetivo {t['objetivo']}" if t["objetivo"] else "", f"stop {t['stop']}" if t["stop"] else "",
           f"ninguno {t['ninguno']}" if t["ninguno"] else ""]
    both = ("también el actual" if t["tambien_campeon"] == t["horas"] else
            "solo el reentrenado" if not t["tambien_campeon"] else
            f"el actual en {t['tambien_campeon']} de {t['horas']}")
    return (f"{icon} {t['lado']} · {fmt_local(t['desde'])} · {t['horas']} h (prob. hasta {t['prob_max'] * 100:.0f} %): "
            f"{', '.join(x for x in res if x)} · R aprox. {t['r_aprox']:+.2f} · {both}")


def tramos_lines(r: dict, limit: int = 0) -> list:
    tramos = r.get("horas_retador") or []
    if not tramos:
        return ["El reentrenado no habría operado ninguna hora."]
    shown = tramos[:limit] if limit else tramos
    lines = [tramo_text(t) for t in shown]
    if len(tramos) > len(shown):
        lines.append(f"… y {len(tramos) - len(shown)} tramos más (en el correo)")
    return lines


def pair_md(pair: str, r: dict) -> str:
    skill = lambda e: (1 - e / r["error_promedio"]) * 100 if r["error_promedio"] else float("nan")
    lines = [
        f"## {pair}: {r['veredicto']}", "",
        f"{r['horas']:,} horas en {r['semanas']} semanas. Tocó el objetivo: compra "
        f"{_pct(r['aciertos_reales']['compra'])}, venta {_pct(r['aciertos_reales']['venta'])}.", "",
        "| | error (menos = mejor) | frente a adivinar el promedio | habría operado |",
        "|---|---|---|---|",
        f"| campeón (sin reentrenar) | {r['error_campeon']:.4f} | {skill(r['error_campeon']):+.1f} % | "
        f"{_ops(r['operaria']['campeon'])} |",
        f"| retador (reentrenado) | {r['error_retador']:.4f} | {skill(r['error_retador']):+.1f} % | "
        f"{_ops(r['operaria']['retador'])} |",
        f"| adivinar siempre el promedio | {r['error_promedio']:.4f} | 0 % | — |", "",
        f"Diferencia (retador − campeón): {r['diferencia']:+.5f}, intervalo del 95 % "
        f"[{r['ic_bajo']:+.5f}, {r['ic_alto']:+.5f}].", "",
        f"**Horas en que el reentrenado habría operado** ({zona()}; horas seguidas del mismo lado juntas; "
        "«objetivo / stop / ninguno» = qué pasó con la operación de cada hora):", "",
    ]
    lines += [f"- {x}" for x in tramos_lines(r)]
    return "\n".join(lines)


def report_md(plan: ExamPlan, results: dict, errors: dict) -> str:
    lines = [
        f"# Examen de reentrenamiento · {plan.nombre} · {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC", "",
        "**Solo medición: el modelo en vivo no cambió.** Reglas en `config.yaml`, sección `reentrenamiento`.", "",
        f"- Campeón: el modelo sin reentrenar, con datos hasta el {plan.campeon_hasta:%Y-%m-%d}.",
        f"- Retador: reentrenado con 3 meses más, hasta el {plan.retador_hasta:%Y-%m-%d}.",
        f"- Examen: cada hora del {plan.examen_desde:%Y-%m-%d} al "
        f"{plan.examen_hasta - timedelta(days=1):%Y-%m-%d}, que ninguno de los dos vio.", "",
        "Error = qué tan lejos quedó la probabilidad de lo que pasó (Brier). «Frente a adivinar el promedio»: "
        "cuánto menos se equivoca que decir siempre la tasa de aciertos de la historia; cerca de 0 % o "
        "negativo = el modelo no sabe más que el promedio. «Habría operado» es solo informativo: horas "
        "seguidas comparten el futuro y valen menos que operaciones independientes.",
    ]
    for pair, r in results.items():
        lines += ["", pair_md(pair, r)]
    for pair, e in errors.items():
        lines += ["", f"## {pair}: no se pudo examinar", "", e]
    return "\n".join(lines)


def short_text(plan: ExamPlan, results: dict, errors: dict) -> str:
    """Resumen del aviso: el veredicto de cada instrumento."""
    icon = {MEJOR: "🟢", PEOR: "🔴"}
    lines = [f"🎓 Examen de reentrenamiento {plan.nombre} (solo medición, el modelo no cambió)", "",
             f"¿Un modelo con 3 meses más de datos predice mejor el trimestre "
             f"{plan.examen_desde:%d/%m}–{plan.examen_hasta - timedelta(days=1):%d/%m/%Y}?", ""]
    for pair, r in results.items():
        better = "mejora" if r["error_retador"] < r["error_promedio"] else "NO mejora"
        lines.append(f"{icon.get(r['veredicto'], '⚪')} {pair}: {r['veredicto']}. "
                     f"El reentrenado {better} a adivinar el promedio.")
    for pair in errors:
        lines.append(f"⚠️ {pair}: no se pudo examinar (ver log)")
    replaced = [p for p, r in results.items() if r["veredicto"] == MEJOR]
    lines += ["", f"Habría reemplazado el modelo en: {', '.join(replaced) if replaced else 'ninguno'}.",
              "Se decide si se activa en la revisión del 2027-02-09."]
    return "\n".join(lines)


# ------------------------------------------------------------------ guardar y avisar

def save_db(plan: ExamPlan, gran: str, results: dict) -> None:
    import psycopg2

    with psycopg2.connect(settings.postgres_dsn, connect_timeout=5) as conn, conn.cursor() as cur:
        for pair, r in results.items():
            cur.execute(UPSERT, {
                "trimestre": plan.nombre, "pair": pair, "granularity": gran,
                "examen_desde": plan.examen_desde.to_pydatetime(), "examen_hasta": plan.examen_hasta.to_pydatetime(),
                "campeon_hasta": plan.campeon_hasta.to_pydatetime(),
                "retador_hasta": plan.retador_hasta.to_pydatetime(), "horas": r["horas"],
                "error_campeon": r["error_campeon"], "error_retador": r["error_retador"],
                "error_promedio": r["error_promedio"], "diferencia": r["diferencia"],
                "ic_bajo": None if pd.isna(r["ic_bajo"]) else r["ic_bajo"],
                "ic_alto": None if pd.isna(r["ic_alto"]) else r["ic_alto"],
                "veredicto": r["veredicto"], "detalle": json.dumps(r, default=str),
            })


def hours_text(pair: str, r: dict, limit: int = 0) -> str:
    """Las horas en que el reentrenado habría operado en un instrumento (limit=0: todos los tramos)."""
    o = r["operaria"]["retador"]
    head = (f"{o['n']} horas, objetivo {_pct(o['pct_tp'])}, R aprox. {o['r_aprox']:+.2f}" if o["n"]
            else "ninguna hora")
    return "\n".join([f"📋 {pair}: el reentrenado habría operado {head} ({zona()}):"] + tramos_lines(r, limit))


def notify(subject: str, summary: str, results: dict = None) -> None:
    """Telegram: el resumen y un mensaje por instrumento (cabe en el límite). Correo: todo junto y completo."""
    from email_alerts import EmailNotifier
    from telegram_alerts import TelegramNotifier

    results = results or {}
    telegram = TelegramNotifier()
    telegram.send_message(summary, markdown=False)
    for pair, r in results.items():
        telegram.send_message(hours_text(pair, r, TELEGRAM_MAX_TRAMOS), markdown=False)
    EmailNotifier().send_message(subject, "\n\n".join([summary] + [hours_text(p, r) for p, r in results.items()]))


def main() -> int:
    parser = argparse.ArgumentParser(description="Examen de reentrenamiento (solo medición)")
    parser.add_argument("--trimestre", help="AAAA-T1 … AAAA-T4; por defecto, el último terminado")
    parser.add_argument("--instrumentos", help="por defecto, produccion.activos de config.yaml")
    parser.add_argument("--datos-locales", action="store_true", help="usar data/dukascopy_<PAR>_H1.parquet")
    parser.add_argument("--sin-bd", action="store_true", help="no guardar en la tabla retrain_exams")
    parser.add_argument("--enviar", action="store_true", help="avisar por Telegram y correo")
    args = parser.parse_args()

    cfg = load_trading_config()
    gran = cfg["mercado"]["temporalidad"]
    plan = plan_from_name(args.trimestre) if args.trimestre else last_complete_quarter()
    pairs = ([p.strip().upper() for p in args.instrumentos.split(",") if p.strip()] if args.instrumentos
             else (cfg.get("produccion") or {}).get("activos") or [cfg["mercado"]["par"]])
    print(f"Examen de reentrenamiento {plan.nombre} ({gran}): {', '.join(pairs)}")

    results, errors = {}, {}
    for pair in pairs:
        try:
            icfg = instrument_config(cfg, pair)
            df = load_candles(pair, gran, plan, float(icfg["mercado"]["anios_historia"]), args.datos_locales)
            print(f"  {pair}: {len(df):,} velas [{df.index[0]:%Y-%m-%d} a {df.index[-1]:%Y-%m-%d}]")
            results[pair] = run_exam(df, icfg, pair, plan)
            print(f"  {pair}: {results[pair]['veredicto']}")
        except Exception as e:  # un instrumento que falla no detiene a los demás
            errors[pair] = f"{type(e).__name__}: {e}"
            print(f"  [x] {pair}: {errors[pair]}")
            if not isinstance(e, ExamNotReady):
                traceback.print_exc()

    md = report_md(plan, results, errors)
    out_dir = Path(ROOT) / "reports" / f"{datetime.now(timezone.utc):%Y%m%d_%H%M}_reentrenamiento_{plan.nombre}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "informe.md").write_text(md, encoding="utf-8")
    print("\n" + md + f"\n\n[v] Informe: {out_dir / 'informe.md'}")

    if results and not args.sin_bd:
        try:
            save_db(plan, gran, results)
            print("[v] Guardado en retrain_exams")
        except Exception as e:
            print(f"[x] No se pudo guardar en la BD: {e}")
    if args.enviar:
        notify(f"Examen de reentrenamiento {plan.nombre}", short_text(plan, results, errors), results)
    return 0 if results else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        traceback.print_exc()
        if "--enviar" in sys.argv:
            try:
                notify("Examen de reentrenamiento: falló", f"⚠️ El examen de reentrenamiento falló: {e}")
            except Exception:
                pass
        sys.exit(1)
