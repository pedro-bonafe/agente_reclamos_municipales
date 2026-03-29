"""
faq_cache.py — Cache de preguntas frecuentes

Almacena respuestas a preguntas frecuentes para mejorar performance y reducir llamadas al LLM.
Si una pregunta similar ya fue respondida (similitud >= threshold), retorna la respuesta cacheada.

Implementación actual: SQLite (suficiente para < 1000 queries/día)
Migración 2: Redis con la misma interfaz BaseF AQCache (ver plan_migracion.md)

Flujo en el agente:
  1. faq_check recibe la query del usuario
  2. Busca en cache por similitud semántica (cosine similarity de embeddings)
  3. Si similitud >= threshold → retorna respuesta cacheada (sin llamar al LLM)
  4. Si no → continúa al LLM → al terminar, guarda en cache si la respuesta fue buena

Nota: La implementación SQLite completa (con embeddings) se activa en Fase 5.
      Esta interfaz + NullFAQCache permiten al agente funcionar desde Fase 3.
"""

import logging
import os
import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).parent.parent.parent
DEFAULT_THRESHOLD = 0.90
DEFAULT_TTL_DAYS = 30


# =============================================================================
# Resultado de búsqueda en cache
# =============================================================================

@dataclass
class CacheHit:
    """Resultado cuando se encuentra una respuesta en cache."""
    query_original: str
    query_cached: str
    response: str
    similarity: float
    hits: int
    cached_at: str

    @property
    def is_hit(self) -> bool:
        return True


@dataclass
class CacheMiss:
    """Resultado cuando NO se encuentra respuesta en cache."""
    query: str

    @property
    def is_hit(self) -> bool:
        return False


CacheResult = CacheHit | CacheMiss


# =============================================================================
# Interfaz abstracta
# =============================================================================

class BaseFAQCache(ABC):
    """
    Interfaz abstracta para FAQ cache.
    Migración 2: implementar RedisFAQCache con esta misma interfaz.
    """

    @abstractmethod
    def find_similar(self, query: str, ciudad_id: str = "default") -> CacheResult:
        """
        Busca una respuesta cacheada para la query.
        Retorna CacheHit si encuentra similitud >= threshold, CacheMiss si no.
        """
        ...

    @abstractmethod
    def store(self, query: str, response: str, ciudad_id: str = "default") -> None:
        """Guarda una query y su respuesta en el cache."""
        ...

    @abstractmethod
    def increment_hits(self, query_normalized: str, ciudad_id: str = "default") -> None:
        """Incrementa el contador de hits para una entrada del cache."""
        ...

    @abstractmethod
    def invalidate(self, query_normalized: str, ciudad_id: str = "default") -> None:
        """Invalida (borra) una entrada del cache."""
        ...

    @abstractmethod
    def clear_expired(self) -> int:
        """Borra entradas expiradas. Retorna cantidad eliminada."""
        ...

    @abstractmethod
    def stats(self) -> dict:
        """Retorna estadísticas del cache."""
        ...


# =============================================================================
# NullFAQCache — stub para Fase 3 (sin operación)
# =============================================================================

class NullFAQCache(BaseFAQCache):
    """
    Implementación vacía que siempre retorna CacheMiss.
    Usada en Fase 3 hasta que la implementación SQLite esté lista en Fase 5.
    No tiene dependencias, no falla.
    """

    def find_similar(self, query: str, ciudad_id: str = "default") -> CacheResult:
        return CacheMiss(query=query)

    def store(self, query: str, response: str, ciudad_id: str = "default") -> None:
        pass  # No-op

    def increment_hits(self, query_normalized: str, ciudad_id: str = "default") -> None:
        pass

    def invalidate(self, query_normalized: str, ciudad_id: str = "default") -> None:
        pass

    def clear_expired(self) -> int:
        return 0

    def stats(self) -> dict:
        return {"backend": "null", "entries": 0, "hit_rate": 0.0}


# =============================================================================
# SQLiteFAQCache — implementación real (activada en Fase 5)
# =============================================================================

