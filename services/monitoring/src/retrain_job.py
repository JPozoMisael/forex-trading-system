"""
Lanza el examen de reentrenamiento (scripts/examen_reentrenamiento.py) una vez por trimestre,
cuando pasan `reentrenamiento.dias_espera` días del fin del trimestre (config.yaml).

Corre en un PROCESO APARTE: entrenar dos modelos por instrumento tarda minutos y el monitoring
no puede dejar de vigilar ni de avisar mientras tanto. Solo medición: no toca el modelo en vivo.
"""
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from typing import Callable, Optional

from shared.config import load_trading_config, settings
from shared.logger import get_logger
from shared.retrain_calendar import is_ready, last_complete_quarter

log = get_logger(__name__)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
SCRIPT = os.path.join(ROOT, "scripts", "examen_reentrenamiento.py")


def due_exam(now: datetime, last_done: Optional[str], dias_espera: float) -> Optional[str]:
    """Nombre del trimestre que toca examinar ahora, o None."""
    plan = last_complete_quarter(now)
    if plan.nombre == last_done or not is_ready(plan, now, dias_espera):
        return None
    return plan.nombre


def _launch(nombre: str) -> subprocess.Popen:
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONPATH=ROOT)
    proc = subprocess.Popen([sys.executable, "-u", SCRIPT, "--trimestre", nombre, "--enviar"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace")

    def forward():
        for line in proc.stdout:
            log.info(f"examen | {line.rstrip()}")
        log.info(f"🎓 Examen de reentrenamiento {nombre} terminó con código {proc.wait()}")

    threading.Thread(target=forward, daemon=True).start()
    return proc


def maybe_start_retrain_exam(bus, now: Optional[datetime] = None,
                             launch: Callable[[str], object] = _launch) -> Optional[str]:
    """Lanza el examen si toca. Se marca ANTES de lanzar: un fallo no se repite cada minuto."""
    now = now or datetime.now(timezone.utc)
    state = bus.get_json(settings.key_retrain_exam_done) or {}
    last = state.get("trimestre") if isinstance(state, dict) else None
    sec = load_trading_config().get("reentrenamiento") or {}
    nombre = due_exam(now, last, float(sec.get("dias_espera", 4)))
    if nombre is None:
        return None
    bus.set_json(settings.key_retrain_exam_done, {"trimestre": nombre, "lanzado": now.isoformat()})
    log.info(f"🎓 Lanzando el examen de reentrenamiento {nombre} (solo medición, en un proceso aparte)...")
    launch(nombre)
    return nombre
