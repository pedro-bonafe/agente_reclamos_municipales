"""
alerts.py — Sistema de alertas basado en métricas

Monitorea logs/metrics.log en tiempo real (o en ventanas) y genera alertas cuando:
  - Error rate > 5% en ventana de 10 minutos
  - Latencia P95 > 10 segundos en ventana de 10 minutos
  - Qdrant no responde

Uso:
  from src.observability.alerts import AlertMonitor
  monitor = AlertMonitor()
  monitor.check()   # llamar periódicamente (e.g., desde check_health.py)
"""

import json
import logging
import os
import sqlite3
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

log = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).parent.parent.parent

# Umbrales configurables
ERROR_RATE_THRESHOLD = float(os.getenv("ALERT_ERROR_RATE", "0.05"))   # 5%
LATENCY_P95_THRESHOLD_MS = int(os.getenv("ALERT_LATENCY_P95_MS", "10000"))  # 10s
WINDOW_MINUTES = int(os.getenv("ALERT_WINDOW_MINUTES", "10"))


# =============================================================================
# Alertas
# =============================================================================

class Alert:
    def __init__(self, level: str, title: str, detail: str):
        self.level = level    # "WARNING" | "CRITICAL"
        self.title = title
        self.detail = detail
        self.timestamp = datetime.now(timezone.utc).isoformat()

    def __str__(self):
        return f"[{self.level}] {self.title}: {self.detail}"

    def to_dict(self):
        return {
            "timestamp": self.timestamp,
            "level": self.level,
            "title": self.title,
            "detail": self.detail,
        }


# =============================================================================
# Monitor
# =============================================================================

class AlertMonitor:
    """
    Comprueba métricas de la base de datos y genera alertas.
    Las alertas se escriben en el logger raíz con nivel CRITICAL/WARNING.
    """

    def __init__(self, db_path: str = None):
        self._db_path = db_path or os.getenv(
            "DB_PATH", str(ROOT_DIR / "data" / "reclamos.db")
        )

    def check(self) -> List[Alert]:
        """Ejecuta todos los checks y retorna lista de alertas activas."""
        alerts: List[Alert] = []
        alerts.extend(self._check_error_rate())
        alerts.extend(self._check_latency_p95())
        alerts.extend(self._check_qdrant())

        for alert in alerts:
            log.log(
                logging.CRITICAL if alert.level == "CRITICAL" else logging.WARNING,
                str(alert),
            )

        return alerts

    # ── Checks ───────────────────────────────────────────────────────────────

    def _check_error_rate(self) -> List[Alert]:
        """Alerta si error_rate > umbral en ventana de WINDOW_MINUTES."""
        try:
            since = (
                datetime.now(timezone.utc) - timedelta(minutes=WINDOW_MINUTES)
            ).strftime("%Y-%m-%d %H:%M:%S")

            conn = sqlite3.connect(self._db_path)
            row = conn.execute(
                """SELECT COUNT(*) as total,
                          SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) as errors
                   FROM usage_metrics
                   WHERE timestamp >= ?""",
                (since,),
            ).fetchone()
            conn.close()

            total, errors = row[0], row[1] or 0
            if total < 5:
                return []   # No suficiente muestra

            rate = errors / total
            if rate > ERROR_RATE_THRESHOLD:
                return [Alert(
                    level="CRITICAL",
                    title="Alta tasa de errores",
                    detail=(
                        f"Error rate={rate:.1%} (umbral={ERROR_RATE_THRESHOLD:.1%}) "
                        f"en últimos {WINDOW_MINUTES}min. "
                        f"Errores={errors}/{total}"
                    ),
                )]
        except Exception as e:
            log.warning(f"No se pudo verificar error rate: {e}")

        return []

    def _check_latency_p95(self) -> List[Alert]:
        """Alerta si P95 de latencia > umbral en ventana de WINDOW_MINUTES."""
        try:
            since = (
                datetime.now(timezone.utc) - timedelta(minutes=WINDOW_MINUTES)
            ).strftime("%Y-%m-%d %H:%M:%S")

            conn = sqlite3.connect(self._db_path)
            latencies = [
                row[0] for row in conn.execute(
                    """SELECT latency_ms FROM usage_metrics
                       WHERE timestamp >= ? AND latency_ms IS NOT NULL
                       ORDER BY latency_ms""",
                    (since,),
                ).fetchall()
            ]
            conn.close()

            if len(latencies) < 5:
                return []

            idx_p95 = int(len(latencies) * 0.95)
            p95 = latencies[min(idx_p95, len(latencies) - 1)]

            if p95 > LATENCY_P95_THRESHOLD_MS:
                return [Alert(
                    level="WARNING",
                    title="Alta latencia P95",
                    detail=(
                        f"P95={p95}ms (umbral={LATENCY_P95_THRESHOLD_MS}ms) "
                        f"en últimos {WINDOW_MINUTES}min. "
                        f"n={len(latencies)}"
                    ),
                )]
        except Exception as e:
            log.warning(f"No se pudo verificar latencia P95: {e}")

        return []

    def _check_qdrant(self) -> List[Alert]:
        """Alerta si Qdrant no responde."""
        qdrant_url = os.getenv("QDRANT_URL", "http://localhost:6333")
        try:
            with urllib.request.urlopen(f"{qdrant_url}/healthz", timeout=5):
                pass
        except Exception as e:
            return [Alert(
                level="CRITICAL",
                title="Qdrant no disponible",
                detail=f"No se pudo conectar a {qdrant_url}: {e}",
            )]
        return []

    def summary(self) -> dict:
        """Resumen de estado para el endpoint /health."""
        alerts = self.check()
        return {
            "alerts": len(alerts),
            "critical": sum(1 for a in alerts if a.level == "CRITICAL"),
            "warnings": sum(1 for a in alerts if a.level == "WARNING"),
            "details": [a.to_dict() for a in alerts],
        }
