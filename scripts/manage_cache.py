"""
manage_cache.py — Gestión del FAQ Cache

Comandos:
  python scripts/manage_cache.py stats           # Estadísticas del cache
  python scripts/manage_cache.py list            # Listar entradas (top 20)
  python scripts/manage_cache.py clear           # Borrar todo el cache
  python scripts/manage_cache.py clear-expired   # Borrar solo los expirados
  python scripts/manage_cache.py warm            # Pre-cargar preguntas frecuentes
  python scripts/manage_cache.py test            # Test de similitud semántica
"""

import argparse
import logging
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))

env_path = ROOT_DIR / ".env"
if env_path.exists():
    from dotenv import load_dotenv
    load_dotenv(env_path)

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("manage_cache")


# =============================================================================
# Preguntas frecuentes para warm-up del cache
# Ajustar según el municipio real (preparado para Migración 5)
# =============================================================================

WARM_QUERIES = [
    {
        "query": "cuantos reclamos hay en total",
        "response": (
            "Para consultar el total de reclamos actualizados, usá la opción de estadísticas. "
            "El sistema cuenta con reclamos de Alumbrado, Basura, Recolección de poda, Inseguridad, "
            "Mantenimiento espacios verdes, y otros tipos distribuidos en los barrios del municipio."
        ),
    },
    {
        "query": "como hago un reclamo",
        "response": (
            "Para registrar un nuevo reclamo municipal podés: \n"
            "1. Acercarte a la oficina municipal con tu DNI\n"
            "2. Llamar al número de atención ciudadana\n"
            "3. Ingresar al portal web del municipio\n"
            "El reclamo requiere: dirección exacta, tipo de problema y descripción detallada."
        ),
    },
    {
        "query": "cuanto tarda en resolverse un reclamo",
        "response": (
            "El tiempo de resolución varía según el tipo de reclamo:\n"
            "- Alumbrado: 2-5 días hábiles\n"
            "- Basura/Recolección: 1-3 días hábiles\n"
            "- Mantenimiento espacios verdes: 5-10 días hábiles\n"
            "- Inseguridad: se deriva a las fuerzas de seguridad inmediatamente\n"
            "Podés consultar el estado de tu reclamo en cualquier momento."
        ),
    },
    {
        "query": "cuales son los barrios que cubre el sistema",
        "response": (
            "El sistema de reclamos municipales cubre los siguientes barrios: "
            "Centro, Belgrano Norte, Belgrano Sur, Villa Nueva y Parque Norte. "
            "Para agregar nuevas zonas contactar a la administración municipal."
        ),
    },
    {
        "query": "quien resuelve los reclamos de alumbrado",
        "response": (
            "Los reclamos de alumbrado son atendidos por el equipo de mantenimiento de luminarias: "
            "encargado_alumbrado1 y encargado_alumbrado2. "
            "Cubren toda la ciudad con guardia diurna y nocturna."
        ),
    },
]


# =============================================================================
# Comandos
# =============================================================================

def cmd_stats(cache):
    stats = cache.stats()
    print("\n" + "=" * 50)
    print("  FAQ CACHE — ESTADÍSTICAS")
    print("=" * 50)
    print(f"  Backend:       {stats['backend']}")
    print(f"  Entradas:      {stats['entries']}")
    print(f"  Total hits:    {stats['total_hits']}")
    print(f"  Threshold:     {stats['threshold']}")
    print(f"  TTL (días):    {stats.get('ttl_days', 'N/A')}")

    top = stats.get("top_queries", [])
    if top:
        print("\n  Top consultas cacheadas:")
        for i, q in enumerate(top, 1):
            print(f"    {i}. [{q['hits']} hits] {q['query']}")
    print("=" * 50 + "\n")


def cmd_list(cache):
    import sqlite3
    db_path = os.getenv("DB_PATH", str(ROOT_DIR / "data" / "reclamos.db"))
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """SELECT id, query_normalized, hits, created_at, expires_at
           FROM faq_cache
           ORDER BY hits DESC, created_at DESC
           LIMIT 20"""
    ).fetchall()
    conn.close()

    print(f"\n{'ID':>4} {'Hits':>5}  {'Pregunta':<55} {'Creado'}")
    print("-" * 90)
    for row in rows:
        expires = f" (exp:{row['expires_at'][:10]})" if row['expires_at'] else ""
        print(
            f"{row['id']:>4} {row['hits']:>5}  "
            f"{row['query_normalized'][:55]:<55} "
            f"{row['created_at'][:10]}{expires}"
        )
    print(f"\nTotal: {len(rows)} entradas mostradas\n")


def cmd_clear(cache):
    resp = input("⚠️  Confirmar borrado TOTAL del cache (s/n): ").strip().lower()
    if resp != "s":
        print("Cancelado.")
        return
    import sqlite3
    db_path = os.getenv("DB_PATH", str(ROOT_DIR / "data" / "reclamos.db"))
    conn = sqlite3.connect(db_path)
    deleted = conn.execute("DELETE FROM faq_cache").rowcount
    conn.commit()
    conn.close()
    print(f"Cache borrado: {deleted} entradas eliminadas.")


def cmd_clear_expired(cache):
    deleted = cache.clear_expired()
    if deleted:
        print(f"Entradas expiradas eliminadas: {deleted}")
    else:
        print("No hay entradas expiradas.")


def cmd_warm(cache):
    from src.database.faq_cache import reset_faq_cache
    print(f"Cargando {len(WARM_QUERIES)} preguntas frecuentes al cache...")
    stored = 0
    for item in WARM_QUERIES:
        try:
            cache.store(item["query"], item["response"])
            print(f"  ✓ '{item['query'][:60]}'")
            stored += 1
        except Exception as e:
            print(f"  ✗ Error: {e}")
    print(f"\nWarm-up completado: {stored}/{len(WARM_QUERIES)} entradas cargadas.")


def cmd_test(cache):
    """Test interactivo de similitud semántica."""
    print("\nTest de similitud — escribí una pregunta para buscar en cache")
    print("(Enter vacío para salir)\n")
    while True:
        query = input("Pregunta: ").strip()
        if not query:
            break
        result = cache.find_similar(query)
        if result.is_hit:
            print(f"  HIT  sim={result.similarity:.3f}")
            print(f"  Respuesta: {result.response[:120]}")
        else:
            print(f"  MISS (no hay respuesta cacheada con similitud >= {cache._threshold})")
        print()


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Gestión del FAQ Cache")
    parser.add_argument(
        "command",
        choices=["stats", "list", "clear", "clear-expired", "warm", "test"],
        help="Comando a ejecutar"
    )
    args = parser.parse_args()

    from src.database.faq_cache import get_faq_cache, reset_faq_cache
    reset_faq_cache()
    cache = get_faq_cache()

    print(f"FAQ Cache backend: {type(cache).__name__}")

    commands = {
        "stats": cmd_stats,
        "list": cmd_list,
        "clear": cmd_clear,
        "clear-expired": cmd_clear_expired,
        "warm": cmd_warm,
        "test": cmd_test,
    }
    commands[args.command](cache)


if __name__ == "__main__":
    main()