class SQLiteFAQCache(BaseFAQCache):
    """
    Cache de FAQ usando SQLite.
    La similitud semántica se calcula con cosine similarity sobre embeddings.

    Tabla: faq_cache (creada por scripts/init_db.py)
    """

    def __init__(
        self,
        db_path: str = None,
        threshold: float = None,
        ttl_days: int = None,
    ):
        self._db_path = db_path or os.getenv("DB_PATH", str(ROOT_DIR / "data" / "reclamos.db"))
        self._threshold = float(threshold or os.getenv("FAQ_SIMILARITY_THRESHOLD", DEFAULT_THRESHOLD))
        self._ttl_days = int(ttl_days or os.getenv("FAQ_CACHE_TTL_DAYS", DEFAULT_TTL_DAYS))

        # Import lazy del embedder (no cargar el modelo si no se usa)
        self._embedder = None

    def _get_embedder(self):
        if self._embedder is None:
            from src.retrieval.embeddings import get_embedder
            self._embedder = get_embedder()
        return self._embedder

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _cosine_similarity(self, a: list, b: list) -> float:
        """Cosine similarity entre dos vectores (listas de floats)."""
        import math
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = math.sqrt(sum(x * x for x in a))
        norm_b = math.sqrt(sum(x * x for x in b))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)

    def find_similar(self, query: str, ciudad_id: str = "default") -> CacheResult:
        import json as _json
        embedder = self._get_embedder()
        query_vec = embedder.embed_one(query)

        conn = self._get_conn()
        try:
            now = datetime.now(timezone.utc).isoformat()
            rows = conn.execute(
                """SELECT id, query_normalized, query_embedding, response, hits, created_at
                   FROM faq_cache
                   WHERE ciudad_id = ?
                     AND (expires_at IS NULL OR expires_at > ?)
                   ORDER BY hits DESC
                   LIMIT 100""",
                (ciudad_id, now),
            ).fetchall()

            best_sim = 0.0
            best_row = None
            for row in rows:
                if not row["query_embedding"]:
                    continue
                cached_vec = _json.loads(row["query_embedding"])
                sim = self._cosine_similarity(query_vec, cached_vec)
                if sim > best_sim:
                    best_sim = sim
                    best_row = row

            if best_row and best_sim >= self._threshold:
                self.increment_hits(best_row["query_normalized"], ciudad_id)
                return CacheHit(
                    query_original=query,
                    query_cached=best_row["query_normalized"],
                    response=best_row["response"],
                    similarity=best_sim,
                    hits=best_row["hits"] + 1,
                    cached_at=best_row["created_at"],
                )
            return CacheMiss(query=query)
        finally:
            conn.close()

    def store(self, query: str, response: str, ciudad_id: str = "default") -> None:
        import json as _json
        embedder = self._get_embedder()
        query_vec = embedder.embed_one(query)

        ttl_expr = f"datetime('now', '+{self._ttl_days} days')" if self._ttl_days > 0 else "NULL"
        conn = self._get_conn()
        try:
            conn.execute(
                f"""INSERT INTO faq_cache
                    (query_normalized, query_embedding, response, ciudad_id, expires_at)
                    VALUES (?, ?, ?, ?, {ttl_expr})""",
                (query, _json.dumps(query_vec), response, ciudad_id),
            )
            conn.commit()
            log.debug(f"FAQ guardado en cache: '{query[:60]}'")
        except sqlite3.IntegrityError:
            pass  # Duplicado, ignorar
        finally:
            conn.close()

    def increment_hits(self, query_normalized: str, ciudad_id: str = "default") -> None:
        conn = self._get_conn()
        try:
            conn.execute(
                """UPDATE faq_cache
                   SET hits = hits + 1, last_accessed = datetime('now')
                   WHERE query_normalized = ? AND ciudad_id = ?""",
                (query_normalized, ciudad_id),
            )
            conn.commit()
        finally:
            conn.close()

    def invalidate(self, query_normalized: str, ciudad_id: str = "default") -> None:
        conn = self._get_conn()
        try:
            conn.execute(
                "DELETE FROM faq_cache WHERE query_normalized = ? AND ciudad_id = ?",
                (query_normalized, ciudad_id),
            )
            conn.commit()
        finally:
            conn.close()

    def clear_expired(self) -> int:
        conn = self._get_conn()
        try:
            cursor = conn.execute(
                "DELETE FROM faq_cache WHERE expires_at IS NOT NULL AND expires_at <= datetime('now')"
            )
            conn.commit()
            deleted = cursor.rowcount
            if deleted:
                log.info(f"FAQ cache: {deleted} entradas expiradas eliminadas.")
            return deleted
        finally:
            conn.close()

    def stats(self) -> dict:
        conn = self._get_conn()
        try:
            total = conn.execute("SELECT COUNT(*) FROM faq_cache").fetchone()[0]
            hits_sum = conn.execute("SELECT SUM(hits) FROM faq_cache").fetchone()[0] or 0
            top = conn.execute(
                "SELECT query_normalized, hits FROM faq_cache ORDER BY hits DESC LIMIT 5"
            ).fetchall()
            return {
                "backend": "sqlite",
                "entries": total,
                "total_hits": hits_sum,
                "threshold": self._threshold,
                "ttl_days": self._ttl_days,
                "top_queries": [{"query": r[0][:60], "hits": r[1]} for r in top],
            }
        finally:
            conn.close()


# =============================================================================
# Factory
# =============================================================================

_cache_instance: Optional[BaseFAQCache] = None


def get_faq_cache() -> BaseFAQCache:
    """
    Singleton: retorna la instancia del cache configurado.

    FAQ_BACKEND=sqlite  → SQLiteFAQCache (Fase 5+)
    FAQ_BACKEND=null    → NullFAQCache (Fase 3-4, tests)
    Migración 2:
    FAQ_BACKEND=redis   → RedisFAQCache
    """
    global _cache_instance
    if _cache_instance is None:
        backend = os.getenv("FAQ_BACKEND", "null").lower()

        if backend == "sqlite":
            _cache_instance = SQLiteFAQCache()
        elif backend == "null":
            _cache_instance = NullFAQCache()
        # Migración 2:
        # elif backend == "redis":
        #     from src.database.redis_faq_cache import RedisFAQCache
        #     _cache_instance = RedisFAQCache()
        else:
            log.warning(f"FAQ_BACKEND='{backend}' no reconocido. Usando NullFAQCache.")
            _cache_instance = NullFAQCache()

    return _cache_instance


def reset_faq_cache() -> None:
    """Resetea el singleton — útil para tests."""
    global _cache_instance
    _cache_instance = None
