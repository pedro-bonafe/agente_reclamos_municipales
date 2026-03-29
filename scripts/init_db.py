"""
init_db.py — Inicialización de bases de datos del Agente Reclamos

Crea:
  1. Tabla `reclamos` en SQLite con índices, cargada desde CSV
  2. Tabla `faq_cache` en SQLite para caché de preguntas frecuentes
  3. Tabla `index_metadata` para tracking del reindexado incremental
  4. Tabla `usage_metrics` para persistir métricas de uso

Uso:
  python scripts/init_db.py                   # usa rutas del .env o defaults
  python scripts/init_db.py --force           # borra y recrea las tablas
  python scripts/init_db.py --csv otro.csv    # usa otro archivo CSV
"""

import argparse
import csv
import json
import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

# Agregar el directorio raíz al path para importar src/
ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))

# Cargar .env si existe
env_path = ROOT_DIR / ".env"
if env_path.exists():
    from dotenv import load_dotenv
    load_dotenv(env_path)

# Configurar logging básico (antes de importar src/)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
log = logging.getLogger("init_db")

# Rutas configurables via .env
DB_PATH = Path(os.getenv("DB_PATH", ROOT_DIR / "data" / "reclamos.db"))
CSV_PATH = Path(os.getenv("CSV_PATH", ROOT_DIR / "data" / "reclamos_sinteticos.csv"))


# =============================================================================
# DDL — Definición de tablas
# =============================================================================

DDL_RECLAMOS = """
CREATE TABLE IF NOT EXISTS reclamos (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha_creacion    TEXT NOT NULL,
    direccion         TEXT,
    lat               REAL,
    long              REAL,
    barrio            TEXT,
    tipo_reclamo      TEXT,
    detalle           TEXT,
    resuelto          TEXT,
    fecha_resolucion  TEXT,
    quien_resolvio    TEXT,
    ciudad_id         TEXT DEFAULT 'default',  -- Preparado para multi-localidad (Migración 5)
    created_at        TEXT DEFAULT (datetime('now'))
);
"""

DDL_RECLAMOS_INDICES = [
    "CREATE INDEX IF NOT EXISTS idx_reclamos_barrio        ON reclamos(barrio);",
    "CREATE INDEX IF NOT EXISTS idx_reclamos_tipo          ON reclamos(tipo_reclamo);",
    "CREATE INDEX IF NOT EXISTS idx_reclamos_resuelto      ON reclamos(resuelto);",
    "CREATE INDEX IF NOT EXISTS idx_reclamos_fecha         ON reclamos(fecha_creacion);",
    "CREATE INDEX IF NOT EXISTS idx_reclamos_ciudad        ON reclamos(ciudad_id);",
    # Índice compuesto para queries frecuentes: filtrar por barrio + estado
    "CREATE INDEX IF NOT EXISTS idx_reclamos_barrio_res    ON reclamos(barrio, resuelto);",
    # Índice compuesto para queries de tipo + estado (usado en buscar_reclamos_pro)
    "CREATE INDEX IF NOT EXISTS idx_reclamos_tipo_res      ON reclamos(tipo_reclamo, resuelto);",
]

DDL_FAQ_CACHE = """
CREATE TABLE IF NOT EXISTS faq_cache (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    query_normalized  TEXT NOT NULL,
    query_embedding   BLOB,              -- Serializado como JSON de floats
    response          TEXT NOT NULL,
    hits              INTEGER DEFAULT 0,
    ciudad_id         TEXT DEFAULT 'default',
    created_at        TEXT DEFAULT (datetime('now')),
    last_accessed     TEXT DEFAULT (datetime('now')),
    expires_at        TEXT                -- NULL = sin expiración
);
"""

DDL_FAQ_INDICES = [
    "CREATE INDEX IF NOT EXISTS idx_faq_ciudad    ON faq_cache(ciudad_id);",
    "CREATE INDEX IF NOT EXISTS idx_faq_expires   ON faq_cache(expires_at);",
    "CREATE INDEX IF NOT EXISTS idx_faq_hits      ON faq_cache(hits DESC);",
]

DDL_INDEX_METADATA = """
CREATE TABLE IF NOT EXISTS index_metadata (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    last_indexed_at   TEXT NOT NULL,
    records_indexed   INTEGER DEFAULT 0,
    collection_name   TEXT DEFAULT 'reclamos',
    status            TEXT DEFAULT 'ok',    -- ok | failed | running
    error_message     TEXT,
    created_at        TEXT DEFAULT (datetime('now'))
);
"""

