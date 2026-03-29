"""
metrics.py — Endpoints de métricas, salud y administración

GET  /health                             → estado de servicios
GET  /metrics                            → estadísticas de uso
GET  /metrics/conversations/{session_id} → historial de conversación
POST /admin/reindex                      → trigger reindexado
POST /admin/backup                       → trigger backup manual
"""

import logging
import os
import sqlite3
import time
import urllib.request
from pathlib import Path
from typing import List

from fastapi import APIRouter, HTTPException

from src.api.models import (
    BackupResponse,
    ConversationHistoryResponse,
    ConversationMessage,
    HealthResponse,
    HealthServiceStatus,
    MetricsResponse,
    ReindexRequest,
    ReindexResponse,
)
from src.database.faq_cache import get_faq_cache

log = logging.getLogger(__name__)
router = APIRouter()

ROOT_DIR = Path(__file__).parent.parent.parent.parent


def _db_path() -> str:
    return os.getenv("DB_PATH", str(ROOT_DIR / "data" / "reclamos.db"))


# =============================================================================
# /health
# =============================================================================

@router.get("/health", response_model=HealthResponse)
def health():
    """
    Verifica el estado de los servicios dependientes:
    - SQLite (base de datos de reclamos)
    - Qdrant (vector store)
    - LLM (HuggingFace endpoint — se omite si no está configurado)
    """
    services = {}

    # ── SQLite ───────────────────────────────────────────────────────────────
    try:
        conn = sqlite3.connect(_db_path())
        count = conn.execute("SELECT COUNT(*) FROM reclamos").fetchone()[0]
        conn.close()
        services["sqlite"] = HealthServiceStatus(status="ok", detail=f"{count} reclamos")
    except Exception as e:
        services["sqlite"] = HealthServiceStatus(status="error", detail=str(e))

    # ── Qdrant ───────────────────────────────────────────────────────────────
    qdrant_url = os.getenv("QDRANT_URL", "http://localhost:6333")
    try:
        with urllib.request.urlopen(f"{qdrant_url}/healthz", timeout=3) as resp:
            services["qdrant"] = HealthServiceStatus(
                status="ok", detail=resp.read().decode().strip()
            )
    except Exception as e:
        services["qdrant"] = HealthServiceStatus(status="error", detail=str(e))

    # ── FAQ Cache ─────────────────────────────────────────────────────────────
    try:
        cache = get_faq_cache()
        stats = cache.stats()
        services["faq_cache"] = HealthServiceStatus(
            status="ok",
            detail=f"backend={stats['backend']} entries={stats['entries']}",
        )
    except Exception as e:
        services["faq_cache"] = HealthServiceStatus(status="error", detail=str(e))

    overall = "ok" if all(s.status == "ok" for s in services.values()) else "degraded"
    return HealthResponse(status=overall, services=services)


# =============================================================================
# /metrics
# =============================================================================

