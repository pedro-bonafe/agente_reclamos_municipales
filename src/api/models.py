"""
models.py — Modelos Pydantic para la API REST
"""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


# =============================================================================
# Request Models
# =============================================================================

class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000, description="Mensaje del usuario")
    session_id: Optional[str] = Field(
        default=None,
        pattern=r"^[a-zA-Z0-9_-]{1,64}$",
        description="ID de sesión (se genera si no se provee)",
    )
    stream: bool = Field(default=True, description="Si True, responde en modo SSE streaming")


class ReindexRequest(BaseModel):
    full: bool = Field(default=False, description="Si True, recrea la colección completa")
    dry_run: bool = Field(default=False, description="Si True, solo cuenta sin indexar")


# =============================================================================
# Response Models
# =============================================================================

class ChatResponse(BaseModel):
    """Usado cuando stream=False."""
    response: str
    session_id: str
    tool_used: Optional[str] = None
    faq_hit: bool = False
    latency_ms: int


class HealthServiceStatus(BaseModel):
    status: str          # "ok" | "error" | "unknown"
    detail: Optional[str] = None


class HealthResponse(BaseModel):
    status: str          # "ok" | "degraded" | "error"
    services: Dict[str, HealthServiceStatus]
    version: str = "1.0.0"


class MetricsResponse(BaseModel):
    total_queries: int
    faq_hits: int
    faq_hit_rate: float
    avg_latency_ms: float
    p95_latency_ms: float
    errors: int
    error_rate: float
    tools_used: Dict[str, int]
    faq_cache: Dict[str, Any]


class ConversationMessage(BaseModel):
    role: str
    content: str
    timestamp: str


class ConversationHistoryResponse(BaseModel):
    session_id: str
    messages: List[ConversationMessage]
    total: int


class ReindexResponse(BaseModel):
    status: str
    indexed: int
    duration_ms: int


class BackupResponse(BaseModel):
    status: str
    snapshot_name: Optional[str] = None
    detail: Optional[str] = None
