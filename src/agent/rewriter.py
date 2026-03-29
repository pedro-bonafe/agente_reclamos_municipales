"""
rewriter.py — Query Rewriting para mejorar la búsqueda semántica

Implementa dos estrategias que se combinan en pipeline:

  1. Simple Rewrite:
     Usuario: "hay problemas con la luz"
     → Rewritten: "Reclamos de alumbrado público deficiente en la vía pública"

  2. HyDE (Hypothetical Document Embeddings):
     En lugar de embeder la query, generamos un documento hipotético
     que *respondería* a la query, lo embebemos y buscamos por similitud
     con ese documento. Funciona mejor cuando la query es vaga o corta.

     Query: "reclamos sin resolver en Centro"
     → Hypo doc: "Luminaria apagada en Av. Corrientes esquina San Martín.
                  Barrio Centro. Estado: pendiente. Hace 5 días sin luz."
     → embed(hypo_doc) → búsqueda vectorial

Pipeline completo (rewrite_and_search):
  query → simple_rewrite → search(top_k)
        → if top_score < threshold → HyDE → search_by_vector
        → return best results
"""

import logging
from typing import List, Optional, Tuple

from src.agent.prompts import REWRITE_SIMPLE_PROMPT, HYDE_PROMPT
from src.retrieval.qdrant_store import QdrantStore, SearchResult

log = logging.getLogger(__name__)

# Si el mejor score tras simple_rewrite es menor a esto, activamos HyDE
HYDE_FALLBACK_THRESHOLD = 0.40


# =============================================================================
# Simple Rewrite
# =============================================================================

def simple_rewrite(query: str, llm) -> str:
    """
    Reformula la query usando vocabulario técnico del dominio municipal.
    En caso de error retorna la query original (fail-safe).
    """
    try:
        prompt = REWRITE_SIMPLE_PROMPT.format(query=query)
        response = llm.invoke(prompt)
        content = response.content if hasattr(response, "content") else str(response)
        rewritten = content.strip().strip('"').strip("'").split("\n")[0].strip()

        # Validar que el resultado no está vacío o es idéntico
        if not rewritten or len(rewritten) < 3:
            log.debug(f"Rewrite vacío, usando query original.")
            return query

        log.debug(f"Simple rewrite: '{query[:50]}' → '{rewritten[:60]}'")
        return rewritten

    except Exception as e:
        log.warning(f"Error en simple_rewrite: {e}. Usando query original.")
        return query


# =============================================================================
# HyDE — Hypothetical Document Embedding
# =============================================================================

def hyde_embed(query: str, llm, embedder) -> List[float]:
    """
    Genera un documento hipotético relevante a la query y retorna su embedding.
    Si falla, retorna el embedding de la query original (fail-safe).
    """
    try:
        prompt = HYDE_PROMPT.format(query=query)
        response = llm.invoke(prompt)
        hypo_doc = response.content if hasattr(response, "content") else str(response)
        hypo_doc = hypo_doc.strip()

        if not hypo_doc or len(hypo_doc) < 10:
            log.debug("HyDE doc vacío, usando embedding de query.")
            return embedder.embed_one(query)

        log.debug(f"HyDE doc: '{hypo_doc[:80]}...'")
        return embedder.embed_one(hypo_doc)

    except Exception as e:
        log.warning(f"Error en hyde_embed: {e}. Usando embedding de query original.")
        return embedder.embed_one(query)


# =============================================================================
# Pipeline completo
# =============================================================================

def rewrite_and_search(
    query: str,
    llm,
    store: QdrantStore,
    top_k: int = 5,
    barrio: Optional[str] = None,
    tipo_reclamo: Optional[str] = None,
    resuelto: Optional[str] = None,
    score_threshold: float = 0.0,
) -> Tuple[str, List[SearchResult]]:
    """
    Pipeline: query → rewriter → retriever → resultados

    Flujo:
      1. simple_rewrite: reformula la query con vocabulario del dominio
      2. hybrid_search con la query reescrita
      3. Si top score < HYDE_FALLBACK_THRESHOLD → fallback a HyDE
      4. Retorna (query_utilizada, resultados)

    Returns:
        Tuple[str, List[SearchResult]]:
          - La query efectivamente usada en la búsqueda (para logging)
          - Los resultados ordenados por relevancia
    """
    from src.retrieval.embeddings import get_embedder

    # ── Paso 1: Simple rewrite ──────────────────────────────────────────────
    rewritten = simple_rewrite(query, llm)

    # ── Paso 2: Búsqueda semántica con query reescrita ──────────────────────
    results = store.hybrid_search(
        query=rewritten,
        top_k=top_k,
        barrio=barrio,
        tipo_reclamo=tipo_reclamo,
        resuelto=resuelto,
        score_threshold=score_threshold,
    )

    # ── Paso 3: Fallback HyDE si los resultados son pobres ──────────────────
    top_score = results[0].score if results else 0.0
    used_hyde = False

    if top_score < HYDE_FALLBACK_THRESHOLD:
        log.info(
            f"Activando HyDE (score={top_score:.3f} < {HYDE_FALLBACK_THRESHOLD}) "
            f"| query='{query[:40]}'"
        )
        embedder = get_embedder()
        hyde_vector = hyde_embed(query, llm, embedder)

        # Construir filtro Qdrant para HyDE
        qdrant_filter = store._build_filter(
            barrio=barrio,
            tipo_reclamo=tipo_reclamo,
            resuelto=resuelto,
        )
        hyde_results = store.search_by_vector(
            vector=hyde_vector,
            top_k=top_k,
            qdrant_filter=qdrant_filter,
        )

        # Usar HyDE si mejora el score
        if hyde_results:
            hyde_top = hyde_results[0].score
            if hyde_top > top_score:
                log.info(f"HyDE mejora: {top_score:.3f} → {hyde_top:.3f}")
                results = hyde_results
                used_hyde = True

    query_label = f"[HyDE] {query}" if used_hyde else rewritten
    return query_label, results


# =============================================================================
# Utilidades de formateo para las tools
# =============================================================================

def format_results_for_llm(
    results: List[SearchResult],
    max_results: int = 5,
    include_score: bool = False,
) -> str:
    """
    Formatea los resultados de búsqueda como texto para el LLM.
    Cada resultado en formato compacto y legible.
    """
    if not results:
        return "No se encontraron reclamos que coincidan con la búsqueda."

    lines = [f"Se encontraron {len(results)} reclamo(s):\n"]
    for i, r in enumerate(results[:max_results], 1):
        score_str = f" [sim={r.score:.2f}]" if include_score else ""
        estado = "RESUELTO" if r.resuelto == "si" else "PENDIENTE"
        resolucion = ""
        if r.resuelto == "si" and r.quien_resolvio:
            resolucion = f"\n   Resuelto por: {r.quien_resolvio}"
            if r.fecha_resolucion:
                resolucion += f" ({r.fecha_resolucion[:10]})"

        lines.append(
            f"{i}. [{estado}]{score_str} {r.tipo_reclamo} — {r.barrio}\n"
            f"   Dirección: {r.direccion or 'N/D'}\n"
            f"   Detalle: {r.detalle}\n"
            f"   Fecha: {r.fecha_creacion[:10] if r.fecha_creacion else 'N/D'}"
            f"{resolucion}"
        )

    if len(results) > max_results:
        lines.append(f"\n... y {len(results) - max_results} resultado(s) más.")

    return "\n".join(lines)
