"""
logging_setup.py — Logging estructurado JSON para el agente

Dos archivos de log con rotación diaria:
  logs/agent.log   — eventos de funcionamiento (conversaciones, tools, errores)
  logs/metrics.log — métricas de performance por request

Uso:
  from src.observability.logging_setup import setup_logging, log_agent_event, log_metrics_event
  setup_logging()   # llamar una vez al startup

  log_agent_event(session_id="abc", user_message="...", tool_used="buscar_reclamos_pro", ...)
  log_metrics_event(session_id="abc", latency_ms=1200, faq_hit=False, ...)
"""

import json
import logging
import logging.handlers
import os
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

ROOT_DIR = Path(__file__).parent.parent.parent
LOGS_DIR = ROOT_DIR / os.getenv("LOG_PATH", "logs")


# =============================================================================
# JSON Formatter
# =============================================================================

class JSONFormatter(logging.Formatter):
    """Formatter que emite cada log como una línea JSON."""

    def __init__(self, extra_fields: Dict[str, Any] = None):
        super().__init__()
        self._extra = extra_fields or {}

    def format(self, record: logging.LogRecord) -> str:
        log_dict: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        log_dict.update(self._extra)

        # Campos estructurados pasados como extra={}
        for key in ("session_id", "user_message", "rewritten_query", "tool_used",
                    "search_type", "response_preview", "faq_hit", "faq_similarity",
                    "latency_ms", "tokens_input", "tokens_output", "total_tokens",
                    "model", "qdrant_ms", "sql_ms", "llm_ms", "ciudad_id",
                    "error", "status_code", "path", "method"):
            if hasattr(record, key):
                log_dict[key] = getattr(record, key)

        # Excepciones
        if record.exc_info:
            log_dict["traceback"] = self.formatException(record.exc_info)

        return json.dumps(log_dict, ensure_ascii=False, default=str)


# =============================================================================
# Setup
# =============================================================================

_setup_done = False

_agent_logger: Optional[logging.Logger] = None
_metrics_logger: Optional[logging.Logger] = None


def setup_logging(level: str = None):
    """
    Configura los dos loggers estructurados.
    Seguro para llamar múltiples veces (idempotente).
    """
    global _setup_done, _agent_logger, _metrics_logger
    if _setup_done:
        return

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_level = level or os.getenv("LOG_LEVEL", "INFO").upper()

    # ── Logger raíz: nivel WARNING para silenciar librerías ──────────────────
    root = logging.getLogger()
    root.setLevel(logging.WARNING)

    # ── Console handler (para desarrollo) ────────────────────────────────────
    console = logging.StreamHandler()
    console.setLevel(getattr(logging, log_level, logging.INFO))
    console.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    ))
    root.addHandler(console)

    # ── agent.log ─────────────────────────────────────────────────────────────
    _agent_logger = logging.getLogger("agent_events")
    _agent_logger.setLevel(logging.DEBUG)
    _agent_logger.propagate = False

    agent_handler = logging.handlers.TimedRotatingFileHandler(
        LOGS_DIR / "agent.log",
        when="midnight",
        backupCount=30,
        encoding="utf-8",
    )
    agent_handler.setFormatter(JSONFormatter())
    _agent_logger.addHandler(agent_handler)
    # Reflejo en consola también
    _agent_logger.addHandler(console)

    # ── metrics.log ───────────────────────────────────────────────────────────
    _metrics_logger = logging.getLogger("metrics_events")
    _metrics_logger.setLevel(logging.DEBUG)
    _metrics_logger.propagate = False

    metrics_handler = logging.handlers.TimedRotatingFileHandler(
        LOGS_DIR / "metrics.log",
        when="midnight",
        backupCount=30,
        encoding="utf-8",
    )
    metrics_handler.setFormatter(JSONFormatter())
    _metrics_logger.addHandler(metrics_handler)

    # Proyecto: nivel configurable
    for pkg in ("src", "langchain", "langgraph", "httpx"):
        logging.getLogger(pkg).setLevel(getattr(logging, log_level, logging.INFO))

    _setup_done = True


def _get_agent_logger() -> logging.Logger:
    if _agent_logger is None:
        setup_logging()
    return _agent_logger


