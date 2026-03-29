"""
rotate_logs.py — Rotación y limpieza manual de logs

Elimina archivos de log con más de RETENTION_DAYS días.
Los handlers de TimedRotatingFileHandler rotan automáticamente, pero
este script es útil para limpiezas manuales o en sistemas donde
el proceso no corre continuamente.

Uso:
  python scripts/rotate_logs.py            # elimina logs > 30 días
  python scripts/rotate_logs.py --days 7   # elimina logs > 7 días
  python scripts/rotate_logs.py --dry-run  # muestra sin eliminar
"""

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))

env_path = ROOT_DIR / ".env"
if env_path.exists():
    from dotenv import load_dotenv
    load_dotenv(env_path)

LOGS_DIR = ROOT_DIR / os.getenv("LOG_PATH", "logs")
DEFAULT_RETENTION_DAYS = int(os.getenv("LOG_RETENTION_DAYS", "30"))


def human_size(bytes_: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if bytes_ < 1024:
            return f"{bytes_:.1f} {unit}"
        bytes_ /= 1024
    return f"{bytes_:.1f} TB"


def rotate_logs(retention_days: int = DEFAULT_RETENTION_DAYS, dry_run: bool = False) -> dict:
    """
    Elimina archivos de log (incluyendo rotados) más viejos que retention_days.
    Retorna estadísticas de la operación.
    """
    if not LOGS_DIR.exists():
        return {"error": f"Directorio de logs no existe: {LOGS_DIR}"}

    cutoff = datetime.now() - timedelta(days=retention_days)
    deleted = []
    kept = []
    errors = []

    # Buscar todos los archivos de log (incluyendo rotados: agent.log.2026-01-01, etc.)
    for fpath in LOGS_DIR.iterdir():
        if not fpath.is_file():
            continue
        # Solo archivos .log y sus rotaciones
        if not (fpath.suffix == ".log" or ".log." in fpath.name):
            continue

        try:
            mtime = datetime.fromtimestamp(fpath.stat().st_mtime)
            size = fpath.stat().st_size

            if mtime < cutoff:
                if not dry_run:
                    fpath.unlink()
                deleted.append({"file": fpath.name, "size": size, "mtime": mtime.isoformat()})
            else:
                kept.append({"file": fpath.name, "size": size, "mtime": mtime.isoformat()})
        except Exception as e:
            errors.append({"file": fpath.name, "error": str(e)})

    deleted_bytes = sum(f["size"] for f in deleted)
    kept_bytes = sum(f["size"] for f in kept)

    return {
        "retention_days": retention_days,
        "cutoff_date": cutoff.strftime("%Y-%m-%d"),
        "dry_run": dry_run,
        "deleted": len(deleted),
        "deleted_bytes": deleted_bytes,
        "deleted_size": human_size(deleted_bytes),
        "kept": len(kept),
        "kept_bytes": kept_bytes,
        "kept_size": human_size(kept_bytes),
        "errors": errors,
        "files_deleted": deleted,
    }


def main():
    parser = argparse.ArgumentParser(description="Rotacion manual de logs")
    parser.add_argument("--days", type=int, default=DEFAULT_RETENTION_DAYS,
                        help=f"Dias de retencion (default: {DEFAULT_RETENTION_DAYS})")
    parser.add_argument("--dry-run", action="store_true",
                        help="Mostrar sin eliminar")
    parser.add_argument("--verbose", action="store_true",
                        help="Mostrar lista de archivos eliminados")
    args = parser.parse_args()

    result = rotate_logs(retention_days=args.days, dry_run=args.dry_run)

    if "error" in result:
        print(f"ERROR: {result['error']}")
        sys.exit(1)

    action = "Se eliminarian" if args.dry_run else "Eliminados"
    print(f"\n{'=' * 50}")
    print(f"  ROTACION DE LOGS {'(DRY RUN)' if args.dry_run else ''}")
    print(f"{'=' * 50}")
    print(f"  Directorio:   {LOGS_DIR}")
    print(f"  Retencion:    {args.days} dias (corte: {result['cutoff_date']})")
    print(f"  {action}:     {result['deleted']} archivos ({result['deleted_size']})")
    print(f"  Conservados:  {result['kept']} archivos ({result['kept_size']})")

    if result["errors"]:
        print(f"  Errores:      {len(result['errors'])}")
        for e in result["errors"]:
            print(f"    {e['file']}: {e['error']}")

    if args.verbose and result["files_deleted"]:
        print(f"\n  Archivos {'que se eliminarian' if args.dry_run else 'eliminados'}:")
        for f in result["files_deleted"]:
            print(f"    {f['file']:<40} {human_size(f['size']):>10}  {f['mtime'][:10]}")

    print(f"{'=' * 50}\n")


if __name__ == "__main__":
    main()
