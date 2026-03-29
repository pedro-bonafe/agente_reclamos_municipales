"""
langsmith.py — Tracing opcional con LangSmith

Si LANGSMITH_API_KEY está en .env y LANGSMITH_TRACING=true, activa el tracing.
Si no, todos los decoradores/helpers son no-ops sin errores.

Uso:
  from src.observability.langsmith import setup_langsmith, trace_fn
  setup_langsmith()   # una vez al startup

  @trace_fn("nombre-del-run")
  def mi_funcion(...): ...
"""

import functools
import logging
import os
from typing import Any, Callable, Optional

log = logging.getLogger(__name__)

_langsmith_enabled = False


def setup_langsmith() -> bool:
    """
    Configura LangSmith si las variables de entorno están presentes.
    Retorna True si el tracing fue activado, False si se usa en modo no-op.
    """
    global _langsmith_enabled

    api_key = os.getenv("LANGSMITH_API_KEY", "").strip()
    tracing = os.getenv("LANGSMITH_TRACING", "false").lower() == "true"
    project = os.getenv("LANGSMITH_PROJECT", "agente-reclamos")

    if not api_key or not tracing:
        log.info(
            "LangSmith desactivado "
            f"(LANGSMITH_API_KEY={'set' if api_key else 'missing'}, "
            f"LANGSMITH_TRACING={tracing})"
        )
        _langsmith_enabled = False
        return False

    try:
        # Configurar variables que LangChain detecta automáticamente
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGCHAIN_API_KEY"] = api_key
        os.environ["LANGCHAIN_PROJECT"] = project

        # Verificar que el paquete está disponible
        import langsmith  # noqa: F401

        _langsmith_enabled = True
        log.info(f"LangSmith activado | project={project}")
        return True

    except ImportError:
        log.warning(
            "LangSmith: paquete 'langsmith' no instalado. "
            "Instalar con: pip install langsmith"
        )
        _langsmith_enabled = False
        return False
    except Exception as e:
        log.warning(f"LangSmith: error al configurar: {e}")
        _langsmith_enabled = False
        return False


def is_enabled() -> bool:
    """Retorna True si LangSmith está activo."""
    return _langsmith_enabled


def trace_fn(run_name: str = None, tags: list = None):
    """
    Decorador para añadir tracing a una función.
    Es un no-op si LangSmith no está configurado.

    Uso:
        @trace_fn("buscar-reclamos")
        def mi_funcion(query: str) -> str: ...
    """
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            if not _langsmith_enabled:
                return func(*args, **kwargs)

            try:
                from langsmith import traceable
                traced = traceable(name=run_name or func.__name__, tags=tags or [])(func)
                return traced(*args, **kwargs)
            except Exception:
                # Si falla el tracing, ejecutar sin él
                return func(*args, **kwargs)

        @functools.wraps(func)
        async def async_wrapper(*args, **kwargs):
            if not _langsmith_enabled:
                return await func(*args, **kwargs)

            try:
                from langsmith import traceable
                traced = traceable(name=run_name or func.__name__, tags=tags or [])(func)
                return await traced(*args, **kwargs)
            except Exception:
                return await func(*args, **kwargs)

        import asyncio
        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        return wrapper

    return decorator


def log_feedback(
    run_id: str,
    key: str,
    score: float,
    comment: Optional[str] = None,
):
    """
    Registra feedback sobre un run en LangSmith.
    No-op si LangSmith no está activo.

    Args:
        run_id: ID del run de LangSmith
        key:    Métrica (e.g. "relevance", "tool_accuracy")
        score:  Valor entre 0.0 y 1.0
        comment: Comentario opcional
    """
    if not _langsmith_enabled:
        return
    try:
        from langsmith import Client
        client = Client()
        client.create_feedback(
            run_id=run_id,
            key=key,
            score=score,
            comment=comment,
        )
        log.debug(f"LangSmith feedback | run={run_id} key={key} score={score}")
    except Exception as e:
        log.warning(f"No se pudo registrar feedback en LangSmith: {e}")
