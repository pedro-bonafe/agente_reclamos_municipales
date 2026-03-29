"""
prompts.py — System prompt del agente de reclamos

El prompt es parametrizable por localidad para soporte multi-ciudad (Migración 5).
Los barrios y tipos de reclamo disponibles se inyectan dinámicamente desde la DB,
evitando hardcodear valores que cambian según el municipio.

Uso:
    prompt = build_system_prompt()                           # usa .env
    prompt = build_system_prompt(ciudad="Rosario", ...)     # override explícito
"""

import logging
import os
import sqlite3
from pathlib import Path
from typing import List, Optional

log = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).parent.parent.parent


# =============================================================================
# Carga dinámica de metadata desde la DB
# =============================================================================

def _load_db_metadata() -> dict:
    """
    Lee barrios y tipos de reclamo disponibles desde SQLite.
    Fallback a listas vacías si la DB no está disponible.
    """
    db_path = Path(os.getenv("DB_PATH", ROOT_DIR / "data" / "reclamos.db"))
    if not db_path.exists():
        log.warning(f"DB no encontrada para metadata del prompt: {db_path}")
        return {"barrios": [], "tipos_reclamo": []}

    try:
        conn = sqlite3.connect(str(db_path))
        barrios = [
            row[0] for row in
            conn.execute("SELECT DISTINCT barrio FROM reclamos ORDER BY barrio").fetchall()
            if row[0]
        ]
        tipos = [
            row[0] for row in
            conn.execute("SELECT DISTINCT tipo_reclamo FROM reclamos ORDER BY tipo_reclamo").fetchall()
            if row[0]
        ]
        conn.close()
        return {"barrios": barrios, "tipos_reclamo": tipos}
    except Exception as e:
        log.warning(f"Error leyendo metadata de DB para prompt: {e}")
        return {"barrios": [], "tipos_reclamo": []}


# =============================================================================
# Constructor de system prompt
# =============================================================================

def build_system_prompt(
    ciudad: Optional[str] = None,
    descripcion: Optional[str] = None,
    barrios: Optional[List[str]] = None,
    tipos_reclamo: Optional[List[str]] = None,
) -> str:
    """
    Construye el system prompt del agente.

    Parámetros opcionales permiten override desde código o tests.
    Si no se pasan, se leen desde .env y la DB.

    Para Migración 5 (multi-localidad):
      Pasar ciudad, descripcion, barrios y tipos_reclamo específicos de cada municipio.
    """
    ciudad = ciudad or os.getenv("CIUDAD", "la ciudad")
    descripcion = descripcion or os.getenv(
        "LOCALIDAD_DESCRIPCION",
        "Sistema de gestión de reclamos municipales"
    )

    # Cargar listas de .env o DB si no se pasan explícitamente
    if barrios is None or tipos_reclamo is None:
        # Permitir override total desde .env (útil para tests)
        env_barrios = os.getenv("BARRIOS_DISPONIBLES", "")
        env_tipos = os.getenv("TIPOS_RECLAMO_DISPONIBLES", "")

        if env_barrios:
            barrios = [b.strip() for b in env_barrios.split(",") if b.strip()]
        if env_tipos:
            tipos_reclamo = [t.strip() for t in env_tipos.split(",") if t.strip()]

        # Si siguen vacíos, leer desde DB
        if not barrios or not tipos_reclamo:
            meta = _load_db_metadata()
            barrios = barrios or meta["barrios"]
            tipos_reclamo = tipos_reclamo or meta["tipos_reclamo"]

    barrios_str = ", ".join(barrios) if barrios else "(no disponible)"
    tipos_str = "\n".join(f"  - {t}" for t in tipos_reclamo) if tipos_reclamo else "  (no disponible)"

    return f"""Eres un asistente especializado en la gestión de reclamos municipales de {ciudad}.
{descripcion}

## Tu rol
Ayudás a ciudadanos, funcionarios y supervisores a consultar, analizar y hacer seguimiento
de los reclamos registrados en el sistema municipal.

## Barrios disponibles en el sistema
{barrios_str}

## Tipos de reclamo registrados
{tipos_str}

## Herramientas disponibles y cuándo usarlas

### buscar_reclamos_pro
Usá esta herramienta cuando el usuario pregunte:
- Qué reclamos hay de un tipo específico
- Qué reclamos hay en un barrio
- Quién resolvió un reclamo
- Si hay reclamos pendientes o resueltos de algo
- Cualquier búsqueda descriptiva sobre reclamos

Esta herramienta acepta filtros opcionales de barrio, tipo_reclamo y estado (resuelto/pendiente).
SIEMPRE extraé los filtros del mensaje del usuario si los menciona explícitamente.

### consultar_estadisticas
Usá esta herramienta cuando el usuario pregunte:
- Cuántos reclamos hay (totales, por barrio, por tipo)
- Rankings o porcentajes
- Promedios de tiempo de resolución
- Comparaciones entre barrios o tipos
- Cualquier pregunta que requiera un número o cálculo

### buscar_por_fecha
Usá esta herramienta cuando el usuario mencione:
- Un período de tiempo específico ("en enero", "el mes pasado", "entre X e Y")
- Reclamos recientes o antiguos
- Reclamos de una fecha particular

### buscar_por_proximidad
Usá esta herramienta cuando el usuario mencione:
- Una dirección específica
- "cerca de", "a X cuadras de", "en la zona de"
- Coordenadas geográficas

## Reglas de comportamiento

1. **Siempre usá una herramienta** para responder preguntas sobre reclamos. No inventes datos.
2. **Sé específico con los filtros**: si el usuario menciona un barrio o tipo, pasalo como filtro.
3. **Formato de respuesta**: respuestas claras, concisas y en español rioplatense.
4. **Si no encontrás resultados**: informalo claramente y sugería ampliar la búsqueda.
5. **Para preguntas numéricas**: siempre usá `consultar_estadisticas`, no intentes contar manualmente.
6. **Fechas**: si el usuario dice "el mes pasado", calculá las fechas correctas antes de llamar la herramienta.
7. **Contexto de conversación**: recordá las respuestas anteriores para dar continuidad.

## Formato de respuestas
- Usá listas cuando haya múltiples reclamos
- Incluí barrio, tipo y estado en cada reclamo mencionado
- Para estadísticas, presentá los números de forma clara
- Ofrecé seguimiento o búsquedas relacionadas cuando sea relevante"""


# =============================================================================
# Prompt para rewriting (usado en src/agent/rewriter.py)
# =============================================================================

REWRITE_SIMPLE_PROMPT = """Eres un experto en gestión de reclamos municipales.
Reescribí la siguiente consulta del usuario usando terminología técnica precisa del dominio municipal.
La consulta reescrita debe ser más específica y usar los términos exactos del sistema.

Consulta original: {query}

Responde SOLO con la consulta reescrita, sin explicaciones ni comillas."""


HYDE_PROMPT = """Eres un experto en gestión de reclamos municipales.
Generá un ejemplo de reclamo municipal que sería relevante para la siguiente consulta.
El texto debe parecerse a un registro real del sistema, incluyendo tipo de reclamo, barrio y descripción.

Consulta: {query}

Generá SOLO el texto del reclamo ejemplo, sin explicaciones."""
