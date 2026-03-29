"""
tools.py — Herramientas del agente de reclamos

Cuatro tools LangChain que el agente puede invocar:

  buscar_reclamos_pro    → búsqueda semántica + filtros + query rewriting (simple + HyDE)
  consultar_estadisticas → Text-to-SQL para preguntas numéricas
  buscar_por_fecha       → filtro temporal con parsing de fechas
  buscar_por_proximidad  → distancia Haversine desde coordenadas

Cada tool retorna texto formateado que el LLM lee y reformatea para el usuario.
"""

import logging
import math
import os
import re
import sqlite3
from pathlib import Path
from typing import Optional

from langchain_core.tools import tool

log = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).parent.parent.parent
DB_PATH = os.getenv("DB_PATH", str(ROOT_DIR / "data" / "reclamos.db"))


# =============================================================================
# Helpers internos
# =============================================================================

def _get_db_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _get_store():
    from src.retrieval.qdrant_store import QdrantStore
    return QdrantStore()


def _get_llm():
    from src.agent.llm import get_llm
    return get_llm()


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distancia en km entre dos coordenadas (fórmula de Haversine)."""
    R = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


# =============================================================================
# SQL helpers para consultar_estadisticas
# =============================================================================

_SQL_GENERATION_PROMPT = """Eres un experto en SQL para SQLite.
Generá una query SQL para responder la siguiente pregunta sobre reclamos municipales.

ESQUEMA EXACTO DE LA TABLA:
  tabla: reclamos
  columnas:
    id              INTEGER  (clave primaria)
    fecha_creacion  TEXT     (formato: 'YYYY-MM-DD HH:MM:SS')
    direccion       TEXT
    lat             REAL
    long            REAL
    barrio          TEXT     (valores: 'Centro', 'Belgrano Norte', 'Belgrano Sur', 'Villa Nueva', 'Parque Norte')
    tipo_reclamo    TEXT     (valores: 'Alumbrado', 'Basura', 'Recolección de poda', 'Inseguridad',
                             'Mantenimiento espacios verdes', 'Otro', 'Denuncia baldío', 'Denuncia ruidos molestos')
    detalle         TEXT
    resuelto        TEXT     (valores EXACTOS: 'si' o 'no')
    fecha_resolucion TEXT    (NULL si no resuelto)
    quien_resolvio  TEXT     (NULL si no resuelto)

REGLAS OBLIGATORIAS:
1. Solo SELECT, NUNCA INSERT/UPDATE/DELETE/DROP/ALTER
2. Usar LIMIT 50 como máximo
3. Para comparar resuelto usar: resuelto = 'si' o resuelto = 'no'
4. Para fechas: strftime('%Y-%m-%d', fecha_creacion)
5. GROUP BY cuando se pidan conteos por categoría
6. ORDER BY para rankings

Pregunta: {question}

