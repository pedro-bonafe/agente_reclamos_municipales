"""
check_health.py — Script de monitoreo para cronjob

Uso:
  python scripts/check_health.py           # check completo
  python scripts/check_health.py --quiet   # solo salida si hay alertas

Configuración crontab (cada 5 minutos):
  */5 * * * * cd /path/to/agente_reclamos && python scripts/check_health.py --quiet >> logs/cron.log 2>&1

Retorna exit code:
  0 — todo OK
  1 — hay warnings
  2 — hay alertas CRITICAL
"""

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))

env_path = ROOT_DIR / ".env"
if env_path.exists():
    from dotenv import load_dotenv
    load_dotenv(env_path)

import logging
from src.observability.logging_setup import setup_logging
setup_logging()

log = logging.getLogger("check_health")


def main():
    parser = argparse.ArgumentParser(description="Health check del sistema de reclamos")
    parser.add_argument("--quiet", action="store_true", help="Solo mostrar si hay alertas")
    parser.add_argument("--json", action="store_true", help="Output en formato JSON")
    args = parser.parse_args()

    from src.observability.alerts import AlertMonitor
    monitor = AlertMonitor()
    summary = monitor.summary()

    if args.json:
        import json
        print(json.dumps(summary, indent=2))
    else:
        alerts = summary["details"]
        if not alerts:
            if not args.quiet:
                print("OK — Sin alertas activas")
        else:
            print(f"\n{'=' * 60}")
            print(f"  ALERTAS ACTIVAS: {len(alerts)}")
            print(f"{'=' * 60}")
            for a in alerts:
                print(f"  [{a['level']}] {a['title']}")
                print(f"    {a['detail']}")
            print(f"{'=' * 60}\n")

    # Exit codes
    if summary["critical"] > 0:
        sys.exit(2)
    elif summary["warnings"] > 0:
        sys.exit(1)
    else:
        sys.exit(0)


if __name__ == "__main__":
    main()
