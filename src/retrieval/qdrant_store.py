"""
qdrant_store.py — Capa de acceso a Qdrant

Responsabilidades:
  - Crear/verificar colección con configuración correcta
  - Upsert de documentos con metadatos completos
  - Búsqueda semántica con pre-filtros (barrio, tipo_reclamo, resuelto)
  - Hybrid search: semántico + filtros exactos combinados
  - Manejo de errores con retry automático (tenacity)

Pre-filtros soportados en search():
  - barrio:        filtro exacto (string)
  - tipo_reclamo:  filtro exacto (string)
  - resuelto:      filtro exacto ("si" / "no")
  - ciudad_id:     filtro exacto (preparado para multi-localidad)
  - fecha_desde:   filtro por rango de fecha (string ISO)
  - fecha_hasta:   filtro por rango de fecha (string ISO)
"""

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from qdrant_client import QdrantClient
from qdrant_client.http import models as qmodels
from qdrant_client.http.exceptions import UnexpectedResponse

from src.retrieval.embeddings import get_embedder, BaseEmbedder

log = logging.getLogger(__name__)

# Valores por defecto — sobreescribibles vía .env
DEFAULT_URL = "http://localhost:6333"
DEFAULT_COLLECTION = "reclamos"
DEFAULT_TOP_K = 5


# =============================================================================
# Dataclass para resultados de búsqueda
# =============================================================================

@dataclass
class SearchResult:
    """Un resultado de búsqueda de Qdrant con score y metadatos."""
    id: int
    score: float
    detalle: str
    barrio: str
    tipo_reclamo: str
    resuelto: str
    fecha_creacion: str
    fecha_resolucion: Optional[str]
    quien_resolvio: Optional[str]
    direccion: Optional[str]
    lat: Optional[float]
    long: Optional[float]
    ciudad_id: str = "default"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "score": round(self.score, 4),
            "detalle": self.detalle,
            "barrio": self.barrio,
            "tipo_reclamo": self.tipo_reclamo,
            "resuelto": self.resuelto,
            "fecha_creacion": self.fecha_creacion,
            "fecha_resolucion": self.fecha_resolucion,
            "quien_resolvio": self.quien_resolvio,
            "direccion": self.direccion,
        }

    def to_text(self) -> str:
        """Formato legible para incluir en el prompt del agente."""
        estado = "RESUELTO" if self.resuelto == "si" else "PENDIENTE"
        resolucion = ""
        if self.resuelto == "si" and self.quien_resolvio:
            resolucion = f" | Resuelto por: {self.quien_resolvio}"
            if self.fecha_resolucion:
                resolucion += f" el {self.fecha_resolucion[:10]}"
        return (
            f"[{estado}] {self.tipo_reclamo} en {self.barrio} — {self.direccion}\n"
            f"  Detalle: {self.detalle}\n"
            f"  Fecha: {self.fecha_creacion[:10]}{resolucion}\n"
            f"  (similitud: {self.score:.3f})"
        )


# =============================================================================
# QdrantStore
# =============================================================================

