"""
chat.py — Endpoints de conversación con el agente

POST /chat  → StreamingResponse (SSE) o ChatResponse (JSON)
"""

import json
import logging
import os
import time
import uuid
from typing import AsyncGenerator

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from src.api.models import ChatRequest, ChatResponse
from src.agent.agent import create_agent, build_initial_state, stream_agent_response
from src.agent.tools import get_all_tools
from src.observability.logging_setup import log_agent_event, log_metrics_event

log = logging.getLogger(__name__)
router = APIRouter()

# Singleton del grafo — se compila una sola vez al levantar la app
_graph = None


def get_graph():
    global _graph
    if _graph is None:
        tools = get_all_tools()
        _graph = create_agent(tools=tools, session_id="api")
    return _graph


# =============================================================================
# Helpers SSE
# =============================================================================

async def _sse_stream(message: str, session_id: str) -> AsyncGenerator[str, None]:
    """Generador SSE: wrapper sobre stream_agent_response del agente."""
    graph = get_graph()
    start_ms = int(time.time() * 1000)
    tool_used = None
    faq_hit = False
    response_preview = ""
    error_str = None

    try:
        async for event_json in stream_agent_response(graph, message, session_id):
            data = json.loads(event_json)
            if data.get("type") == "tool":
                tool_used = data.get("name")
            elif data.get("type") == "token":
                response_preview += data.get("content", "")
            elif data.get("type") == "done":
                meta = data.get("metadata", {})
                faq_hit = meta.get("faq_hit", False)
            yield f"data: {event_json}\n\n"
    except Exception as e:
        error_str = str(e)
        log.error(f"Error en SSE | session={session_id}: {e}", exc_info=True)
        error_event = json.dumps({"type": "error", "content": error_str})
        yield f"data: {error_event}\n\n"
    finally:
        latency_ms = int(time.time() * 1000) - start_ms
        log_agent_event(
            session_id=session_id,
            user_message=message,
            response_preview=response_preview[:200],
            tool_used=tool_used,
            faq_hit=faq_hit,
            error=error_str,
        )
        log_metrics_event(
            session_id=session_id,
            latency_ms=latency_ms,
            faq_hit=faq_hit,
            tool_used=tool_used,
            error=error_str,
        )


async def _collect_response(message: str, session_id: str) -> dict:
    """Invocación sin streaming — recolecta todos los tokens y devuelve un dict."""
    from src.agent.agent import build_initial_state
    from langchain_core.messages import AIMessage

    graph = get_graph()
    state = build_initial_state(message, session_id)
    start_ms = int(time.time() * 1000)

    result = await graph.ainvoke(state)

    latency_ms = int(time.time() * 1000) - start_ms

    # Extraer último mensaje del asistente
    ai_messages = [m for m in result["messages"] if isinstance(m, AIMessage) and m.content]
    response_text = ai_messages[-1].content if ai_messages else ""

    return {
        "response": response_text,
        "session_id": session_id,
        "tool_used": result.get("tool_used"),
        "faq_hit": result.get("faq_hit", False),
        "latency_ms": latency_ms,
    }


# =============================================================================
# Endpoints
# =============================================================================

@router.post("/chat")
async def chat(request: ChatRequest):
    """
    Chat con el agente municipal.

    - Si `stream=true` (default): devuelve Server-Sent Events.
      Formato de eventos:
        data: {"type": "token", "content": "..."}
        data: {"type": "tool", "name": "...", "input": {...}}
        data: {"type": "done", "metadata": {"latency_ms": ..., "session_id": "..."}}
        data: {"type": "error", "content": "..."}

    - Si `stream=false`: devuelve JSON con la respuesta completa.
    """
    session_id = request.session_id or str(uuid.uuid4())[:8]
    log.info(f"Chat request | session={session_id} | stream={request.stream} | msg='{request.message[:80]}'")

    if request.stream:
        return StreamingResponse(
            _sse_stream(request.message, session_id),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",   # Desactiva buffering en Nginx
                "Connection": "keep-alive",
            },
        )
    else:
        start_ms = int(time.time() * 1000)
        error_str = None
        try:
            data = await _collect_response(request.message, session_id)
            latency_ms = int(time.time() * 1000) - start_ms
            log_agent_event(
                session_id=session_id,
                user_message=request.message,
                response_preview=data.get("response", "")[:200],
                tool_used=data.get("tool_used"),
                faq_hit=data.get("faq_hit", False),
            )
            log_metrics_event(
                session_id=session_id,
                latency_ms=latency_ms,
                faq_hit=data.get("faq_hit", False),
                tool_used=data.get("tool_used"),
            )
            return ChatResponse(**data)
        except Exception as e:
            error_str = str(e)
            log.error(f"Error en /chat (no-stream) | session={session_id}: {e}", exc_info=True)
            log_metrics_event(
                session_id=session_id,
                latency_ms=int(time.time() * 1000) - start_ms,
                error=error_str,
            )
            raise HTTPException(status_code=500, detail=error_str)
