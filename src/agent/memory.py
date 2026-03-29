"""
memory.py — Memoria conversacional persistida en disco

Almacena el historial de cada sesión como JSON en data/conversations/{session_id}.json.
Implementa ventana deslizante: conserva solo los últimos N mensajes.

Interfaz BaseMemory permite migración transparente a Redis (ver plan_migracion.md → Migración 7).

Estructura del archivo JSON:
  {
    "session_id": "abc123",
    "created_at": "2026-01-01T00:00:00Z",
    "updated_at": "2026-01-01T00:01:00Z",
    "messages": [
      {"role": "user",      "content": "¿Cuántos reclamos hay sin resolver?"},
      {"role": "assistant", "content": "Hay 16 reclamos sin resolver..."}
    ]
  }
"""

import json
import logging
import os
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

log = logging.getLogger(__name__)

DEFAULT_MEMORY_PATH = "data/conversations"
DEFAULT_WINDOW_SIZE = 20


# =============================================================================
# Tipos de mensaje
# =============================================================================

class Message:
    """Mensaje de conversación (user / assistant / system)."""

    __slots__ = ("role", "content", "timestamp")

    def __init__(self, role: str, content: str, timestamp: str = None):
        if role not in ("user", "assistant", "system", "tool"):
            raise ValueError(f"Rol inválido: '{role}'. Use: user, assistant, system, tool")
        self.role = role
        self.content = content
        self.timestamp = timestamp or datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> dict:
        return {"role": self.role, "content": self.content, "timestamp": self.timestamp}

    @classmethod
    def from_dict(cls, d: dict) -> "Message":
        return cls(role=d["role"], content=d["content"], timestamp=d.get("timestamp"))

    def to_langchain(self) -> dict:
        """Formato compatible con LangChain messages."""
        return {"role": self.role, "content": self.content}

    def __repr__(self) -> str:
        preview = self.content[:60] + "..." if len(self.content) > 60 else self.content
        return f"Message(role={self.role}, content={preview!r})"


# =============================================================================
# Interfaz abstracta
# =============================================================================

class BaseMemory(ABC):
    """
    Interfaz abstracta para memoria conversacional.
    Migración 7: implementar RedisMemory con esta misma interfaz.
    """

    @abstractmethod
    def load(self, session_id: str) -> List[Message]:
        """Carga el historial de la sesión. Retorna lista vacía si no existe."""
        ...

    @abstractmethod
    def append(self, session_id: str, message: Message) -> None:
        """Agrega un mensaje al historial y persiste."""
        ...

    @abstractmethod
    def save(self, session_id: str, messages: List[Message]) -> None:
        """Guarda/reemplaza el historial completo de la sesión."""
        ...

    @abstractmethod
    def clear(self, session_id: str) -> None:
        """Borra el historial de la sesión."""
        ...

    @abstractmethod
    def exists(self, session_id: str) -> bool:
        """Retorna True si la sesión tiene historial guardado."""
        ...

    def get_window(self, session_id: str, n: int) -> List[Message]:
        """Retorna los últimos N mensajes del historial."""
        messages = self.load(session_id)
        return messages[-n:] if len(messages) > n else messages

    def to_langchain_messages(self, session_id: str, window: int = None) -> List[dict]:
        """Retorna mensajes en formato LangChain para pasar al LLM."""
        messages = self.get_window(session_id, window) if window else self.load(session_id)
        return [m.to_langchain() for m in messages]


# =============================================================================
# Implementación: Disco (JSON)
# =============================================================================

class DiskMemory(BaseMemory):
    """
    Memoria persistida en disco como archivos JSON.
    Un archivo por sesión: data/conversations/{session_id}.json

    Thread-safety: no usa locks explícitos (suitable para single-worker FastAPI).
    Para multi-worker: migrar a Redis (ver plan_migracion.md → Migración 7).
    """

    _VALID_SESSION_ID = re.compile(r"^[a-zA-Z0-9_\-]{1,64}$")

    def __init__(self, base_path: str = None, window_size: int = None):
        self._base_path = Path(
            base_path or os.getenv("MEMORY_PATH", DEFAULT_MEMORY_PATH)
        )
        self._window_size = int(
            window_size or os.getenv("MEMORY_WINDOW_SIZE", DEFAULT_WINDOW_SIZE)
        )
        self._base_path.mkdir(parents=True, exist_ok=True)
        log.debug(f"DiskMemory: path={self._base_path}, window={self._window_size}")

    def _path_for(self, session_id: str) -> Path:
        """Retorna la ruta del archivo para una sesión, validando el ID."""
        if not self._VALID_SESSION_ID.match(session_id):
            raise ValueError(
                f"session_id inválido: '{session_id}'. "
                "Solo letras, números, guiones y guiones bajos (máx 64 chars)."
            )
        return self._base_path / f"{session_id}.json"

    def load(self, session_id: str) -> List[Message]:
        path = self._path_for(session_id)
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return [Message.from_dict(m) for m in data.get("messages", [])]
        except (json.JSONDecodeError, KeyError) as e:
            log.warning(f"No se pudo leer memoria de sesión '{session_id}': {e}. Reseteando.")
            return []

    def append(self, session_id: str, message: Message) -> None:
        messages = self.load(session_id)
        messages.append(message)
        # Aplicar ventana deslizante
        if len(messages) > self._window_size:
            messages = messages[-self._window_size:]
        self.save(session_id, messages)

    def save(self, session_id: str, messages: List[Message]) -> None:
        path = self._path_for(session_id)
        now = datetime.now(timezone.utc).isoformat()

        # Leer created_at si ya existe
        created_at = now
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
                created_at = existing.get("created_at", now)
            except Exception:
                pass

        data = {
            "session_id": session_id,
            "created_at": created_at,
            "updated_at": now,
            "message_count": len(messages),
            "messages": [m.to_dict() for m in messages],
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def clear(self, session_id: str) -> None:
        path = self._path_for(session_id)
        if path.exists():
            path.unlink()
            log.info(f"Memoria de sesión '{session_id}' borrada.")

    def exists(self, session_id: str) -> bool:
        return self._path_for(session_id).exists()

    def list_sessions(self) -> List[str]:
        """Lista todas las sesiones con historial guardado."""
        return [p.stem for p in self._base_path.glob("*.json")]

    @property
    def window_size(self) -> int:
        return self._window_size


# =============================================================================
# Factory singleton
# =============================================================================

_memory_instance: Optional[BaseMemory] = None


def get_memory() -> BaseMemory:
    """
    Singleton: retorna la instancia de memoria configurada.

    Migración 7: agregar 'redis' como provider aquí.
    """
    global _memory_instance
    if _memory_instance is None:
        provider = os.getenv("MEMORY_BACKEND", "disk").lower()
        if provider == "disk":
            _memory_instance = DiskMemory()
        # Migración 7:
        # elif provider == "redis":
        #     from src.agent.redis_memory import RedisMemory
        #     _memory_instance = RedisMemory()
        else:
            raise ValueError(f"MEMORY_BACKEND='{provider}' no reconocido.")
    return _memory_instance


def reset_memory() -> None:
    """Resetea el singleton — útil para tests."""
    global _memory_instance
    _memory_instance = None
