"""
agent.py — Agente LangGraph de reclamos municipales

Grafo de ejecución:
  START
    ↓
  faq_check  → si hit: END (respuesta cacheada)
    ↓ miss
  assistant  → decide si llamar herramienta (JSON tool calling)
    ↓
  tools_condition
    ├─ tool call → tools → assistant (loop)
    └─ sin tool  → END

Tool Calling: JSON-based (funciona con cualquier LLM, incluyendo HuggingFace)
  El LLM responde con JSON cuando quiere llamar una tool:
  {"tool": "nombre_tool", "args": {"param1": "valor1", ...}}
  Si no necesita tool, responde en texto natural.

  Esto es agnóstico al provider — compatible con Qwen, Claude, GPT-4o, Llama.
  Migración 1: una vez migrado a un modelo con native tool calling (Claude/GPT),
  se puede activar bind_tools() cambiando USE_NATIVE_TOOL_CALLING=true en .env
"""

import json
import logging
import os
import re
import uuid
from typing import Annotated, Any, Dict, List, Optional, Sequence

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from typing_extensions import TypedDict

from src.agent.llm import get_llm
from src.agent.memory import get_memory, Message as MemMessage
from src.agent.prompts import build_system_prompt
from src.database.faq_cache import get_faq_cache, CacheHit

log = logging.getLogger(__name__)


# =============================================================================
# Estado del agente
# =============================================================================

class AgentState(TypedDict):
    """Estado que se propaga por el grafo LangGraph."""
    messages: Annotated[Sequence[BaseMessage], add_messages]
    session_id: str
    current_query: str          # Pregunta original del usuario (para cache key)
    faq_hit: bool
    faq_response: Optional[str]
    tool_used: Optional[str]
    metadata: Dict[str, Any]


# =============================================================================
# JSON Tool Calling — agnóstico al LLM provider
# =============================================================================

_TOOL_INSTRUCTIONS_TEMPLATE = """
## Instrucciones para usar herramientas

Cuando necesites información del sistema para responder, USA UNA HERRAMIENTA.
Responde con un objeto JSON en este formato exacto (sin texto adicional antes o después):

{{"tool": "nombre_de_la_herramienta", "args": {{"param1": "valor1", "param2": "valor2"}}}}

Herramientas disponibles:
{tool_descriptions}

IMPORTANTE:
- Si la pregunta requiere datos del sistema → usa la herramienta correspondiente PRIMERO
- Si ya tenés la información necesaria → respondé directamente en español
- Nunca inventes datos; siempre consultá las herramientas
- Para estadísticas/conteos → usa consultar_estadisticas
- Para buscar reclamos descriptivos → usa buscar_reclamos_pro
- Para filtrar por fecha → usa buscar_por_fecha
- Para buscar por ubicación → usa buscar_por_proximidad"""


def _build_tool_descriptions(tools: List[BaseTool]) -> str:
    """Genera la descripción de tools para incluir en el system prompt."""
    lines = []
    for t in tools:
        # Extraer parámetros del schema
        schema = t.args_schema.model_json_schema() if t.args_schema else {}
        props = schema.get("properties", {})
        required = schema.get("required", [])

        param_strs = []
        for name, info in props.items():
            req = "" if name in required else " (opcional)"
            typ = info.get("type", "string")
            desc = info.get("description", "")
            param_strs.append(f"    - {name} ({typ}{req}): {desc}")

        params_text = "\n".join(param_strs) if param_strs else "    (sin parámetros)"
        lines.append(f"- **{t.name}**: {t.description}\n{params_text}")

    return "\n".join(lines)


def _parse_tool_call_from_text(text: str) -> Optional[dict]:
    """
    Intenta extraer un tool call JSON del texto del LLM.
    Maneja variaciones: JSON directo, JSON en bloque markdown, JSON con texto alrededor.
    """
    text = text.strip()

    # Caso 1: La respuesta completa es el JSON
    if text.startswith("{") and '"tool"' in text:
        try:
            data = json.loads(text)
            if "tool" in data:
                return data
        except json.JSONDecodeError:
            pass

    # Caso 2: JSON dentro de bloque ```json ... ```
    code_block = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if code_block:
        try:
            data = json.loads(code_block.group(1))
            if "tool" in data:
                return data
        except json.JSONDecodeError:
            pass

    # Caso 3: JSON en algún lugar del texto (búsqueda laxa)
    json_match = re.search(r'\{"tool"\s*:\s*"[^"]+"\s*,\s*"args"\s*:\s*\{[^}]*\}\s*\}', text, re.DOTALL)
    if json_match:
        try:
            data = json.loads(json_match.group(0))
            return data
        except json.JSONDecodeError:
            pass

    return None


