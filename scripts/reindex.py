"""
reindex.py — Indexado de reclamos desde SQLite → Qdrant

Modos:
  python scripts/reindex.py            # Incremental: solo nuevos desde último indexado
  python scripts/reindex.py --full     # Completo: reindexar todo (recrea la colección)
  python scripts/reindex.py --dry-run  # Muestra qué indexaría sin hacerlo

El estado del último indexado se guarda en data/.index_state.json
"""

import argparse
import json
import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))

env_path = ROOT_DIR / ".env"
if env_path.exists():
    from dotenv import load_dotenv
    load_dotenv(env_path)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("reindex")

DB_PATH = Path(os.getenv("DB_PATH", ROOT_DIR / "data" / "reclamos.db"))
INDEX_STATE_PATH = Path(os.getenv("INDEX_STATE_PATH", ROOT_DIR / "data" / ".index_state.json"))


# =============================================================================
# Estado del índice
# =============================================================================

def load_index_state() -> dict:
    if INDEX_STATE_PATH.exists():
        return json.loads(INDEX_STATE_PATH.read_text(encoding="utf-8"))
    return {"last_indexed_at": None, "records_indexed": 0, "collection_name": "reclamos"}


def save_index_state(state: dict) -> None:
    INDEX_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    INDEX_STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


# =============================================================================
# Lectura desde SQLite
# =============================================================================

def fetch_records(conn: sqlite3.Connection, since: str = None) -> list[dict]:
    """
    Lee reclamos desde SQLite.
    - since=None → todos los registros (modo full)
    - since="2025-01-01T00:00:00" → solo los creados a partir de esa fecha (incremental)
    """
    conn.row_factory = sqlite3.Row

    if since:
        query = "SELECT * FROM reclamos WHERE fecha_creacion > ? ORDER BY fecha_creacion ASC"
        rows = conn.execute(query, (since,)).fetchall()
    else:
        query = "SELECT * FROM reclamos ORDER BY id ASC"
        rows = conn.execute(query).fetchall()

    col_names = [d[0] for d in (conn.execute("SELECT * FROM reclamos LIMIT 0").description or [])]

    records = []
    for row in rows:
        d = dict(zip(col_names, row)) if not isinstance(row, sqlite3.Row) else dict(row)
        records.append({
            "id":               d["id"],
            "fecha_creacion":   d["fecha_creacion"],
            "direccion":        d.get("direccion"),
            "lat":              d.get("lat"),
            "long":             d.get("long"),
            "barrio":           d.get("barrio", ""),
            "tipo_reclamo":     d.get("tipo_reclamo", ""),
            "detalle":          d.get("detalle", ""),
            "resuelto":         d.get("resuelto", "no"),
            "fecha_resolucion": d.get("fecha_resolucion"),
            "quien_resolvio":   d.get("quien_resolvio"),
            "ciudad_id":        d.get("ciudad_id") or "default",
        })
    return records


# =============================================================================
# Registro en tabla index_metadata
# =============================================================================

def register_index_run(
    conn: sqlite3.Connection,
    records_indexed: int,
    collection_name: str,
    status: str,
    error_message: str = None,
) -> None:
    conn.execute(
        """INSERT INTO index_metadata
           (last_indexed_at, records_indexed, collection_name, status, error_message)
           VALUES (datetime('now'), ?, ?, ?, ?)
        """,
        (records_indexed, collection_name, status, error_message),
    )
    conn.commit()


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Indexa reclamos de SQLite en Qdrant")
    parser.add_argument("--full", action="store_true",
                        help="Reindexado completo (recrea la colección)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Muestra qué haría sin ejecutar")
    args = parser.parse_args()

    # Imports aquí para no penalizar --help
    from src.retrieval.qdrant_store import QdrantStore

    state = load_index_state()
    collection_name = state.get("collection_name", "reclamos")

    # Determinar modo de indexado
    if args.full:
        log.info("Modo: COMPLETO (full reindex)")
        since = None
    else:
        since = state.get("last_indexed_at")
        if since:
            log.info(f"Modo: INCREMENTAL (desde {since})")
        else:
            log.info("Modo: INICIAL (primer indexado completo)")
            since = None

    # Conectar a SQLite y leer registros
    if not DB_PATH.exists():
        log.error(f"Base de datos no encontrada: {DB_PATH}")
        log.error("Ejecutar primero: python scripts/init_db.py")
        sys.exit(1)

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    try:
        records = fetch_records(conn, since=since)

        if not records:
            log.info("No hay registros nuevos para indexar.")
            return

        log.info(f"Registros a indexar: {len(records)}")

        if args.dry_run:
            log.info("[DRY RUN] Se indexarían los siguientes registros:")
            for r in records[:5]:
                log.info(f"  ID={r['id']} | {r['barrio']} | {r['tipo_reclamo']} | {r['detalle'][:60]}")
            if len(records) > 5:
                log.info(f"  ... y {len(records) - 5} más")
            return

        # Conectar a Qdrant y asegurar colección
        store = QdrantStore()
        store.ensure_collection(recreate=args.full)

        # Indexar
        log.info("Iniciando indexado...")
        start = datetime.now(timezone.utc)
        indexed = store.upsert_documents(records)
        elapsed = (datetime.now(timezone.utc) - start).total_seconds()

        # Actualizar estado
        new_state = {
            "last_indexed_at": datetime.now(timezone.utc).isoformat(),
            "records_indexed": (0 if args.full else state.get("records_indexed", 0)) + indexed,
            "collection_name": collection_name,
            "last_run_duration_sec": round(elapsed, 2),
        }
        save_index_state(new_state)

        # Registrar en DB
        register_index_run(conn, indexed, collection_name, "ok")

        # Verificar en Qdrant
        info = store.collection_info()
        log.info(
            f"Indexado completado en {elapsed:.1f}s | "
            f"Documentos indexados: {indexed} | "
            f"Total en Qdrant: {info['points_count']}"
        )

        # Resumen
        print("\n" + "=" * 60)
        print("  REINDEXADO COMPLETADO")
        print("=" * 60)
        print(f"  Modo:              {'COMPLETO' if args.full else 'INCREMENTAL'}")
        print(f"  Registros nuevos:  {indexed}")
        print(f"  Total en Qdrant:   {info['points_count']}")
        print(f"  Tiempo:            {elapsed:.1f}s")
        print(f"  Estado guardado:   {INDEX_STATE_PATH}")
        print("=" * 60 + "\n")

    except Exception as e:
        log.error(f"Error durante el reindexado: {e}")
        register_index_run(conn, 0, collection_name, "failed", str(e))
        conn.close()
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