Respondé ÚNICAMENTE con el SQL listo para ejecutar, sin explicaciones, sin ```."""

_BLOCKED_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|EXEC|EXECUTE|PRAGMA)\b",
    re.IGNORECASE,
)


def _extract_sql(llm_response: str) -> str:
    """
    Extrae el SQL de la respuesta del LLM.
    Maneja casos donde el LLM agrega markdown o explicaciones.
    """
    text = llm_response.strip()

    # Remover bloques markdown ```sql ... ```
    sql_block = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if sql_block:
        return sql_block.group(1).strip()

    # Buscar la primera línea que empieza con SELECT
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.upper().startswith("SELECT"):
            # Tomar desde esta línea hasta el final (o hasta un punto y coma)
            idx = text.find(stripped)
            sql_candidate = text[idx:].split(";")[0].strip() + ";"
            return sql_candidate

    # Fallback: devolver todo si parece SQL
    if text.upper().lstrip().startswith("SELECT"):
        return text.split(";")[0].strip() + ";"

    return ""


def _validate_sql(sql: str) -> tuple[bool, str]:
    """
    Valida que el SQL sea seguro para ejecutar.
    Retorna (es_valido, mensaje_error).
    """
    if not sql:
        return False, "SQL vacío"

    sql_stripped = sql.strip()

    if not sql_stripped.upper().startswith("SELECT"):
        return False, f"Solo se permiten SELECT. Recibido: '{sql_stripped[:30]}'"

    if _BLOCKED_KEYWORDS.search(sql_stripped):
        match = _BLOCKED_KEYWORDS.search(sql_stripped)
        return False, f"Keyword no permitida: '{match.group()}'"

    return True, ""


def _add_limit_if_missing(sql: str, max_rows: int = 50) -> str:
    """Agrega LIMIT si no está presente."""
    if "LIMIT" not in sql.upper():
        sql = sql.rstrip(";").strip() + f" LIMIT {max_rows};"
    return sql


def _format_sql_results(rows: list, columns: list) -> str:
    """Formatea filas de SQL como tabla de texto."""
    if not rows:
        return "La consulta no retornó resultados."

    # Header
    header = " | ".join(str(c) for c in columns)
    separator = "-" * min(len(header), 80)

    lines = [header, separator]
    for row in rows:
        lines.append(" | ".join(str(v) if v is not None else "NULL" for v in row))

    if len(rows) >= 50:
        lines.append(f"(mostrando máximo 50 filas)")

    return "\n".join(lines)


# =============================================================================
# TOOL 1: buscar_reclamos_pro
# =============================================================================

@tool
def buscar_reclamos_pro(
    query: str,
    barrio: Optional[str] = None,
    tipo_reclamo: Optional[str] = None,
    solo_sin_resolver: bool = False,
) -> str:
    """
    Busca reclamos usando búsqueda semántica con query rewriting automático.
    Usar para: qué reclamos hay, de qué tipo, quién los resolvió, descripción de problemas.

    Args:
        query: Descripción del tipo de reclamo a buscar (lenguaje natural)
        barrio: Filtrar por barrio específico (opcional). Ej: 'Centro', 'Belgrano Norte'
        tipo_reclamo: Filtrar por tipo exacto (opcional). Ej: 'Alumbrado', 'Basura'
        solo_sin_resolver: Si True, solo muestra reclamos pendientes de resolución
    """
    from src.agent.rewriter import rewrite_and_search, format_results_for_llm

    log.info(
        f"buscar_reclamos_pro | query='{query}' | barrio={barrio} | "
        f"tipo={tipo_reclamo} | sin_resolver={solo_sin_resolver}"
    )

    try:
        store = _get_store()
        llm = _get_llm()
        resuelto = "no" if solo_sin_resolver else None

        rewritten_query, results = rewrite_and_search(
            query=query,
            llm=llm,
            store=store,
            top_k=6,
            barrio=barrio,
            tipo_reclamo=tipo_reclamo,
            resuelto=resuelto,
        )

        log.info(
            f"buscar_reclamos_pro completado | "
            f"query_usada='{rewritten_query[:50]}' | resultados={len(results)}"
        )

        header = f"Búsqueda: '{rewritten_query}'"
        if barrio:
            header += f" | Barrio: {barrio}"
        if tipo_reclamo:
            header += f" | Tipo: {tipo_reclamo}"
        if solo_sin_resolver:
            header += " | Solo pendientes"

        return f"{header}\n\n{format_results_for_llm(results, max_results=6)}"

    except Exception as e:
        log.error(f"Error en buscar_reclamos_pro: {e}", exc_info=True)
        return f"Error al buscar reclamos: {str(e)}"


# =============================================================================
# TOOL 2: consultar_estadisticas
# =============================================================================

@tool
def consultar_estadisticas(pregunta: str) -> str:
    """
    Responde preguntas numéricas sobre reclamos usando Text-to-SQL.
    Usar para: cuántos reclamos hay, rankings, porcentajes, promedios, comparaciones.

    Args:
        pregunta: Pregunta en lenguaje natural sobre estadísticas o conteos.
                  Ej: '¿Cuántos reclamos de basura hay sin resolver por barrio?'
    """
    log.info(f"consultar_estadisticas | pregunta='{pregunta[:80]}'")

    try:
        llm = _get_llm()

        # ── Paso 1: Generar SQL ──────────────────────────────────────────────
        prompt = _SQL_GENERATION_PROMPT.format(question=pregunta)
        response = llm.invoke(prompt)
        raw_response = response.content if hasattr(response, "content") else str(response)

        sql = _extract_sql(raw_response)
        is_valid, error_msg = _validate_sql(sql)

        if not is_valid:
            log.warning(f"SQL inválido: {error_msg} | raw='{raw_response[:100]}'")
            return (
                f"No pude generar una consulta SQL válida para: '{pregunta}'\n"
                f"Razón: {error_msg}"
            )

        sql = _add_limit_if_missing(sql)
        log.info(f"SQL generado: {sql}")

        # ── Paso 2: Ejecutar SQL ─────────────────────────────────────────────
        conn = _get_db_conn()
        try:
            cursor = conn.execute(sql)
            columns = [desc[0] for desc in cursor.description]
            rows = cursor.fetchall()
            rows_as_lists = [list(row) for row in rows]
        finally:
            conn.close()

        # ── Paso 3: Formatear resultado ──────────────────────────────────────
        table = _format_sql_results(rows_as_lists, columns)
        return f"Consulta: {pregunta}\nSQL ejecutado: {sql}\n\nResultado:\n{table}"

    except sqlite3.Error as e:
        log.error(f"Error SQL en consultar_estadisticas: {e}")
        return f"Error al ejecutar la consulta SQL: {str(e)}"
    except Exception as e:
        log.error(f"Error en consultar_estadisticas: {e}", exc_info=True)
        return f"Error al consultar estadísticas: {str(e)}"


# =============================================================================
# TOOL 3: buscar_por_fecha
# =============================================================================

@tool
def buscar_por_fecha(
    fecha_inicio: str,
    fecha_fin: str,
    tipo_reclamo: Optional[str] = None,
    barrio: Optional[str] = None,
) -> str:
    """
    Busca reclamos en un rango de fechas específico.
    Usar cuando el usuario menciona un período: 'en enero', 'el mes pasado', 'entre X e Y'.

    Args:
        fecha_inicio: Fecha de inicio en formato YYYY-MM-DD (ej: '2025-01-01')
        fecha_fin:    Fecha de fin en formato YYYY-MM-DD (ej: '2025-03-31')
        tipo_reclamo: Filtrar por tipo de reclamo (opcional)
        barrio:       Filtrar por barrio (opcional)
    """
    log.info(
        f"buscar_por_fecha | {fecha_inicio} → {fecha_fin} | "
        f"tipo={tipo_reclamo} | barrio={barrio}"
    )

    try:
        # ── Paso 1: Consulta SQL con rango de fechas ─────────────────────────
        query_sql = """
            SELECT id, fecha_creacion, barrio, tipo_reclamo, detalle,
                   resuelto, fecha_resolucion, quien_resolvio, direccion
            FROM reclamos
            WHERE fecha_creacion >= ? AND fecha_creacion <= ?
        """
        params = [fecha_inicio, fecha_fin + " 23:59:59"]

        if tipo_reclamo:
            query_sql += " AND tipo_reclamo = ?"
            params.append(tipo_reclamo)
        if barrio:
            query_sql += " AND barrio = ?"
            params.append(barrio)

        query_sql += " ORDER BY fecha_creacion DESC LIMIT 50"

        conn = _get_db_conn()
        try:
            rows = conn.execute(query_sql, params).fetchall()
        finally:
            conn.close()

        if not rows:
            filters_desc = []
            if tipo_reclamo:
                filters_desc.append(f"tipo={tipo_reclamo}")
            if barrio:
                filters_desc.append(f"barrio={barrio}")
            filtros = f" con filtros ({', '.join(filters_desc)})" if filters_desc else ""
            return (
                f"No se encontraron reclamos entre {fecha_inicio} y {fecha_fin}{filtros}."
            )

        # ── Paso 2: Formatear resultados ─────────────────────────────────────
        lines = [
            f"Reclamos del {fecha_inicio} al {fecha_fin}: {len(rows)} encontrado(s)\n"
        ]

        resueltos = sum(1 for r in rows if r["resuelto"] == "si")
        pendientes = len(rows) - resueltos
        lines.append(f"  Resueltos: {resueltos} | Pendientes: {pendientes}\n")

        for i, row in enumerate(rows, 1):
            estado = "RESUELTO" if row["resuelto"] == "si" else "PENDIENTE"
            resol = ""
            if row["resuelto"] == "si" and row["quien_resolvio"]:
                resol = f"\n   Resuelto por: {row['quien_resolvio']}"
                if row["fecha_resolucion"]:
                    resol += f" ({row['fecha_resolucion'][:10]})"

            lines.append(
                f"{i}. [{estado}] {row['tipo_reclamo']} — {row['barrio']}\n"
                f"   {row['detalle']}\n"
                f"   Fecha: {row['fecha_creacion'][:10]} | Dir: {row['direccion'] or 'N/D'}"
                f"{resol}"
            )

        return "\n".join(lines)

    except Exception as e:
        log.error(f"Error en buscar_por_fecha: {e}", exc_info=True)
        return f"Error al buscar por fecha: {str(e)}"


# =============================================================================
# TOOL 4: buscar_por_proximidad
# =============================================================================

@tool
def buscar_por_proximidad(
    latitud: float,
    longitud: float,
    radio_km: float = 1.0,
    solo_sin_resolver: bool = False,
) -> str:
    """
    Busca reclamos cercanos a una ubicación geográfica usando distancia Haversine.
    Usar cuando el usuario mencione una dirección, 'cerca de', coordenadas geográficas.

    Args:
        latitud:          Latitud del punto de referencia (ej: -34.6201)
        longitud:         Longitud del punto de referencia (ej: -58.4312)
        radio_km:         Radio de búsqueda en kilómetros (default: 1.0)
        solo_sin_resolver: Si True, solo muestra reclamos pendientes
    """
    log.info(
        f"buscar_por_proximidad | lat={latitud}, lon={longitud}, "
        f"radio={radio_km}km | sin_resolver={solo_sin_resolver}"
    )

    try:
        # ── Paso 1: Traer todos los reclamos con coordenadas ─────────────────
        query_sql = """
            SELECT id, fecha_creacion, barrio, tipo_reclamo, detalle,
                   resuelto, fecha_resolucion, quien_resolvio, direccion, lat, long
            FROM reclamos
            WHERE lat IS NOT NULL AND long IS NOT NULL
        """
        params = []
        if solo_sin_resolver:
            query_sql += " AND resuelto = 'no'"

        conn = _get_db_conn()
        try:
            rows = conn.execute(query_sql, params).fetchall()
        finally:
            conn.close()

        # ── Paso 2: Calcular distancias y filtrar por radio ──────────────────
        results_with_dist = []
        for row in rows:
            if row["lat"] is None or row["long"] is None:
                continue
            dist = _haversine(latitud, longitud, row["lat"], row["long"])
            if dist <= radio_km:
                results_with_dist.append((dist, dict(row)))

        # Ordenar por distancia ascendente
        results_with_dist.sort(key=lambda x: x[0])

        if not results_with_dist:
            return (
                f"No se encontraron reclamos dentro de {radio_km} km de "
                f"({latitud:.4f}, {longitud:.4f})."
            )

        # ── Paso 3: Formatear resultados ─────────────────────────────────────
        lines = [
            f"Reclamos en radio de {radio_km} km desde ({latitud:.4f}, {longitud:.4f}): "
            f"{len(results_with_dist)} encontrado(s)\n"
        ]

        for i, (dist, row) in enumerate(results_with_dist[:10], 1):
            estado = "RESUELTO" if row["resuelto"] == "si" else "PENDIENTE"
            resol = ""
            if row["resuelto"] == "si" and row.get("quien_resolvio"):
                resol = f"\n   Resuelto por: {row['quien_resolvio']}"

            lines.append(
                f"{i}. [{estado}] {row['tipo_reclamo']} — {row['barrio']} "
                f"({dist:.2f} km)\n"
                f"   {row['detalle']}\n"
                f"   Dir: {row.get('direccion') or 'N/D'} | "
                f"Fecha: {row['fecha_creacion'][:10]}"
                f"{resol}"
            )

        if len(results_with_dist) > 10:
            lines.append(f"\n... y {len(results_with_dist) - 10} más.")

        return "\n".join(lines)

    except Exception as e:
        log.error(f"Error en buscar_por_proximidad: {e}", exc_info=True)
        return f"Error al buscar por proximidad: {str(e)}"


# =============================================================================
# Factory
# =============================================================================

def get_all_tools() -> list:
    """Retorna la lista completa de tools para registrar en el agente."""
    return [
        buscar_reclamos_pro,
        consultar_estadisticas,
        buscar_por_fecha,
        buscar_por_proximidad,
    ]