DDL_USAGE_METRICS = """
CREATE TABLE IF NOT EXISTS usage_metrics (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id        TEXT,
    timestamp         TEXT DEFAULT (datetime('now')),
    tool_used         TEXT,
    latency_ms        INTEGER,
    tokens_input      INTEGER,
    tokens_output     INTEGER,
    total_tokens      INTEGER,
    model             TEXT,
    faq_hit           INTEGER DEFAULT 0,   -- BOOLEAN: 0/1
    qdrant_ms         INTEGER,
    sql_ms            INTEGER,
    llm_ms            INTEGER,
    error             TEXT,
    ciudad_id         TEXT DEFAULT 'default'
);
"""

DDL_USAGE_INDICES = [
    "CREATE INDEX IF NOT EXISTS idx_metrics_session    ON usage_metrics(session_id);",
    "CREATE INDEX IF NOT EXISTS idx_metrics_timestamp  ON usage_metrics(timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_metrics_tool       ON usage_metrics(tool_used);",
    "CREATE INDEX IF NOT EXISTS idx_metrics_error      ON usage_metrics(error) WHERE error IS NOT NULL;",
]

# Mapeo de columnas CSV → columnas SQLite
CSV_TO_DB_COLUMNS = {
    "Fecha_creacion":   "fecha_creacion",
    "Direccion":        "direccion",
    "lat":              "lat",
    "long":             "long",
    "Barrio":           "barrio",
    "TipoReclamo":      "tipo_reclamo",
    "Detalle":          "detalle",
    "Resuelto":         "resuelto",
    "Fecha_Resolucion": "fecha_resolucion",
    "quien_resolvio":   "quien_resolvio",
}


# =============================================================================
# Funciones principales
# =============================================================================

