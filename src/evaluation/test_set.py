"""
test_set.py — Test set de evaluación del agente

20 preguntas en 4 categorías, diseñadas con los datos de reclamos_sinteticos.csv:
  - Búsqueda semántica     (5 preguntas) → tool: buscar_reclamos_pro
  - Estadísticas/SQL       (5 preguntas) → tool: consultar_estadisticas
  - Búsqueda por fecha     (5 preguntas) → tool: buscar_por_fecha
  - Búsqueda por proximidad (5 preguntas) → tool: buscar_por_proximidad

Cada caso tiene:
  input            : pregunta del usuario (texto libre)
  expected_tool    : nombre exacto de la tool esperada (None si es FAQ/conversacional)
  expected_contains: lista de strings que deben aparecer en la respuesta (case-insensitive)
  ground_truth     : respuesta de referencia para calcular answer relevance
  category         : categoría del test
  difficulty       : "easy" | "medium" | "hard"
"""

from typing import List, Optional
from dataclasses import dataclass, field


@dataclass
class TestCase:
    id: str
    input: str
    expected_tool: Optional[str]
    expected_contains: List[str]
    ground_truth: str
    category: str
    difficulty: str = "medium"


# =============================================================================
# Test set completo
# =============================================================================

TEST_SET: List[TestCase] = [

    # ─────────────────────────────────────────────────────────────────────────
    # CATEGORÍA 1 — Búsqueda semántica (buscar_reclamos_pro)
    # ─────────────────────────────────────────────────────────────────────────

    TestCase(
        id="sem-01",
        input="hay problemas con la luz en el barrio Centro?",
        expected_tool="buscar_reclamos_pro",
        expected_contains=["alumbrado", "Centro"],
        ground_truth=(
            "Sí, hay reclamos de Alumbrado registrados en el barrio Centro. "
            "Algunos están resueltos y otros pendientes."
        ),
        category="semantica",
        difficulty="easy",
    ),
    TestCase(
        id="sem-02",
        input="reclamos de basura pendientes en Belgrano Norte",
        expected_tool="buscar_reclamos_pro",
        expected_contains=["basura", "Belgrano Norte"],
        ground_truth=(
            "Hay reclamos de Basura sin resolver en Belgrano Norte. "
            "Se listan los detalles de cada reclamo con su fecha de creación."
        ),
        category="semantica",
        difficulty="easy",
    ),
    TestCase(
        id="sem-03",
        input="problemas de seguridad que no se resolvieron",
        expected_tool="buscar_reclamos_pro",
        expected_contains=["inseguridad", "sin resolver"],
        ground_truth=(
            "Los reclamos de Inseguridad sin resolver incluyen situaciones reportadas "
            "en distintos barrios del municipio."
        ),
        category="semantica",
        difficulty="medium",
    ),
    TestCase(
        id="sem-04",
        input="espacios verdes en mal estado en Villa Nueva",
        expected_tool="buscar_reclamos_pro",
        expected_contains=["espacios verdes", "Villa Nueva"],
        ground_truth=(
            "Hay reclamos de Mantenimiento espacios verdes en Villa Nueva. "
            "Se detallan los pendientes y los resueltos."
        ),
        category="semantica",
        difficulty="medium",
    ),
    TestCase(
        id="sem-05",
        input="luminarias apagadas que tardaron más de 5 días en resolverse",
        expected_tool="buscar_reclamos_pro",
        expected_contains=["alumbrado"],
        ground_truth=(
            "Se encontraron reclamos de Alumbrado que fueron resueltos. "
            "El tiempo de resolución varía según el caso."
        ),
        category="semantica",
        difficulty="hard",
    ),

    # ─────────────────────────────────────────────────────────────────────────
    # CATEGORÍA 2 — Estadísticas / SQL (consultar_estadisticas)
    # ─────────────────────────────────────────────────────────────────────────

    TestCase(
        id="sql-01",
        input="cuántos reclamos hay sin resolver por barrio?",
        expected_tool="consultar_estadisticas",
        expected_contains=["Centro", "Belgrano"],
        ground_truth=(
            "Los reclamos sin resolver por barrio son: Centro tiene el mayor número, "
            "seguido de Belgrano Norte, Belgrano Sur, Villa Nueva y Parque Norte."
        ),
        category="estadisticas",
        difficulty="easy",
    ),
    TestCase(
        id="sql-02",
        input="cuál es el tipo de reclamo más frecuente?",
        expected_tool="consultar_estadisticas",
        expected_contains=["alumbrado", "basura"],
        ground_truth=(
            "El tipo de reclamo más frecuente es Alumbrado, seguido de Basura "
            "y Recolección de poda."
        ),
        category="estadisticas",
        difficulty="easy",
    ),
    TestCase(
        id="sql-03",
        input="cuántos reclamos resolvió cada encargado?",
        expected_tool="consultar_estadisticas",
        expected_contains=["quien_resolvio"],
        ground_truth=(
            "Se lista el número de reclamos resueltos por cada encargado. "
            "El encargado con más resoluciones es quien_resolvio1 o similar."
        ),
        category="estadisticas",
        difficulty="medium",
    ),
    TestCase(
        id="sql-04",
        input="porcentaje de reclamos resueltos en total",
        expected_tool="consultar_estadisticas",
        expected_contains=["%", "resuelto"],
        ground_truth=(
            "El porcentaje de reclamos resueltos es aproximadamente el 75% del total, "
            "con 48 de 64 reclamos marcados como resueltos."
        ),
        category="estadisticas",
        difficulty="medium",
    ),
    TestCase(
        id="sql-05",
        input="cuántos reclamos de recolección de poda están pendientes en cada barrio?",
        expected_tool="consultar_estadisticas",
        expected_contains=["poda", "barrio"],
        ground_truth=(
            "Los reclamos de Recolección de poda pendientes se distribuyen entre "
            "los distintos barrios del municipio."
        ),
        category="estadisticas",
        difficulty="hard",
    ),

    # ─────────────────────────────────────────────────────────────────────────
    # CATEGORÍA 3 — Búsqueda por fecha (buscar_por_fecha)
    # ─────────────────────────────────────────────────────────────────────────

    TestCase(
        id="fecha-01",
        input="reclamos registrados en enero de 2025",
        expected_tool="buscar_por_fecha",
        expected_contains=["enero", "2025"],
        ground_truth=(
            "Se muestran los reclamos registrados entre el 1 y el 31 de enero de 2025, "
            "con su tipo, barrio y estado de resolución."
        ),
        category="fecha",
        difficulty="easy",
    ),
    TestCase(
        id="fecha-02",
        input="qué reclamos hubo en marzo 2025?",
        expected_tool="buscar_por_fecha",
        expected_contains=["marzo", "2025"],
        ground_truth=(
            "En marzo de 2025 se registraron reclamos de distintos tipos y barrios. "
            "Se detallan los pendientes y los resueltos."
        ),
        category="fecha",
        difficulty="easy",
    ),
    TestCase(
        id="fecha-03",
        input="reclamos de alumbrado en el primer trimestre de 2025",
        expected_tool="buscar_por_fecha",
        expected_contains=["alumbrado", "2025"],
        ground_truth=(
            "Durante el primer trimestre de 2025 (enero-marzo) se registraron "
            "reclamos de Alumbrado en distintos barrios."
        ),
        category="fecha",
        difficulty="medium",
    ),
    TestCase(
        id="fecha-04",
        input="cuántos reclamos de basura entraron entre el 15 de febrero y el 15 de marzo 2025?",
        expected_tool="buscar_por_fecha",
        expected_contains=["basura"],
        ground_truth=(
            "En el período del 15/02/2025 al 15/03/2025 se registraron reclamos de Basura. "
            "Se indica cuántos se resolvieron en ese lapso."
        ),
        category="fecha",
        difficulty="hard",
    ),
    TestCase(
        id="fecha-05",
        input="reclamos sin resolver en Villa Nueva durante abril 2025",
        expected_tool="buscar_por_fecha",
        expected_contains=["Villa Nueva", "2025"],
        ground_truth=(
            "Los reclamos sin resolver en Villa Nueva durante abril de 2025 "
            "incluyen distintos tipos de problemas municipales."
        ),
        category="fecha",
        difficulty="hard",
    ),

    # ─────────────────────────────────────────────────────────────────────────
    # CATEGORÍA 4 — Búsqueda por proximidad (buscar_por_proximidad)
    # ─────────────────────────────────────────────────────────────────────────

    TestCase(
        id="prox-01",
        input="hay reclamos cerca de latitud -34.6037, longitud -58.3816?",
        expected_tool="buscar_por_proximidad",
        expected_contains=["km", "reclamo"],
        ground_truth=(
            "Sí, hay reclamos cercanos a esas coordenadas dentro de un radio de 1 km. "
            "Se listan ordenados por distancia."
        ),
        category="proximidad",
        difficulty="easy",
    ),
    TestCase(
        id="prox-02",
        input="reclamos a menos de 500 metros de lat -34.605, lon -58.380",
        expected_tool="buscar_por_proximidad",
        expected_contains=["km", "reclamo"],
        ground_truth=(
            "Se encontraron reclamos dentro de un radio de 0.5 km de las coordenadas indicadas. "
            "Se ordenan por distancia ascendente."
        ),
        category="proximidad",
        difficulty="easy",
    ),
    TestCase(
        id="prox-03",
        input="problemas sin resolver cerca de -34.602, -58.385 en un radio de 2 km",
        expected_tool="buscar_por_proximidad",
        expected_contains=["sin resolver", "km"],
        ground_truth=(
            "Los reclamos pendientes dentro de 2 km de esas coordenadas son varios. "
            "Se muestran ordenados por distancia."
        ),
        category="proximidad",
        difficulty="medium",
    ),
    TestCase(
        id="prox-04",
        input="reclamos de alumbrado sin resolver cerca de coordenadas -34.610, -58.375",
        expected_tool="buscar_por_proximidad",
        expected_contains=["alumbrado"],
        ground_truth=(
            "Los reclamos de Alumbrado sin resolver próximos a esas coordenadas "
            "se listan con su distancia y detalles."
        ),
        category="proximidad",
        difficulty="medium",
    ),
    TestCase(
        id="prox-05",
        input="cuántos reclamos hay en un radio de 1.5 km de lat -34.598, lon -58.392?",
        expected_tool="buscar_por_proximidad",
        expected_contains=["km", "reclamo"],
        ground_truth=(
            "Dentro de un radio de 1.5 km de esas coordenadas hay múltiples reclamos "
            "de distintos tipos y estados."
        ),
        category="proximidad",
        difficulty="hard",
    ),
]


# =============================================================================
# Helpers
# =============================================================================

def get_test_set(category: str = None, difficulty: str = None) -> List[TestCase]:
    """Filtra el test set por categoría y/o dificultad."""
    result = TEST_SET
    if category:
        result = [t for t in result if t.category == category]
    if difficulty:
        result = [t for t in result if t.difficulty == difficulty]
    return result


def get_categories() -> List[str]:
    return list({t.category for t in TEST_SET})


def summary() -> dict:
    cats = get_categories()
    return {
        "total": len(TEST_SET),
        "by_category": {c: len(get_test_set(category=c)) for c in sorted(cats)},
        "by_difficulty": {
            d: len(get_test_set(difficulty=d))
            for d in ["easy", "medium", "hard"]
        },
    }
