import importlib.util
import os
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("comparar_periodos", os.path.join(ROOT, "scripts", "comparar_periodos.py"))
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)

UTC = timezone.utc


def test_periodos_iguales_por_defecto():
    cut = datetime(2026, 12, 29, 7, 40, tzinfo=UTC)
    now = cut + timedelta(hours=20)
    a, c, b = cp.periods(cut, now)
    assert c - a == b - c == timedelta(hours=20)
    a, _, _ = cp.periods(cut, now, days=7)
    assert cut - a == timedelta(days=7)


def test_resumen_por_estrategia():
    data = cp.merge(
        [("practica_ob", 4), ("ML_LightGBM", 2)],
        [("practica_ob", 3, 2, 1, 0, 2, 1, 0.5, 12.5)],
        [("practica_ob", "Ya hay una posición activa", 1)],
    )
    ob = data["practica_ob"]
    assert (ob["señales"], ob["aprobadas"], ob["cerradas"], ob["ganadoras"]) == (4, 3, 2, 1)
    assert data["ML_LightGBM"]["aprobadas"] == 0
    txt = cp.fmt_period("ANTES", datetime(2026, 12, 28, tzinfo=UTC), datetime(2026, 12, 29, tzinfo=UTC), data)
    assert "práctica OB: 4 señales · 3 aprobadas · 1 rechazadas por riesgo" in txt
    assert "ganadoras 1 (50 %) · R medio +0.50 R · resultado +12.50 USD" in txt
    assert "rechazo: Ya hay una posición activa ×1" in txt
    assert "modelo ML: 2 señales" in txt


def test_periodo_vacio():
    txt = cp.fmt_period("DESPUÉS", datetime(2026, 12, 29, tzinfo=UTC), datetime(2026, 12, 30, tzinfo=UTC), {})
    assert "sin señales ni operaciones" in txt