def _tool_call_to_ai_message(tool_call_data: dict) -> AIMessage:
    """Convierte un dict de tool call a AIMessage con tool_calls (formato LangGraph)."""
    call_id = str(uuid.uuid4())[:8]
    return AIMessage(
        content="",
        tool_calls=[{
            "id": call_id,
            "name": tool_call_data["tool"],
            "args": tool_call_data.get("args", {}),
            "type": "tool_call",
        }],
    )


# =============================================================================
# Nodos del grafo
# =============================================================================

def make_faq_check_node(session_id: str):
    """
    Nodo que consulta el FAQ cache antes de llamar al LLM.
    Si hay cache hit, retorna la respuesta cacheada y salta el LLM.
    """
    faq_cache = get_faq_cache()
    ciudad_id = os.getenv("CIUDAD_ID", "default")

    def faq_check_node(state: AgentState) -> dict:
        messages = state["messages"]
        if not messages:
            return {"faq_hit": False, "faq_response": None}

        last_human = next(
            (m for m in reversed(messages) if isinstance(m, HumanMessage)), None
        )
        if not last_human:
            return {"faq_hit": False, "faq_response": None}

        result = faq_cache.find_similar(last_human.content, ciudad_id=ciudad_id)
        if isinstance(result, CacheHit):
            log.info(
                f"FAQ HIT | session={session_id} | sim={result.similarity:.3f} | "
                f"query='{last_human.content[:50]}'"
            )
            return {
                "faq_hit": True,
                "faq_response": result.response,
                "current_query": last_human.content,
                "messages": [AIMessage(content=result.response)],
                "metadata": {"faq_hit": True, "faq_similarity": result.similarity},
            }

        return {
            "faq_hit": False,
            "faq_response": None,
            "current_query": last_human.content,
            "metadata": {"faq_hit": False},
        }

    return faq_check_node


def make_assistant_node(llm, system_prompt: str, session_id: str, tools: List[BaseTool]):
    """
    Nodo asistente: invoca el LLM y parsea tool calls del output JSON.
    Compatible con cualquier LLM (no requiere native function calling).
    Almacena respuestas finales en el FAQ cache automáticamente.
    """
    memory = get_memory()
    faq_cache = get_faq_cache()
    ciudad_id = os.getenv("CIUDAD_ID", "default")
    # Longitud mínima para considerar una respuesta digna de cachear
    MIN_CACHE_LENGTH = 50
    tool_map = {t.name: t for t in tools}

    def assistant_node(state: AgentState) -> dict:
        messages = state["messages"]
        full_messages = [SystemMessage(content=system_prompt)] + list(messages)

        response = llm.invoke(full_messages)
        content = response.content if hasattr(response, "content") else str(response)

        # ── Intentar parsear tool call del output ───────────────────────────
        if tools:
            tool_call_data = _parse_tool_call_from_text(content)
            if tool_call_data:
                tool_name = tool_call_data.get("tool", "")
                if tool_name in tool_map:
                    log.info(
                        f"Tool call detectado | session={session_id} | "
                        f"tool={tool_name} | args={tool_call_data.get('args', {})}"
                    )
                    ai_msg = _tool_call_to_ai_message(tool_call_data)
                    return {"messages": [ai_msg], "tool_used": tool_name}
                else:
                    log.warning(f"Tool '{tool_name}' no reconocida. Ignorando tool call.")

        # ── Respuesta directa (sin tool call) ───────────────────────────────
        last_human = next(
            (m for m in reversed(messages) if isinstance(m, HumanMessage)), None
        )
        if last_human and content:
            # Persistir conversación en disco
            memory.append(session_id, MemMessage("user", last_human.content))
            memory.append(session_id, MemMessage("assistant", content))

            # Almacenar en FAQ cache si la respuesta es suficientemente buena
            if len(content) >= MIN_CACHE_LENGTH:
                original_query = state.get("current_query") or last_human.content
                try:
                    faq_cache.store(original_query, content, ciudad_id=ciudad_id)
                    log.debug(f"FAQ stored | query='{original_query[:50]}'")
                except Exception as e:
                    log.warning(f"No se pudo almacenar en FAQ cache: {e}")

        # Preservar tool_used del turno anterior (no sobreescribir con None)
        preserved_tool = state.get("tool_used")
        return {"messages": [AIMessage(content=content)], "tool_used": preserved_tool}

    return assistant_node


