"""
Balance semanal de señales: ¿lo que prometió el backtest se cumple en vivo?

Una vez por semana (WEEKLY_BALANCE_DAY / WEEKLY_BALANCE_TIME, hora local) manda por
Telegram y correo, con todas las operaciones cerradas desde el inicio (las de prueba
no cuentan):
  - modelo y práctica por separado: operaciones, % de aciertos, R promedio y R total,
    y lo de los últimos 7 días;
  - si las de mayor probabilidad rinden más que las de menor (¿el modelo distingue?);
  - R promedio por instrumento frente al de la prueba final del backtest;
  - hasta qué TP llegan las operaciones y cuánto rendiría cerrar en cada uno (shared/targets.py);
  - si la práctica OB rinde más cuando el impulso dejó un hueco (FVG);
  - qué habría pasado con las señales rechazadas por el cupo (shadow.py);
  - el atraso de los datos de la semana (shared/data_lag.py).

Todo en R (resultado / riesgo): +1.5 = llegó al objetivo, -1 = tocó el stop. Con
pocas operaciones se dice explícitamente que no alcanza para concluir.

    python services/monitoring/src/weekly_balance.py            # muestra el balance
    python services/monitoring/src/weekly_balance.py --enviar   # y lo envía
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

from shared.config import settings
from shared.logger import get_logger
from shared.models import OB_PRACTICE_STRATEGY, PRACTICE_STRATEGY, TEST_STRATEGY
from shared.timefmt import fmt_fecha, to_local

log = get_logger(__name__)

MIN_TENDENCIA = 30    # desde aquí se empieza a ver tendencia
MIN_CONCLUSION = 100  # desde aquí ya se puede concluir
MIN_POR_MITAD = 15    # operaciones por grupo para comparar probabilidad alta vs. baja

QUERY = ("SELECT pair, strategy_name, direction, r_multiple, metadata, closed_at FROM orders "
         "WHERE status = 'closed' AND strategy_name IS DISTINCT FROM %s ORDER BY closed_at")
# Con lo que tenía a favor y en contra al entrar (signal_context, desde el esquema v5)
QUERY_FLAGS = ("SELECT o.pair, o.strategy_name, o.direction, o.r_multiple, o.metadata, o.closed_at, sc.flags "
               "FROM orders o LEFT JOIN signal_context sc ON sc.pair = o.pair "
               "AND sc.strategy_name = COALESCE(o.strategy_name, '') "
               "AND sc.signal_ts = (o.metadata->'signal'->>'timestamp')::timestamptz "
               "WHERE o.status = 'closed' AND o.strategy_name IS DISTINCT FROM %s ORDER BY o.closed_at")
QUERY_TP = ("SELECT pair, strategy_name, entry_price, stop_loss, take_profit, opened_at, r_multiple, "
            "metadata->'signal'->>'order_type' AS order_type FROM orders WHERE status = 'closed' "
            "AND strategy_name IS DISTINCT FROM %s AND opened_at IS NOT NULL ORDER BY closed_at")
QUERY_OB = ("SELECT pair, direction, r_multiple, metadata->'signal'->'metadata'->'ob' AS ob FROM orders "
            "WHERE status = 'closed' AND strategy_name = %s AND r_multiple IS NOT NULL ORDER BY closed_at")
TP_MAX_BARS = 240  # velas que se sigue cada operación después de abrir (10 días de mercado en H1)
MIN_GAP = 30    # operaciones de la práctica OB con y sin hueco para comparar
MIN_FLAGS = 20  # operaciones con análisis guardado para empezar a comparar


def _confidence(meta: Any) -> Optional[float]:
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            return None
    try:
        return float(meta["signal"]["confidence"])
    except (TypeError, KeyError, ValueError):
        return None


TIPOS = {PRACTICE_STRATEGY: "práctica", OB_PRACTICE_STRATEGY: "práctica OB"}


def prepare(rows: pd.DataFrame) -> pd.DataFrame:
    """Operaciones con R conocido: columnas pair, tipo (modelo/práctica), r, prob, closed_at."""
    if rows.empty:
        return pd.DataFrame(columns=["pair", "tipo", "r", "prob", "closed_at", "buy", "flags"])
    df = pd.DataFrame({
        "pair": rows["pair"],
        "tipo": [TIPOS.get(s, "modelo") for s in rows["strategy_name"]],
        "r": pd.to_numeric(rows["r_multiple"], errors="coerce"),
        "prob": [_confidence(m) for m in rows.get("metadata", [None] * len(rows))],
        "closed_at": pd.to_datetime(rows["closed_at"], utc=True),
        "buy": [str(d).lower() == "buy" for d in rows["direction"]],
        "flags": [f if isinstance(f, dict) else None for f in (rows["flags"] if "flags" in rows else [None] * len(rows))],
    })
    return df.dropna(subset=["r"]).reset_index(drop=True)


def stats(df: pd.DataFrame) -> Dict[str, Any]:
    if df.empty:
        return {"n": 0}
    r = df["r"].astype(float)
    return {"n": len(r), "aciertos": float((r > 0).mean() * 100), "r_prom": float(r.mean()), "r_total": float(r.sum())}


def muestra(n: int) -> str:
    if n < MIN_TENDENCIA:
        return f"aún pocas para concluir (hacen falta {MIN_TENDENCIA})"
    if n < MIN_CONCLUSION:
        return f"ya se ve tendencia; conclusión desde {MIN_CONCLUSION}"
    return "suficientes para concluir"


def _line(nombre: str, s: Dict[str, Any]) -> str:
    if not s["n"]:
        return f"{nombre}: sin operaciones cerradas"
    return (f"{nombre}: {s['n']} operaciones · acierta {s['aciertos']:.0f} % · {s['r_prom']:+.2f} R por operación "
            f"(total {s['r_total']:+.1f} R)")


def confidence_check(df: pd.DataFrame) -> str:
    """¿Las de mayor probabilidad rinden más? Divide en dos mitades por la probabilidad con que se abrieron."""
    d = df[df["tipo"] != "práctica OB"].dropna(subset=["prob"])  # la práctica OB no tiene probabilidad propia
    if len(d) < 2 * MIN_POR_MITAD:
        return (f"¿Distingue las buenas de las malas? Aún no se sabe: hacen falta {2 * MIN_POR_MITAD} "
                f"operaciones con probabilidad registrada (hay {len(d)}).")
    corte = float(d["prob"].median())
    alta, baja = d[d["prob"] >= corte], d[d["prob"] < corte]
    if len(baja) < MIN_POR_MITAD or len(alta) < MIN_POR_MITAD:
        return "¿Distingue las buenas de las malas? Aún no se sabe: casi todas tienen la misma probabilidad."
    ra, rb = float(alta["r"].mean()), float(baja["r"].mean())
    veredicto = ("✅ sí: las de más probabilidad rinden más" if ra > rb
                 else "❌ no: las de más probabilidad no rinden más; su confianza aún no sirve")
    return (f"¿Distingue las buenas de las malas? Probabilidad ≥ {corte * 100:.0f} %: {ra:+.2f} R ({len(alta)}) · "
            f"menor: {rb:+.2f} R ({len(baja)}). {veredicto}.")


def lag_lines(lags: Dict[str, List[Dict[str, Any]]], now: datetime) -> List[str]:
    """Sección del atraso de los datos de la última semana, por par."""
    from charts import display_name
    from shared.data_lag import LATE_MINUTES, fmt_minutes, summarize

    out = ["Atraso de los datos (últimos 7 días, desde que cierra la vela hasta que llega al sistema):"]
    for pair, entries in lags.items():
        s = summarize(entries, now)
        if s is None:
            out.append(f"• {display_name(pair)}: sin mediciones")
            continue
        out.append(f"• {display_name(pair)}: normal {fmt_minutes(s['mediana'])} · 9 de cada 10 en menos de "
                   f"{fmt_minutes(s['p90'])} · peor {fmt_minutes(s['peor'])} · {s['tardias']} de {s['n']} velas "
                   f"con más de {LATE_MINUTES} min")
    return out


def _favor_trends(f: Dict[str, Any], buy: bool) -> bool:
    want = "alcista" if buy else "bajista"
    return f.get("tend_D") == want and f.get("tend_H4") == want


PATTERNS = [
    ("Order block a favor", lambda f, buy: bool(f.get("ob_favor"))),
    ("Barrido de liquidez a favor", lambda f, buy: bool(f.get("barrido_favor"))),
    ("Diario y 4 horas a favor", _favor_trends),
    ("Más cosas a favor que en contra", lambda f, buy: f.get("a_favor", 0) > f.get("en_contra", 0)),
]


def pattern_lines(df: pd.DataFrame) -> List[str]:
    """¿Rinden más las operaciones que tenían OB, barrido o tendencias a favor al entrar?"""
    d = df[df["flags"].notna()] if "flags" in df else df.iloc[0:0]
    out = ["¿Ayudan el order block y la liquidez? (análisis guardado al entrar, modelo y práctica juntas)"]
    if len(d) < MIN_FLAGS:
        return out + [f"Aún pocas: hay {len(d)} operaciones cerradas con análisis; se compara desde {MIN_FLAGS}."]
    for name, test in PATTERNS:
        mask = [bool(test(f, b)) for f, b in zip(d["flags"], d["buy"])]
        con, sin = d[mask], d[[not m for m in mask]]
        sc, ss = stats(con), stats(sin)
        txt_con = f"{sc['r_prom']:+.2f} R ({sc['n']})" if sc["n"] else "sin operaciones"
        txt_sin = f"{ss['r_prom']:+.2f} R ({ss['n']})" if ss["n"] else "sin operaciones"
        out.append(f"• {name}: con {txt_con} · sin {txt_sin}")
    out.append("Con menos de 30 en cada grupo la diferencia puede ser suerte.")
    return out


def tp_outcomes(orders: List[Dict[str, Any]], candles_after) -> List[Dict[str, Any]]:
    """Por operación: tipo, los R de sus 3 TP, cuántos tocó antes del stop y si tocó el stop."""
    from shared.targets import tp_levels, tp_reached

    out = []
    for o in orders:
        levels = tp_levels(o["entry_price"], o["stop_loss"], o["take_profit"])
        if not levels:
            continue
        fill = o["opened_at"] if o.get("order_type") == "limit" else None
        hit, stopped = tp_reached(candles_after(o), o["entry_price"], o["stop_loss"], o["take_profit"], fill)
        out.append({"tipo": TIPOS.get(o["strategy_name"], "modelo"), "rs": [r for _, r in levels], "tocados": hit,
                    "stop": stopped, "r": o.get("r_multiple")})
    return out


def tp_balance_lines(outcomes: List[Dict[str, Any]]) -> List[str]:
    """¿Cuántas tocan cada TP y cuánto rendiría cerrar TODO ahí? Lo que no tocó ni TP ni stop no cuenta."""
    out = ["¿Hasta qué TP llegan? (entre paréntesis, R por operación si se cerrara todo ahí)"]
    for tipo, nombre in (("modelo", "Modelo"), ("práctica", "Práctica"), ("práctica OB", "Práctica OB")):
        group = [x for x in outcomes if x["tipo"] == tipo]
        parts = []
        for k in range(3):
            rs = [x["rs"][k] if x["tocados"] > k else -1.0 for x in group if x["tocados"] > k or x["stop"]]
            if rs:
                parts.append(f"TP{k + 1} {sum(r > 0 for r in rs) / len(rs) * 100:.0f} % ({sum(rs) / len(rs):+.2f} R)")
        if parts:
            out.append(f"• {nombre} ({len(group)}): " + " · ".join(parts))
    if len(out) == 1:
        return out + ["Aún no hay operaciones cerradas para medirlo."]
    lost = [x for x in outcomes if x["r"] is not None and float(x["r"]) < 0]
    if lost:
        out.append(f"De {len(lost)} perdedoras, {sum(x['tocados'] >= 1 for x in lost)} habían tocado TP1 antes de devolverse.")
    out.append("TP2 es donde cierra el sistema. Con pocas operaciones, la diferencia entre TP puede ser suerte.")
    return out


def load_tp_outcomes() -> List[Dict[str, Any]]:
    import psycopg2
    from psycopg2.extras import RealDictCursor

    try:
        conn = psycopg2.connect(settings.postgres_dsn, connect_timeout=5)
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(QUERY_TP, (TEST_STRATEGY,))
                orders = cur.fetchall()

                def candles_after(o):
                    cur.execute("SELECT timestamp, high, low FROM candles WHERE pair = %s AND granularity = %s "
                                "AND timestamp >= %s ORDER BY timestamp LIMIT %s",
                                (o["pair"], settings.candle_granularity, o["opened_at"], TP_MAX_BARS))
                    return cur.fetchall()

                return tp_outcomes(orders, candles_after)
        finally:
            conn.close()
    except Exception:
        log.exception("No se pudo medir hasta qué TP llegan las operaciones")
        return []


def gap_outcomes(orders: List[Dict[str, Any]], candles_from) -> List[Dict[str, Any]]:
    """Por operación de la práctica OB: si el impulso dejó hueco y su R. Sin el dato no se incluye."""
    from shared.smc_core import impulse_gap

    out = []
    for o in orders:
        ob = o.get("ob") or {}
        if "impulso" not in ob:
            continue  # orden anterior a la medición
        gap = ob.get("fvg")
        if gap is None:  # al enviar la señal faltaba una vela: se completa con las velas guardadas
            bars = candles_from(o["pair"], ob["vela"], int(ob["impulso"]) + 2)
            gap = impulse_gap([c["high"] for c in bars], [c["low"] for c in bars],
                              str(o["direction"]).lower() == "buy", int(ob["impulso"]))
        if gap is not None:
            out.append({"fvg": bool(gap), "r": float(o["r_multiple"])})
    return out


def gap_lines(outcomes: List[Dict[str, Any]]) -> List[str]:
    """¿Rinden más los order blocks cuyo impulso dejó un hueco?"""
    out = ["¿Ayuda el hueco (FVG) en la práctica OB?"]
    if not outcomes:
        return out + ["Aún no hay operaciones cerradas con este dato."]
    groups = [(name, stats(pd.DataFrame([x for x in outcomes if x["fvg"] is flag])))
              for name, flag in (("Con hueco", True), ("Sin hueco", False))]
    out += ["• " + _line(name, s) for name, s in groups]
    if min(s["n"] for _, s in groups) < MIN_GAP:
        out.append(f"Aún pocas para comparar: hacen falta {MIN_GAP} en cada grupo.")
    return out


def load_gap_outcomes() -> List[Dict[str, Any]]:
    import psycopg2
    from psycopg2.extras import RealDictCursor

    try:
        conn = psycopg2.connect(settings.postgres_dsn, connect_timeout=5)
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(QUERY_OB, (OB_PRACTICE_STRATEGY,))
                orders = cur.fetchall()

                def candles_from(pair, start, n):
                    cur.execute("SELECT high, low FROM candles WHERE pair = %s AND granularity = %s "
                                "AND timestamp >= %s ORDER BY timestamp LIMIT %s",
                                (pair, settings.candle_granularity, start, n))
                    return cur.fetchall()

                return gap_outcomes(orders, candles_from)
        finally:
            conn.close()
    except Exception:
        log.exception("No se pudo medir el hueco (FVG) de la práctica OB")
        return []


def build_balance(rows: pd.DataFrame, now: datetime, refs: Optional[Dict[str, Dict[str, float]]] = None,
                  pairs: Optional[List[str]] = None, lags: Optional[Dict[str, List[Dict[str, Any]]]] = None,
                  tps: Optional[List[Dict[str, Any]]] = None,
                  gaps: Optional[List[Dict[str, Any]]] = None,
                  shadow: Optional[List[Dict[str, Any]]] = None) -> str:
    from charts import display_name

    df = prepare(rows)
    refs = refs or {}
    semana = df[df["closed_at"] >= pd.Timestamp(now - timedelta(days=7))]
    out = [f"📊 Balance de señales · {fmt_fecha(now)}",
           "Todas las operaciones cerradas desde el inicio, en R (+1.5 = objetivo, −1 = stop).", ""]
    for tipo, nombre in (("modelo", "Modelo"), ("práctica", "Práctica"), ("práctica OB", "Práctica OB (orden limitada)")):
        s = stats(df[df["tipo"] == tipo])
        out.append(_line(nombre, s))
        if s["n"]:
            out.append(f"   → {muestra(s['n'])}")
        w = stats(semana[semana["tipo"] == tipo])
        out.append(f"   Últimos 7 días: {w['n']} operaciones" + (f" · {w['r_prom']:+.2f} R por operación" if w["n"] else ""))
    out += ["", confidence_check(df), ""] + pattern_lines(df) + ["", "Por instrumento (el backtest es lo que prometía el modelo):"]
    for pair in pairs or sorted(set(df["pair"]) | set(refs)):
        parts = []
        for tipo, nombre in (("modelo", "modelo"), ("práctica", "práctica"), ("práctica OB", "práctica OB")):
            s = stats(df[(df["pair"] == pair) & (df["tipo"] == tipo)])
            parts.append(f"{nombre} {s['r_prom']:+.2f} R ({s['n']})" if s["n"] else f"{nombre} sin operaciones")
        ref = (refs.get(pair) or {}).get("expectativa_r")
        if ref is not None:
            parts.append(f"backtest {ref:+.2f} R")
        out.append(f"• {display_name(pair)}: " + " · ".join(parts))
    if tps is not None:
        out += [""] + tp_balance_lines(tps)
    if gaps is not None:
        out += [""] + gap_lines(gaps)
    if shadow is not None:
        from shadow import shadow_lines

        abiertas = {t: df[df["tipo"] == t]["r"].astype(float).tolist() for t in set(df["tipo"])}
        out += [""] + shadow_lines(shadow, abiertas)
    if lags:
        out += [""] + lag_lines(lags, now)
    out += ["", "Cómo leerlo: si el R por operación se mantiene positivo mientras crecen las operaciones, el sistema "
            "funciona; si se va hacia cero o negativo, no. El modelo no cambia con los resultados: esto mide si "
            "lo que aprendió del pasado se cumple en vivo."]
    return "\n".join(out)


def load_closed() -> pd.DataFrame:
    import psycopg2

    conn = psycopg2.connect(settings.postgres_dsn, connect_timeout=5)
    try:
        for query in (QUERY_FLAGS, QUERY):  # sin la tabla signal_context (esquema < v5): sin flags
            try:
                with conn.cursor() as cur:
                    cur.execute(query, (TEST_STRATEGY,))
                    cols = [c[0] for c in cur.description]
                    return pd.DataFrame(cur.fetchall(), columns=cols)
            except Exception as e:
                conn.rollback()
                if query is QUERY:
                    raise
                log.warning(f"Balance sin el análisis de entrada (signal_context): {e}")
    finally:
        conn.close()


def due_week(now: datetime, last_sent: Optional[str], day: int, time_local: str) -> Optional[str]:
    """La fecha local (AAAA-MM-DD) si hoy toca el balance, ya pasó su hora y no se envió; si no, None."""
    local = to_local(now)
    hh, mm = (int(x) for x in time_local.split(":"))
    if local.weekday() != day or (local.hour, local.minute) < (hh, mm):
        return None
    today = local.date().isoformat()
    return None if last_sent == today else today


def load_lags(bus, pairs: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    try:
        return {p: bus.list_json(f"{settings.key_data_lag_prefix}{p}") for p in pairs}
    except Exception:
        log.exception("No se pudo leer el atraso de los datos")
        return {}


def send_weekly_balance(email, telegram, now: Optional[datetime] = None, rows: Optional[pd.DataFrame] = None,
                        bus=None) -> str:
    from daily_report import backtest_refs

    now = now or datetime.now(timezone.utc)
    tps = load_tp_outcomes() if rows is None else None
    gaps = load_gap_outcomes() if rows is None else None
    if rows is None:
        from shadow import load_shadow

        shadow = load_shadow(now)
    else:
        shadow = None
    rows = load_closed() if rows is None else rows
    refs = backtest_refs()
    from shared.config import followed_pairs, load_trading_config

    pairs = followed_pairs(load_trading_config()) or None
    lags = load_lags(bus, pairs or settings.forex_pairs) if bus is not None else None
    text = build_balance(rows, now, refs, pairs, lags, tps, gaps, shadow)
    for label, send in (("Telegram", lambda: telegram.send_message(text, markdown=False)),
                        ("correo", lambda: email.send_message("📊 Balance semanal de señales", text))):
        try:
            send()
        except Exception:
            log.exception(f"No se pudo enviar el balance semanal por {label}")
    return text


def maybe_send_weekly_balance(bus, email, telegram, now: Optional[datetime] = None, send=None) -> Optional[str]:
    """Envía el balance si toca. Se marca ANTES de enviar: un fallo no se repite cada minuto."""
    now = now or datetime.now(timezone.utc)
    key = settings.key_weekly_balance_sent
    state = bus.get_json(key) or {}
    last = state.get("fecha") if isinstance(state, dict) else None
    day = due_week(now, last, settings.weekly_balance_day, settings.weekly_balance_time)
    if day is None:
        return None
    bus.set_json(key, {"fecha": day})
    log.info(f"📊 Enviando el balance semanal de señales ({day})...")
    (send or send_weekly_balance)(email, telegram, now, bus=bus)
    return day


def main():
    import argparse

    from shared.bus import EventBus

    parser = argparse.ArgumentParser(description="Balance de las señales cerradas (modelo y práctica)")
    parser.add_argument("--enviar", action="store_true", help="enviarlo ahora por Telegram y correo")
    args = parser.parse_args()
    if args.enviar:
        from email_alerts import EmailNotifier
        from telegram_alerts import TelegramNotifier

        print(send_weekly_balance(EmailNotifier(), TelegramNotifier(), bus=EventBus()))
    else:
        from daily_report import backtest_refs

        from shared.config import followed_pairs, load_trading_config

        pairs = followed_pairs(load_trading_config()) or settings.forex_pairs
        print(build_balance(load_closed(), datetime.now(timezone.utc), backtest_refs(), pairs,
                            load_lags(EventBus(), pairs), load_tp_outcomes(), load_gap_outcomes()))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