def _get_metrics_logger() -> logging.Logger:
    if _metrics_logger is None:
        setup_logging()
    return _metrics_logger


# =============================================================================
# Helpers de logging
# =============================================================================

def log_agent_event(
    session_id: str,
    user_message: str,
    response_preview: str = "",
    tool_used: Optional[str] = None,
    search_type: Optional[str] = None,
    rewritten_query: Optional[str] = None,
    faq_hit: bool = False,
    faq_similarity: Optional[float] = None,
    error: Optional[str] = None,
    ciudad_id: str = "default",
    level: str = "INFO",
):
    """Registra un evento de conversación en agent.log."""
    logger = _get_agent_logger()
    extra = {
        "session_id": session_id,
        "user_message": user_message[:200] if user_message else "",
        "response_preview": response_preview[:200] if response_preview else "",
        "tool_used": tool_used,
        "search_type": search_type,
        "rewritten_query": rewritten_query[:200] if rewritten_query else None,
        "faq_hit": faq_hit,
        "faq_similarity": round(faq_similarity, 4) if faq_similarity is not None else None,
        "error": error,
        "ciudad_id": ciudad_id,
    }
    msg = f"session={session_id} faq_hit={faq_hit} tool={tool_used}"
    logger.log(getattr(logging, level.upper(), logging.INFO), msg, extra=extra)


def log_metrics_event(
    session_id: str,
    latency_ms: int,
    faq_hit: bool = False,
    tool_used: Optional[str] = None,
    tokens_input: int = 0,
    tokens_output: int = 0,
    qdrant_ms: Optional[int] = None,
    sql_ms: Optional[int] = None,
    llm_ms: Optional[int] = None,
    error: Optional[str] = None,
    ciudad_id: str = "default",
):
    """Registra métricas de performance en metrics.log y en SQLite usage_metrics."""
    model = os.getenv("LLM_MODEL", "unknown")
    logger = _get_metrics_logger()
    extra = {
        "session_id": session_id,
        "latency_ms": latency_ms,
        "faq_hit": faq_hit,
        "tool_used": tool_used,
        "tokens_input": tokens_input,
        "tokens_output": tokens_output,
        "total_tokens": tokens_input + tokens_output,
        "model": model,
        "qdrant_ms": qdrant_ms,
        "sql_ms": sql_ms,
        "llm_ms": llm_ms,
        "error": error,
        "ciudad_id": ciudad_id,
    }
    msg = f"session={session_id} latency={latency_ms}ms tool={tool_used} faq_hit={faq_hit}"
    logger.info(msg, extra=extra)

    # Persistir también en SQLite para /metrics endpoint
    _persist_usage_metrics(
        session_id=session_id,
        latency_ms=latency_ms,
        tool_used=tool_used,
        faq_hit=faq_hit,
        tokens_input=tokens_input,
        tokens_output=tokens_output,
        model=model,
        qdrant_ms=qdrant_ms,
        sql_ms=sql_ms,
        llm_ms=llm_ms,
        error=error,
        ciudad_id=ciudad_id,
    )


def _persist_usage_metrics(**kwargs):
    """Inserta una fila en usage_metrics (SQLite). Falla silenciosamente."""
    import sqlite3
    db_path = os.getenv("DB_PATH", str(ROOT_DIR / "data" / "reclamos.db"))
    try:
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO usage_metrics
               (session_id, tool_used, latency_ms, tokens_input, tokens_output,
                total_tokens, model, faq_hit, qdrant_ms, sql_ms, llm_ms, error, ciudad_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                kwargs.get("session_id"),
                kwargs.get("tool_used"),
                kwargs.get("latency_ms"),
                kwargs.get("tokens_input", 0),
                kwargs.get("tokens_output", 0),
                kwargs.get("tokens_input", 0) + kwargs.get("tokens_output", 0),
                kwargs.get("model"),
                1 if kwargs.get("faq_hit") else 0,
                kwargs.get("qdrant_ms"),
                kwargs.get("sql_ms"),
                kwargs.get("llm_ms"),
                kwargs.get("error"),
                kwargs.get("ciudad_id", "default"),
            ),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logging.getLogger(__name__).warning(f"No se pudo persistir usage_metrics: {e}")
