"""
Compara las operaciones de antes y después de una fecha de corte (solo lectura: no cambia nada).

Sirve para ver si un cambio alteró lo que el sistema opera. Por defecto el corte es la llegada del
vigía de noticias globales (2026-12-29 07:40 UTC) y el período "antes" dura lo mismo que el "después",
para comparar tramos iguales.

    python scripts/comparar_periodos.py
    python scripts/comparar_periodos.py --corte "2026-12-29 22:40"     # otro corte, en UTC
    python scripts/comparar_periodos.py --dias 7                         # "antes" de 7 días

En Dokploy: terminal del contenedor de la aplicación (usa la BD de las variables de entorno).
"""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from shared.config import settings

DEFAULT_CUT = "2026-12-29 07:40"  # commit f782f87: alarmas de mercado y noticias de impacto alto

Q_SIGNALS = """
SELECT strategy_name, count(*) FROM signals
WHERE created_at >= %(a)s AND created_at < %(b)s AND direction IN ('buy','sell')
GROUP BY 1
"""
Q_ORDERS = """
SELECT coalesce(strategy_name, '?'),
       count(*)                                                     AS aprobadas,
       count(*) FILTER (WHERE opened_at IS NOT NULL)                AS llenadas,
       count(*) FILTER (WHERE status = 'cancelled')                 AS canceladas,
       count(*) FILTER (WHERE status = 'rejected')                  AS rechazadas_broker,
       count(*) FILTER (WHERE status = 'closed')                    AS cerradas,
       count(*) FILTER (WHERE status = 'closed' AND pnl > 0)        AS ganadoras,
       avg(r_multiple) FILTER (WHERE status = 'closed')             AS r_medio,
       coalesce(sum(pnl) FILTER (WHERE status = 'closed'), 0)       AS pnl
FROM orders
WHERE created_at >= %(a)s AND created_at < %(b)s
GROUP BY 1
"""
Q_REJECTS = """
SELECT coalesce(strategy_name, '?'), split_part(reason, ':', 1), count(*) FROM risk_events
WHERE type = 'signal_rejected' AND timestamp >= %(a)s AND timestamp < %(b)s
GROUP BY 1, 2 ORDER BY 3 DESC
"""

NAMES = {"practica_ob": "práctica OB", "ML_LightGBM": "modelo ML"}


def periods(cut: datetime, now: datetime, days=None):
    """(inicio_antes, corte, ahora): el "antes" dura lo mismo que el "después" salvo que se pidan días."""
    length = timedelta(days=days) if days else now - cut
    return cut - length, cut, now


def merge(signals, orders, rejects):
    """{estrategia: métricas} con lo que devuelven las tres consultas."""
    out = {}

    def row(name):
        return out.setdefault(name, {"señales": 0, "aprobadas": 0, "llenadas": 0, "canceladas": 0,
                                     "rechazadas_broker": 0, "cerradas": 0, "ganadoras": 0,
                                     "r_medio": None, "pnl": 0.0, "rechazos": {}})

    for name, n in signals:
        row(name)["señales"] = n
    for name, apr, fill, canc, rej, closed, wins, r_avg, pnl in orders:
        row(name).update(aprobadas=apr, llenadas=fill, canceladas=canc, rechazadas_broker=rej,
                         cerradas=closed, ganadoras=wins,
                         r_medio=float(r_avg) if r_avg is not None else None, pnl=float(pnl or 0))
    for name, reason, n in rejects:
        row(name)["rechazos"][reason.strip() or "?"] = n
    return out


def fmt_period(title: str, a: datetime, b: datetime, data: dict) -> str:
    lines = [f"── {title}: {a:%d/%m %H:%M} → {b:%d/%m %H:%M} UTC ({(b - a).total_seconds() / 3600:.0f} h)"]
    if not data:
        lines.append("   sin señales ni operaciones")
        return "\n".join(lines)
    for name in sorted(data):
        m = data[name]
        rech = sum(m["rechazos"].values())
        lines.append(f"   {NAMES.get(name, name)}: {m['señales']} señales · {m['aprobadas']} aprobadas · "
                     f"{rech} rechazadas por riesgo · {m['llenadas']} se activaron · {m['canceladas']} vencidas")
        if m["cerradas"]:
            win = 100 * m["ganadoras"] / m["cerradas"]
            r = f"{m['r_medio']:+.2f} R" if m["r_medio"] is not None else "-"
            lines.append(f"      cerradas {m['cerradas']} · ganadoras {m['ganadoras']} ({win:.0f} %) · "
                         f"R medio {r} · resultado {m['pnl']:+.2f} USD")
        for reason, n in list(m["rechazos"].items())[:3]:
            lines.append(f"      rechazo: {reason} ×{n}")
    return "\n".join(lines)


def main():
    import psycopg2

    parser = argparse.ArgumentParser(description="Antes y después de un cambio (solo lectura)")
    parser.add_argument("--corte", default=DEFAULT_CUT, help='fecha de corte en UTC, "AAAA-MM-DD HH:MM"')
    parser.add_argument("--dias", type=float, default=None, help="duración del período anterior")
    args = parser.parse_args()

    cut = datetime.strptime(args.corte, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    start, cut, now = periods(cut, datetime.now(timezone.utc), args.dias)
    result = []
    with psycopg2.connect(settings.postgres_dsn, connect_timeout=5) as conn, conn.cursor() as cur:
        for title, a, b in (("ANTES", start, cut), ("DESPUÉS", cut, now)):
            fetched = []
            for q in (Q_SIGNALS, Q_ORDERS, Q_REJECTS):
                cur.execute(q, {"a": a, "b": b})
                fetched.append(cur.fetchall())
            result.append(fmt_period(title, a, b, merge(*fetched)))
    print("\n\n".join(result))
    print("\nOjo: con pocas operaciones la diferencia suele ser el mercado (festivos, noticias), no el código.")


if __name__ == "__main__":
    main()
