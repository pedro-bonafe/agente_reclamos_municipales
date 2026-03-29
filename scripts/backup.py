"""
backup.py — Backup automático de Qdrant mediante snapshots

Crea un snapshot de la colección via API REST de Qdrant y lo guarda localmente.
Aplica política de retención: conserva solo los últimos N backups.

Uso:
  python scripts/backup.py                          # backup de la colección default
  python scripts/backup.py --collection reclamos    # colección específica
  python scripts/backup.py --retention 14           # retener 14 backups
  python scripts/backup.py --list                   # listar backups existentes

Nota: Qdrant guarda los snapshots internamente en el volumen Docker.
      Este script los descarga/registra y gestiona la retención local.

Para configurar ejecución automática diaria, ver docs/runbook.md (sección crontab).
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import urllib.request
import urllib.error

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))

env_path = ROOT_DIR / ".env"
if env_path.exists():
    from dotenv import load_dotenv
    load_dotenv(env_path)

# Logging: guarda en logs/backup.log además de stdout
log_dir = ROOT_DIR / "logs"
log_dir.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(log_dir / "backup.log", encoding="utf-8"),
    ],
)
log = logging.getLogger("backup")

# Config
QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
COLLECTION = os.getenv("QDRANT_COLLECTION", "reclamos")
BACKUP_PATH = Path(os.getenv("BACKUP_PATH", ROOT_DIR / "data" / "backups"))
RETENTION_DAYS = int(os.getenv("BACKUP_RETENTION_DAYS", "7"))


# =============================================================================
# API helpers (sin dependencias extras — usa urllib stdlib)
# =============================================================================

def qdrant_post(path: str, timeout: int = 30) -> dict:
    """POST a Qdrant REST API. Retorna respuesta JSON."""
    url = f"{QDRANT_URL}{path}"
    req = urllib.request.Request(url, method="POST", data=b"")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        raise RuntimeError(f"HTTP {e.code} en {url}: {body}") from e


def qdrant_get(path: str, timeout: int = 10) -> dict:
    """GET a Qdrant REST API. Retorna respuesta JSON."""
    url = f"{QDRANT_URL}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        raise RuntimeError(f"HTTP {e.code} en {url}: {body}") from e


def qdrant_delete(path: str, timeout: int = 10) -> dict:
    """DELETE a Qdrant REST API."""
    url = f"{QDRANT_URL}{path}"
    req = urllib.request.Request(url, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        raise RuntimeError(f"HTTP {e.code} en {url}: {body}") from e


# =============================================================================
# Backup
# =============================================================================

def create_snapshot(collection: str) -> str:
    """
    Crea un snapshot de la colección en Qdrant.
    Retorna el nombre del snapshot creado.
    """
    log.info(f"Creando snapshot de colección '{collection}'...")
    response = qdrant_post(f"/collections/{collection}/snapshots", timeout=120)

    if response.get("status") != "ok":
        raise RuntimeError(f"Error creando snapshot: {response}")

    snapshot_name = response["result"]["name"]
    log.info(f"Snapshot creado: {snapshot_name}")
    return snapshot_name


def list_snapshots(collection: str) -> list[dict]:
    """Lista los snapshots existentes en Qdrant para la colección."""
    response = qdrant_get(f"/collections/{collection}/snapshots")
    return response.get("result", [])


def delete_snapshot(collection: str, snapshot_name: str) -> None:
    """Elimina un snapshot de Qdrant."""
    qdrant_delete(f"/collections/{collection}/snapshots/{snapshot_name}")
    log.info(f"Snapshot eliminado: {snapshot_name}")


def apply_retention_policy(collection: str, keep_last: int) -> None:
    """
    Elimina snapshots antiguos, conservando solo los últimos `keep_last`.
    Los snapshots se ordenan por nombre (que incluye timestamp).
    """
    snapshots = list_snapshots(collection)

    if len(snapshots) <= keep_last:
        log.info(f"Retención: {len(snapshots)} snapshots, límite={keep_last}. Nada que eliminar.")
        return

    # Ordenar por nombre (el nombre incluye timestamp en formato sorteable)
    snapshots_sorted = sorted(snapshots, key=lambda s: s["name"])
    to_delete = snapshots_sorted[:-keep_last]  # Todos excepto los últimos N

    log.info(f"Retención: eliminando {len(to_delete)} snapshots antiguos (conservando {keep_last})")
    for snap in to_delete:
        try:
            delete_snapshot(collection, snap["name"])
        except Exception as e:
            log.warning(f"No se pudo eliminar snapshot {snap['name']}: {e}")


def save_backup_registry(collection: str, snapshot_name: str, success: bool, error: str = None) -> None:
    """
    Guarda un registro JSON del backup en BACKUP_PATH/backup_registry.json
    Para auditoría y monitoreo.
    """
    registry_path = BACKUP_PATH / "backup_registry.json"
    BACKUP_PATH.mkdir(parents=True, exist_ok=True)

    registry = []
    if registry_path.exists():
        try:
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
        except Exception:
            registry = []

    registry.append({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "collection": collection,
        "snapshot_name": snapshot_name,
        "success": success,
        "error": error,
    })

    # Mantener solo los últimos 100 registros
    registry = registry[-100:]
    registry_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Backup de Qdrant via snapshots")
    parser.add_argument("--collection", default=COLLECTION,
                        help=f"Nombre de la colección (default: {COLLECTION})")
    parser.add_argument("--retention", type=int, default=RETENTION_DAYS,
                        help=f"Número de backups a conservar (default: {RETENTION_DAYS})")
    parser.add_argument("--list", action="store_true",
                        help="Lista los snapshots existentes sin crear uno nuevo")
    args = parser.parse_args()

    collection = args.collection

    if args.list:
        snapshots = list_snapshots(collection)
        print(f"\nSnapshots existentes en '{collection}':")
        if not snapshots:
            print("  (ninguno)")
        for s in sorted(snapshots, key=lambda x: x["name"]):
            size_mb = s.get("size", 0) / (1024 * 1024)
            print(f"  {s['name']}  ({size_mb:.1f} MB)")
        print()
        return

    # Verificar que Qdrant responde (healthz devuelve texto plano, no JSON)
    try:
        url = f"{QDRANT_URL}/healthz"
        with urllib.request.urlopen(url, timeout=5) as resp:
            resp.read()  # solo verificar que responde 200
    except Exception as e:
        log.error(f"Qdrant no responde en {QDRANT_URL}: {e}")
        sys.exit(1)

    # Verificar que la colección existe
    try:
        info = qdrant_get(f"/collections/{collection}")
        points = info["result"]["points_count"]
        log.info(f"Colección '{collection}' tiene {points} puntos")
    except Exception as e:
        log.error(f"Colección '{collection}' no encontrada: {e}")
        sys.exit(1)

    snapshot_name = None
    start = time.time()

    try:
        snapshot_name = create_snapshot(collection)
        apply_retention_policy(collection, keep_last=args.retention)
        elapsed = time.time() - start

        save_backup_registry(collection, snapshot_name, success=True)
        log.info(f"Backup completado en {elapsed:.1f}s | Snapshot: {snapshot_name}")

        print("\n" + "=" * 60)
        print("  BACKUP COMPLETADO")
        print("=" * 60)
        print(f"  Colección:    {collection}")
        print(f"  Snapshot:     {snapshot_name}")
        print(f"  Tiempo:       {elapsed:.1f}s")
        print(f"  Retención:    últimos {args.retention} backups")
        print("=" * 60 + "\n")

    except Exception as e:
        log.error(f"Error durante backup: {e}")
        save_backup_registry(collection, snapshot_name or "error", success=False, error=str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
