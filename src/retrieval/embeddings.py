"""
embeddings.py — Capa de embeddings con interfaz abstracta

Interfaz BaseEmbedder permite swap transparente de modelo (ver plan_migracion.md → Migración 4).
Implementación actual: SentenceTransformerEmbedder con paraphrase-multilingual-MiniLM-L12-v2.

Para cambiar de modelo en el futuro:
  1. Crear nueva clase que herede de BaseEmbedder
  2. Cambiar EMBEDDING_MODEL en .env
  3. Reindexar Qdrant completamente (las dimensiones pueden cambiar)
"""

import os
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import List

import numpy as np

log = logging.getLogger(__name__)

# Modelo por defecto — configurable vía .env
DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
EMBEDDING_DIM = 384  # Dimensión del modelo MiniLM


# =============================================================================
# Interfaz abstracta
# =============================================================================

class BaseEmbedder(ABC):
    """
    Interfaz abstracta para modelos de embedding.
    Cualquier implementación debe proveer embed_one() y embed_many().
    """

    @property
    @abstractmethod
    def dimension(self) -> int:
        """Dimensión del vector de embedding."""
        ...

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Nombre del modelo para logging y metadata."""
        ...

    @abstractmethod
    def embed_one(self, text: str) -> List[float]:
        """Embede un texto. Retorna lista de floats."""
        ...

    @abstractmethod
    def embed_many(self, texts: List[str], batch_size: int = 32) -> List[List[float]]:
        """Embede múltiples textos en batches. Retorna lista de embeddings."""
        ...

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(model={self.model_name}, dim={self.dimension})"


# =============================================================================
# Implementación: SentenceTransformer
# =============================================================================

class SentenceTransformerEmbedder(BaseEmbedder):
    """
    Embedder usando sentence-transformers.
    Modelo: paraphrase-multilingual-MiniLM-L12-v2 (384 dims, multilingüe).

    El modelo se descarga automáticamente al primer uso y queda cacheado
    en ~/.cache/huggingface/hub/
    """

    def __init__(self, model_name: str = None):
        model_name = model_name or os.getenv("EMBEDDING_MODEL", DEFAULT_MODEL)
        log.info(f"Cargando modelo de embedding: {model_name}")

        # Importación lazy para no penalizar import si no se usa
        from sentence_transformers import SentenceTransformer
        self._model = SentenceTransformer(model_name)
        self._model_name = model_name
        self._dimension = self._model.get_sentence_embedding_dimension()

        log.info(f"Modelo cargado: {model_name} | dimension={self._dimension}")

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model_name

    def embed_one(self, text: str) -> List[float]:
        """Embede un único texto. Normaliza el vector (cosine similarity)."""
        if not text or not text.strip():
            # Retorna vector cero si el texto está vacío
            return [0.0] * self._dimension

        vector = self._model.encode(
            text,
            normalize_embeddings=True,  # Normalizar para cosine similarity
            show_progress_bar=False,
        )
        return vector.tolist()

    def embed_many(self, texts: List[str], batch_size: int = 32) -> List[List[float]]:
        """Embede múltiples textos con procesamiento en batch."""
        if not texts:
            return []

        # Reemplazar textos vacíos con placeholder
        clean_texts = [t if t and t.strip() else "[vacío]" for t in texts]

        vectors = self._model.encode(
            clean_texts,
            batch_size=batch_size,
            normalize_embeddings=True,
            show_progress_bar=len(texts) > 50,  # Mostrar barra solo para batches grandes
        )
        return vectors.tolist()


# =============================================================================
# Factory — crea el embedder correcto según .env
# =============================================================================

_embedder_instance: BaseEmbedder | None = None


def get_embedder() -> BaseEmbedder:
    """
    Singleton: retorna la instancia del embedder configurado en .env.

    Para Migración 4 (cambio de modelo):
      1. Agregar nuevo provider en el dict `_providers`
      2. Cambiar EMBEDDING_MODEL en .env
    """
    global _embedder_instance
    if _embedder_instance is None:
        provider = os.getenv("EMBEDDING_PROVIDER", "sentence_transformers").lower()

        _providers = {
            "sentence_transformers": SentenceTransformerEmbedder,
            # Migración 4: agregar aquí nuevos providers
            # "openai": OpenAIEmbedder,
            # "e5": E5Embedder,
        }

        if provider not in _providers:
            raise ValueError(
                f"EMBEDDING_PROVIDER='{provider}' no reconocido. "
                f"Opciones: {list(_providers.keys())}"
            )

        _embedder_instance = _providers[provider]()

    return _embedder_instance


def reset_embedder() -> None:
    """Resetea el singleton — útil para tests y cambio de modelo en runtime."""
    global _embedder_instance
    _embedder_instance = None