def get_connection(db_path: Path) -> sqlite3.Connection:
    """Abre conexión SQLite con configuración de producción."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    # WAL mode: mejor performance para lecturas concurrentes
    conn.execute("PRAGMA journal_mode=WAL;")
    # Verificación de integridad referencial
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def create_tables(conn: sqlite3.Connection, force: bool = False) -> None:
    """Crea todas las tablas e índices. Con force=True, borra las existentes."""
    cursor = conn.cursor()

    if force:
        log.warning("--force activado: borrando tablas existentes...")
        for table in ["reclamos", "faq_cache", "index_metadata", "usage_metrics"]:
            cursor.execute(f"DROP TABLE IF EXISTS {table};")
        conn.commit()
        log.info("Tablas borradas.")

    # Crear tablas
    cursor.execute(DDL_RECLAMOS)
    cursor.execute(DDL_FAQ_CACHE)
    cursor.execute(DDL_INDEX_METADATA)
    cursor.execute(DDL_USAGE_METRICS)

    # Crear índices
    for idx_sql in DDL_RECLAMOS_INDICES + DDL_FAQ_INDICES + DDL_USAGE_INDICES:
        cursor.execute(idx_sql)

    conn.commit()
    log.info("Tablas e índices creados correctamente.")


def load_csv(conn: sqlite3.Connection, csv_path: Path, force: bool = False) -> int:
    """Carga el CSV en la tabla reclamos. Retorna cantidad de rows insertadas."""
    cursor = conn.cursor()

    # Verificar si ya hay datos
    count = cursor.execute("SELECT COUNT(*) FROM reclamos").fetchone()[0]
    if count > 0 and not force:
        log.info(f"La tabla reclamos ya tiene {count} registros. Saltando carga. Usar --force para recargar.")
        return 0

    if not csv_path.exists():
        raise FileNotFoundError(f"CSV no encontrado: {csv_path}")

    inserted = 0
    skipped = 0

    with open(csv_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)

        # Verificar que las columnas esperadas estén presentes
        missing = set(CSV_TO_DB_COLUMNS.keys()) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Columnas faltantes en CSV: {missing}")

        rows_to_insert = []
        for row in reader:
            db_row = {db_col: row.get(csv_col, "").strip()
                      for csv_col, db_col in CSV_TO_DB_COLUMNS.items()}

            # Convertir lat/long a float (si están vacíos, None)
            for coord in ("lat", "long"):
                val = db_row[coord]
                db_row[coord] = float(val) if val else None

            rows_to_insert.append(db_row)

    # Insertar en bulk
    cursor.executemany(
        """INSERT INTO reclamos
           (fecha_creacion, direccion, lat, long, barrio, tipo_reclamo,
            detalle, resuelto, fecha_resolucion, quien_resolvio)
           VALUES
           (:fecha_creacion, :direccion, :lat, :long, :barrio, :tipo_reclamo,
            :detalle, :resuelto, :fecha_resolucion, :quien_resolvio)
        """,
        rows_to_insert
    )
    conn.commit()
    inserted = len(rows_to_insert)

    log.info(f"CSV cargado: {inserted} registros insertados, {skipped} saltados.")
    return inserted


def print_summary(conn: sqlite3.Connection) -> None:
    """Imprime resumen de la DB para verificación."""
    cursor = conn.cursor()

    total = cursor.execute("SELECT COUNT(*) FROM reclamos").fetchone()[0]
    by_barrio = cursor.execute(
        "SELECT barrio, COUNT(*) as n FROM reclamos GROUP BY barrio ORDER BY n DESC"
    ).fetchall()
    by_tipo = cursor.execute(
        "SELECT tipo_reclamo, COUNT(*) as n FROM reclamos GROUP BY tipo_reclamo ORDER BY n DESC"
    ).fetchall()
    resueltos = cursor.execute(
        "SELECT resuelto, COUNT(*) as n FROM reclamos GROUP BY resuelto"
    ).fetchall()

    print("\n" + "=" * 60)
    print("  RESUMEN DE BASE DE DATOS")
    print("=" * 60)
    print(f"\n  Total reclamos: {total}")

    print("\n  Por barrio:")
    for row in by_barrio:
        print(f"    {row['barrio']:<35} {row['n']:>3} reclamos")

    print("\n  Por tipo:")
    for row in by_tipo:
        print(f"    {row['tipo_reclamo']:<35} {row['n']:>3} reclamos")

    print("\n  Por estado:")
    for row in resueltos:
        print(f"    Resuelto={row['resuelto']:<5}  {row['n']:>3} reclamos")

    # Verificar tablas auxiliares
    faq_count = cursor.execute("SELECT COUNT(*) FROM faq_cache").fetchone()[0]
    metrics_count = cursor.execute("SELECT COUNT(*) FROM usage_metrics").fetchone()[0]
    print(f"\n  FAQ cache entries:    {faq_count}")
    print(f"  Usage metrics rows:   {metrics_count}")
    print("=" * 60 + "\n")


def register_initial_index_state(db_path: Path) -> None:
    """Crea el archivo .index_state.json con estado inicial (nunca indexado)."""
    state_path = db_path.parent / ".index_state.json"
    if not state_path.exists():
        state = {
            "last_indexed_at": None,
            "records_indexed": 0,
            "collection_name": "reclamos",
            "created_at": datetime.now(timezone.utc).isoformat()
        }
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        log.info(f"Estado de índice inicial creado: {state_path}")
    else:
        log.info(f"Estado de índice ya existe: {state_path}")


# =============================================================================
# Entry point
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Inicializa la base de datos del Agente Reclamos")
    parser.add_argument("--force", action="store_true",
                        help="Borra y recrea las tablas (⚠️ pierde todos los datos)")
    parser.add_argument("--db", type=str, default=str(DB_PATH),
                        help=f"Ruta al archivo SQLite (default: {DB_PATH})")
    parser.add_argument("--csv", type=str, default=str(CSV_PATH),
                        help=f"Ruta al CSV de reclamos (default: {CSV_PATH})")
    args = parser.parse_args()

    db_path = Path(args.db)
    csv_path = Path(args.csv)

    log.info(f"Inicializando base de datos: {db_path}")
    log.info(f"CSV fuente: {csv_path}")

    conn = get_connection(db_path)

    try:
        create_tables(conn, force=args.force)
        inserted = load_csv(conn, csv_path, force=args.force)
        register_initial_index_state(db_path)
        print_summary(conn)

        # Verificación final
        total = conn.execute("SELECT COUNT(*) FROM reclamos").fetchone()[0]
        if total == 0:
            log.warning("⚠️  La tabla reclamos está vacía.")
        else:
            log.info(f"✓ Inicialización completada: {total} reclamos en base de datos.")

    except Exception as e:
        log.error(f"Error durante la inicialización: {e}")
        conn.rollback()
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
