"""
main.py — Aplicación FastAPI principal

Startup:
  uvicorn src.api.main:app --host 0.0.0.0 --port 8000 --reload

Endpoints:
  POST /chat                              → conversación con el agente (SSE o JSON)
  GET  /health                            → estado de servicios
  GET  /metrics                           → estadísticas de uso
  GET  /metrics/conversations/{session}   → historial de sesión
  POST /admin/reindex                     → reindexado de Qdrant
  POST /admin/backup                      → backup manual
  GET  /docs                              → Swagger UI (automático)
"""

import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# Cargar .env antes de importar módulos del proyecto
_root = Path(__file__).parent.parent.parent
load_dotenv(_root / ".env")

from src.observability.logging_setup import setup_logging
from src.observability.langsmith import setup_langsmith
from src.api.routes.chat import router as chat_router, get_graph
from src.api.routes.metrics import router as metrics_router

log = logging.getLogger(__name__)


# =============================================================================
# Lifespan — inicialización y cierre
# =============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Inicializa recursos al startup; los cierra al shutdown."""
    # Configurar logging estructurado y LangSmith
    setup_logging()
    setup_langsmith()
    log.info("Iniciando agente reclamos API...")

    # Pre-compilar el grafo LangGraph (carga modelo de embeddings, conecta Qdrant)
    try:
        get_graph()
        log.info("Grafo LangGraph compilado OK")
    except Exception as e:
        log.error(f"Error al compilar grafo: {e}", exc_info=True)
        # No abortamos — permitimos que la app levante y falle en runtime

    yield

    log.info("Cerrando agente reclamos API")


# =============================================================================
# App
# =============================================================================

app = FastAPI(
    title="Agente Reclamos Municipales",
    description=(
        "API para gestión de reclamos municipales con IA. "
        "Permite consultar, buscar y analizar reclamos usando lenguaje natural."
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# ── CORS ─────────────────────────────────────────────────────────────────────
_allowed_origins = os.getenv("CORS_ORIGINS", "*").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =============================================================================
# Middleware de logging de requests
# =============================================================================

@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.time()
    response = await call_next(request)
    latency_ms = int((time.time() - start) * 1000)
    log.info(
        f"{request.method} {request.url.path} → {response.status_code} [{latency_ms}ms]"
    )
    return response


# =============================================================================
# Manejo global de excepciones
# =============================================================================

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    log.error(f"Unhandled exception | {request.method} {request.url.path}: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"detail": "Error interno del servidor", "type": type(exc).__name__},
    )


# =============================================================================
# Routers
# =============================================================================

app.include_router(chat_router, tags=["Chat"])
app.include_router(metrics_router, tags=["Métricas y Admin"])


# =============================================================================
# Root
# =============================================================================

@app.get("/", include_in_schema=False)
def root():
    return {
        "service": "Agente Reclamos Municipales",
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/health",
    }