@router.get("/metrics", response_model=MetricsResponse)
def metrics():
    """Estadísticas de uso del sistema: queries, latencia, cache hit rate, herramientas."""
    try:
        conn = sqlite3.connect(_db_path())
        conn.row_factory = sqlite3.Row

        # usage_metrics: timestamp, session_id, latency_ms, tool_used, faq_hit, error
        rows = conn.execute(
            "SELECT * FROM usage_metrics ORDER BY timestamp DESC LIMIT 10000"
        ).fetchall()
        conn.close()

        total = len(rows)
        if total == 0:
            return MetricsResponse(
                total_queries=0,
                faq_hits=0,
                faq_hit_rate=0.0,
                avg_latency_ms=0.0,
                p95_latency_ms=0.0,
                errors=0,
                error_rate=0.0,
                tools_used={},
                faq_cache=get_faq_cache().stats(),
            )

        faq_hits = sum(1 for r in rows if r["faq_hit"])
        errors = sum(1 for r in rows if r["error"])
        latencies = sorted([r["latency_ms"] for r in rows if r["latency_ms"]])
        avg_lat = sum(latencies) / len(latencies) if latencies else 0.0
        p95_lat = latencies[int(len(latencies) * 0.95)] if latencies else 0.0

        tools_used: dict = {}
        for r in rows:
            if r["tool_used"]:
                tools_used[r["tool_used"]] = tools_used.get(r["tool_used"], 0) + 1

        return MetricsResponse(
            total_queries=total,
            faq_hits=faq_hits,
            faq_hit_rate=round(faq_hits / total, 4) if total else 0.0,
            avg_latency_ms=round(avg_lat, 1),
            p95_latency_ms=round(p95_lat, 1),
            errors=errors,
            error_rate=round(errors / total, 4) if total else 0.0,
            tools_used=tools_used,
            faq_cache=get_faq_cache().stats(),
        )
    except Exception as e:
        log.error(f"Error en /metrics: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


# =============================================================================
# /metrics/conversations/{session_id}
# =============================================================================

@router.get("/metrics/conversations/{session_id}", response_model=ConversationHistoryResponse)
def conversation_history(session_id: str):
    """Historial de conversación de una sesión (desde disco)."""
    import re
    if not re.match(r"^[a-zA-Z0-9_-]{1,64}$", session_id):
        raise HTTPException(status_code=400, detail="session_id inválido")

    from src.agent.memory import get_memory
    memory = get_memory()
    msgs = memory.to_langchain_messages(session_id, window=200)

    messages: List[ConversationMessage] = []
    for m in msgs:
        messages.append(ConversationMessage(
            role=m["role"],
            content=m["content"],
            timestamp=m.get("timestamp", ""),
        ))

    return ConversationHistoryResponse(
        session_id=session_id,
        messages=messages,
        total=len(messages),
    )


# =============================================================================
# /admin/reindex
# =============================================================================

@router.post("/admin/reindex", response_model=ReindexResponse)
def admin_reindex(request: ReindexRequest = None):
    """
    Trigger reindexado de reclamos en Qdrant.
    - `full=true`: recrea la colección (más lento, borra todo)
    - `full=false` (default): indexa solo nuevos registros desde el último run
    - `dry_run=true`: solo cuenta sin indexar
    """
    if request is None:
        request = ReindexRequest()

    import subprocess
    import sys

    start_ms = int(time.time() * 1000)

    cmd = [sys.executable, str(ROOT_DIR / "scripts" / "reindex.py")]
    if request.full:
        cmd.append("--full")
    if request.dry_run:
        cmd.append("--dry-run")

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(ROOT_DIR),
        )
        duration_ms = int(time.time() * 1000) - start_ms

        if result.returncode != 0:
            log.error(f"reindex.py failed: {result.stderr}")
            raise HTTPException(
                status_code=500,
                detail=f"Reindexado fallido: {result.stderr[:500]}",
            )

        # Parsear línea "Indexados: N documentos" del output
        indexed = 0
        for line in result.stdout.splitlines():
            if "indexados" in line.lower() or "indexed" in line.lower():
                import re
                m = re.search(r"(\d+)", line)
                if m:
                    indexed = int(m.group(1))
                    break

        return ReindexResponse(
            status="ok" if not request.dry_run else "dry_run",
            indexed=indexed,
            duration_ms=duration_ms,
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="Reindexado excedió timeout de 120s")
    except HTTPException:
        raise
    except Exception as e:
        log.error(f"Error en /admin/reindex: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


# =============================================================================
# /admin/backup
# =============================================================================

@router.post("/admin/backup", response_model=BackupResponse)
def admin_backup():
    """Trigger backup manual de Qdrant (snapshot)."""
    import subprocess
    import sys

    try:
        result = subprocess.run(
            [sys.executable, str(ROOT_DIR / "scripts" / "backup.py")],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(ROOT_DIR),
        )

        if result.returncode != 0:
            log.error(f"backup.py failed: {result.stderr}")
            return BackupResponse(
                status="error",
                detail=result.stderr[:500] or "Error desconocido",
            )

        # Parsear nombre del snapshot del output
        snapshot_name = None
        for line in result.stdout.splitlines():
            if "snapshot" in line.lower() and ("created" in line.lower() or "creado" in line.lower()):
                parts = line.split()
                if parts:
                    snapshot_name = parts[-1]
                break

        return BackupResponse(status="ok", snapshot_name=snapshot_name)
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="Backup excedió timeout de 120s")
    except Exception as e:
        log.error(f"Error en /admin/backup: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