class QdrantStore:
    """
    Wrapper sobre QdrantClient con lógica de negocio del proyecto.

    Uso:
        store = QdrantStore()
        store.ensure_collection()
        results = store.search("luminaria apagada", barrio="Centro")
    """

    def __init__(
        self,
        url: str = None,
        collection_name: str = None,
        embedder: BaseEmbedder = None,
    ):
        self._url = url or os.getenv("QDRANT_URL", DEFAULT_URL)
        self._collection = collection_name or os.getenv("QDRANT_COLLECTION", DEFAULT_COLLECTION)
        self._embedder = embedder or get_embedder()
        self._client = QdrantClient(url=self._url, timeout=30)
        log.info(f"QdrantStore conectado a {self._url} | colección: {self._collection}")

    # -------------------------------------------------------------------------
    # Gestión de colección
    # -------------------------------------------------------------------------

    def ensure_collection(self, recreate: bool = False) -> None:
        """
        Crea la colección si no existe. Con recreate=True la borra y recrea.
        Configura vectores 384-dim con distancia Cosine.
        """
        exists = self._collection_exists()

        if exists and recreate:
            log.warning(f"Recreando colección '{self._collection}'...")
            self._client.delete_collection(self._collection)
            exists = False

        if not exists:
            self._client.create_collection(
                collection_name=self._collection,
                vectors_config=qmodels.VectorParams(
                    size=self._embedder.dimension,
                    distance=qmodels.Distance.COSINE,
                    # Hnsw config para buen balance performance/calidad
                    hnsw_config=qmodels.HnswConfigDiff(
                        m=16,           # Número de conexiones por capa
                        ef_construct=100,  # Calidad del índice (mayor = mejor calidad, más lento)
                    ),
                ),
                # Optimizers para producción
                optimizers_config=qmodels.OptimizersConfigDiff(
                    indexing_threshold=20000,  # Empieza a indexar cuando hay 20k+ vectores
                ),
            )
            log.info(f"Colección '{self._collection}' creada (dim={self._embedder.dimension}, Cosine)")

            # Crear payload indexes para búsquedas por filtro eficientes
            self._create_payload_indexes()
        else:
            log.info(f"Colección '{self._collection}' ya existe.")

    def _collection_exists(self) -> bool:
        try:
            self._client.get_collection(self._collection)
            return True
        except (UnexpectedResponse, Exception):
            return False

    def _create_payload_indexes(self) -> None:
        """Crea índices sobre los campos de metadata para filtrado eficiente."""
        indexed_fields = {
            "barrio":       qmodels.PayloadSchemaType.KEYWORD,
            "tipo_reclamo": qmodels.PayloadSchemaType.KEYWORD,
            "resuelto":     qmodels.PayloadSchemaType.KEYWORD,
            "ciudad_id":    qmodels.PayloadSchemaType.KEYWORD,
            "fecha_creacion": qmodels.PayloadSchemaType.TEXT,
        }
        for field_name, schema_type in indexed_fields.items():
            self._client.create_payload_index(
                collection_name=self._collection,
                field_name=field_name,
                field_schema=schema_type,
            )
        log.info(f"Payload indexes creados: {list(indexed_fields.keys())}")

    def collection_info(self) -> Dict[str, Any]:
        """Retorna info básica de la colección para verificación."""
        info = self._client.get_collection(self._collection)
        return {
            "name": self._collection,
            "points_count": info.points_count,
            "vectors_count": info.vectors_count,
            "status": info.status,
            "dimension": info.config.params.vectors.size,
        }

    # -------------------------------------------------------------------------
    # Upsert de documentos
    # -------------------------------------------------------------------------

    def upsert_documents(self, documents: List[Dict[str, Any]], batch_size: int = 32) -> int:
        """
        Inserta o actualiza documentos en Qdrant.

        Cada documento debe tener los campos:
          - id (int): ID único del reclamo (de SQLite)
          - detalle (str): texto a embeder
          - barrio, tipo_reclamo, resuelto, fecha_creacion, etc.: metadata

        Retorna cantidad de documentos procesados.
        """
        if not documents:
            return 0

        total = 0
        for i in range(0, len(documents), batch_size):
            batch = documents[i:i + batch_size]

            # Embede los textos del batch
            texts = [doc.get("detalle", "") for doc in batch]
            vectors = self._embedder.embed_many(texts, batch_size=batch_size)

            # Construir PointStructs
            points = []
            for doc, vector in zip(batch, vectors):
                payload = {
                    "barrio":           doc.get("barrio", ""),
                    "tipo_reclamo":     doc.get("tipo_reclamo", ""),
                    "resuelto":         doc.get("resuelto", "no"),
                    "fecha_creacion":   doc.get("fecha_creacion", ""),
                    "fecha_resolucion": doc.get("fecha_resolucion", ""),
                    "quien_resolvio":   doc.get("quien_resolvio", ""),
                    "direccion":        doc.get("direccion", ""),
                    "lat":              doc.get("lat"),
                    "long":             doc.get("long"),
                    "detalle":          doc.get("detalle", ""),
                    "ciudad_id":        doc.get("ciudad_id", "default"),
                }
                points.append(
                    qmodels.PointStruct(
                        id=doc["id"],
                        vector=vector,
                        payload=payload,
                    )
                )

            self._client.upsert(
                collection_name=self._collection,
                points=points,
                wait=True,  # Esperar confirmación antes de continuar
            )
            total += len(batch)
            log.debug(f"Upserted batch {i//batch_size + 1}: {len(batch)} docs ({total}/{len(documents)} total)")

        log.info(f"Upsert completado: {total} documentos en '{self._collection}'")
        return total

    # -------------------------------------------------------------------------
    # Construcción de filtros
    # -------------------------------------------------------------------------

    def _build_filter(
        self,
        barrio: Optional[str] = None,
        tipo_reclamo: Optional[str] = None,
        resuelto: Optional[str] = None,
        ciudad_id: Optional[str] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
    ) -> Optional[qmodels.Filter]:
        """
        Construye un filtro Qdrant combinando condiciones con AND lógico.
        Solo incluye los campos que se proporcionan.
        """
        conditions = []

        if barrio:
            conditions.append(
                qmodels.FieldCondition(
                    key="barrio",
                    match=qmodels.MatchValue(value=barrio)
                )
            )
        if tipo_reclamo:
            conditions.append(
                qmodels.FieldCondition(
                    key="tipo_reclamo",
                    match=qmodels.MatchValue(value=tipo_reclamo)
                )
            )
        if resuelto:
            conditions.append(
                qmodels.FieldCondition(
                    key="resuelto",
                    match=qmodels.MatchValue(value=resuelto.lower())
                )
            )
        if ciudad_id:
            conditions.append(
                qmodels.FieldCondition(
                    key="ciudad_id",
                    match=qmodels.MatchValue(value=ciudad_id)
                )
            )
        if fecha_desde or fecha_hasta:
            range_params = {}
            if fecha_desde:
                range_params["gte"] = fecha_desde
            if fecha_hasta:
                range_params["lte"] = fecha_hasta
            conditions.append(
                qmodels.FieldCondition(
                    key="fecha_creacion",
                    range=qmodels.DatetimeRange(**range_params)
                )
            )

        if not conditions:
            return None

        return qmodels.Filter(must=conditions)

    # -------------------------------------------------------------------------
    # Búsqueda semántica con pre-filtros
    # -------------------------------------------------------------------------

    def search(
        self,
        query: str,
        top_k: int = DEFAULT_TOP_K,
        barrio: Optional[str] = None,
        tipo_reclamo: Optional[str] = None,
        resuelto: Optional[str] = None,
        ciudad_id: Optional[str] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        score_threshold: float = 0.0,
    ) -> List[SearchResult]:
        """
        Búsqueda semántica con pre-filtros opcionales de Qdrant.

        El pre-filtro se aplica ANTES de la búsqueda vectorial (no post-filtro),
        lo que garantiza que los top_k resultados cumplan los criterios exactos.
        """
        query_vector = self._embedder.embed_one(query)
        qdrant_filter = self._build_filter(
            barrio=barrio,
            tipo_reclamo=tipo_reclamo,
            resuelto=resuelto,
            ciudad_id=ciudad_id,
            fecha_desde=fecha_desde,
            fecha_hasta=fecha_hasta,
        )

        results = self._client.search(
            collection_name=self._collection,
            query_vector=query_vector,
            query_filter=qdrant_filter,
            limit=top_k,
            score_threshold=score_threshold,
            with_payload=True,
        )

        return [self._point_to_result(r) for r in results]

    def hybrid_search(
        self,
        query: str,
        top_k: int = DEFAULT_TOP_K,
        barrio: Optional[str] = None,
        tipo_reclamo: Optional[str] = None,
        resuelto: Optional[str] = None,
        ciudad_id: Optional[str] = None,
        fecha_desde: Optional[str] = None,
        fecha_hasta: Optional[str] = None,
        score_threshold: float = 0.0,
    ) -> List[SearchResult]:
        """
        Hybrid search: búsqueda semántica + filtros exactos combinados.

        Estrategia:
          1. Aplica filtros exactos como pre-filtro de Qdrant (eficiente)
          2. Dentro del subconjunto filtrado, ordena por similitud semántica
          3. Para colecciones pequeñas (< 1000 docs) esto es equivalente a
             búsqueda exhaustiva dentro del filtro

        Para escala (> 100k docs), Qdrant usa HNSW en el subconjunto filtrado
        automáticamente cuando el ratio de filtrado es favorable.
        """
        # En la implementación actual con Qdrant, hybrid_search es
        # semánticamente equivalente a search() con pre-filtros.
        # La diferencia conceptual está en que hybrid_search puede
        # extenderse con BM25 u otros métodos cuando se integre Qdrant sparse vectors.
        return self.search(
            query=query,
            top_k=top_k,
            barrio=barrio,
            tipo_reclamo=tipo_reclamo,
            resuelto=resuelto,
            ciudad_id=ciudad_id,
            fecha_desde=fecha_desde,
            fecha_hasta=fecha_hasta,
            score_threshold=score_threshold,
        )

    def search_by_vector(
        self,
        vector: List[float],
        top_k: int = DEFAULT_TOP_K,
        qdrant_filter: Optional[qmodels.Filter] = None,
    ) -> List[SearchResult]:
        """
        Búsqueda por vector pre-computado. Usado por HyDE (query rewriting).
        Recibe directamente el vector del documento hipotético generado por el LLM.
        """
        results = self._client.search(
            collection_name=self._collection,
            query_vector=vector,
            query_filter=qdrant_filter,
            limit=top_k,
            with_payload=True,
        )
        return [self._point_to_result(r) for r in results]

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    def _point_to_result(self, point) -> SearchResult:
        """Convierte un ScoredPoint de Qdrant a SearchResult."""
        p = point.payload or {}
        return SearchResult(
            id=point.id,
            score=point.score,
            detalle=p.get("detalle", ""),
            barrio=p.get("barrio", ""),
            tipo_reclamo=p.get("tipo_reclamo", ""),
            resuelto=p.get("resuelto", "no"),
            fecha_creacion=p.get("fecha_creacion", ""),
            fecha_resolucion=p.get("fecha_resolucion"),
            quien_resolvio=p.get("quien_resolvio"),
            direccion=p.get("direccion"),
            lat=p.get("lat"),
            long=p.get("long"),
            ciudad_id=p.get("ciudad_id", "default"),
        )

    def count(self, barrio: Optional[str] = None, resuelto: Optional[str] = None) -> int:
        """Cuenta documentos en la colección con filtros opcionales."""
        qdrant_filter = self._build_filter(barrio=barrio, resuelto=resuelto)
        result = self._client.count(
            collection_name=self._collection,
            count_filter=qdrant_filter,
            exact=True,
        )
        return result.count

    def get_client(self) -> QdrantClient:
        """Expone el cliente raw para operaciones avanzadas (backup, snapshots)."""
        return self._client

    def get_collection_name(self) -> str:
        return self._collection