def json_tools_condition(state: AgentState) -> str:
    """
    Enruta según si el último mensaje del asistente tiene tool_calls.
    Reemplaza `tools_condition` de LangGraph para compatibilidad con JSON tool calling.
    """
    messages = state["messages"]
    last_ai = next(
        (m for m in reversed(messages) if isinstance(m, AIMessage)), None
    )
    if last_ai and getattr(last_ai, "tool_calls", None):
        return "tools"
    return END


def faq_router(state: AgentState) -> str:
    return "end" if state.get("faq_hit") else "assistant"


# =============================================================================
# Factory principal
# =============================================================================

def create_agent(
    tools: List[BaseTool] = None,
    system_prompt: str = None,
    session_id: str = "default",
):
    """
    Construye y compila el grafo LangGraph.

    Parámetros:
      tools:         lista de tools LangChain (Fase 4+)
      system_prompt: override del prompt (tests y multi-localidad)
      session_id:    ID de sesión para memoria y logging

    El agente usa JSON tool calling para compatibilidad con HuggingFace.
    Migración 1: cuando se migre a Claude/GPT-4o, cambiar USE_NATIVE_TOOL_CALLING=true
    """
    tools = tools or []

    # Construir system prompt con instrucciones de tool calling si hay tools
    base_prompt = system_prompt or build_system_prompt()
    if tools:
        tool_descs = _build_tool_descriptions(tools)
        instructions = _TOOL_INSTRUCTIONS_TEMPLATE.format(tool_descriptions=tool_descs)
        full_prompt = base_prompt + "\n" + instructions
    else:
        full_prompt = base_prompt

    llm = get_llm()

    # Construir nodos
    faq_check = make_faq_check_node(session_id)
    assistant = make_assistant_node(llm, full_prompt, session_id, tools)

    builder = StateGraph(AgentState)
    builder.add_node("faq_check", faq_check)
    builder.add_node("assistant", assistant)

    if tools:
        tool_node = ToolNode(tools)
        builder.add_node("tools", tool_node)

    # Edges
    builder.add_edge(START, "faq_check")
    builder.add_conditional_edges(
        "faq_check",
        faq_router,
        {"end": END, "assistant": "assistant"},
    )

    if tools:
        builder.add_conditional_edges(
            "assistant",
            json_tools_condition,
            {"tools": "tools", END: END},
        )
        builder.add_edge("tools", "assistant")
    else:
        builder.add_edge("assistant", END)

    graph = builder.compile()
    log.info(
        f"Agente creado | session={session_id} | tools={[t.name for t in tools]} | "
        f"faq_backend={os.getenv('FAQ_BACKEND', 'null')}"
    )
    return graph


# =============================================================================
# Helpers de invocación
# =============================================================================

def build_initial_state(user_message: str, session_id: str) -> AgentState:
    """Construye el estado inicial cargando historial de memoria."""
    memory = get_memory()
    past = memory.to_langchain_messages(session_id)
    history = [
        HumanMessage(content=m["content"]) if m["role"] == "user"
        else AIMessage(content=m["content"])
        for m in past
    ]
    return {
        "messages": history + [HumanMessage(content=user_message)],
        "session_id": session_id,
        "current_query": user_message,
        "faq_hit": False,
        "faq_response": None,
        "tool_used": None,
        "metadata": {},
    }


async def stream_agent_response(graph, user_message: str, session_id: str):
    """
    Generador async para SSE streaming.
    Formato de eventos:
      {"type": "token",  "content": "..."}
      {"type": "tool",   "name": "...", "input": {...}}
      {"type": "done",   "metadata": {...}}
      {"type": "error",  "content": "..."}
    """
    import time
    state = build_initial_state(user_message, session_id)
    start_time = time.time()

    try:
        async for event in graph.astream(state, stream_mode="messages"):
            msg, _ = event
            if isinstance(msg, AIMessage):
                if getattr(msg, "tool_calls", None):
                    for tc in msg.tool_calls:
                        yield json.dumps({
                            "type": "tool",
                            "name": tc.get("name", ""),
                            "input": tc.get("args", {}),
                        })
                elif msg.content:
                    yield json.dumps({"type": "token", "content": msg.content})

        latency_ms = int((time.time() - start_time) * 1000)
        yield json.dumps({
            "type": "done",
            "metadata": {"latency_ms": latency_ms, "session_id": session_id},
        })
    except Exception as e:
        log.error(f"Error en stream | session={session_id}: {e}", exc_info=True)
        yield json.dumps({"type": "error", "content": str(e)})
