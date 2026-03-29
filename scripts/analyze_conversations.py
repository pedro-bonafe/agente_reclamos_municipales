"""
analyze_conversations.py — Analiza conversaciones reales e identifica patrones

Uso:
  python scripts/analyze_conversations.py              # todas las sesiones
  python scripts/analyze_conversations.py --last 10    # ultimas 10 sesiones
  python scripts/analyze_conversations.py --session abc123
  python scripts/analyze_conversations.py --errors     # solo sesiones con errores
  python scripts/analyze_conversations.py --json       # output JSON
"""

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))

env_path = ROOT_DIR / ".env"
if env_path.exists():
    from dotenv import load_dotenv
    load_dotenv(env_path)

MEMORY_PATH = ROOT_DIR / os.getenv("MEMORY_PATH", "data/conversations")
METRICS_LOG = ROOT_DIR / os.getenv("LOG_PATH", "logs") / "metrics.log"


# =============================================================================
# Análisis de conversaciones (desde archivos JSON de sesión)
# =============================================================================

def load_sessions(last: int = None, session_id: str = None) -> list:
    """Carga archivos de sesión desde data/conversations/."""
    if not MEMORY_PATH.exists():
        return []

    files = sorted(MEMORY_PATH.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)

    if session_id:
        files = [f for f in files if f.stem == session_id]
    if last:
        files = files[:last]

    sessions = []
    for fpath in files:
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
            messages = data if isinstance(data, list) else data.get("messages", [])
            sessions.append({
                "session_id": fpath.stem,
                "messages": messages,
                "mtime": datetime.fromtimestamp(fpath.stat().st_mtime).isoformat(),
                "turns": len([m for m in messages if m.get("role") == "user"]),
            })
        except Exception:
            pass
    return sessions


def analyze_sessions(sessions: list) -> dict:
    """Estadísticas sobre las conversaciones."""
    if not sessions:
        return {"error": "No hay sesiones"}

    total_turns = sum(s["turns"] for s in sessions)
    avg_turns = total_turns / len(sessions) if sessions else 0

    # Preguntas de usuario más comunes (palabras clave)
    all_user_msgs = []
    for s in sessions:
        for m in s["messages"]:
            if m.get("role") == "user":
                all_user_msgs.append(m.get("content", "").lower())

    # Palabras clave frecuentes (stop words básicas)
    stop_words = {"que", "el", "la", "los", "las", "de", "en", "hay", "a",
                  "un", "una", "es", "y", "o", "por", "para", "con", "del"}
    word_freq: Counter = Counter()
    for msg in all_user_msgs:
        words = [w.strip("?.,!") for w in msg.split() if len(w) > 3 and w not in stop_words]
        word_freq.update(words)

    return {
        "total_sessions": len(sessions),
        "total_turns": total_turns,
        "avg_turns_per_session": round(avg_turns, 1),
        "top_keywords": word_freq.most_common(15),
        "sessions": [
            {
                "session_id": s["session_id"],
                "turns": s["turns"],
                "last_activity": s["mtime"][:19],
            }
            for s in sessions
        ],
    }


# =============================================================================
# Análisis de métricas (desde logs/metrics.log)
# =============================================================================

def load_metrics(last_n: int = 500) -> list:
    """Carga las últimas N líneas del metrics.log."""
    if not METRICS_LOG.exists():
        return []
    lines = METRICS_LOG.read_text(encoding="utf-8").strip().splitlines()
    records = []
    for line in lines[-last_n:]:
        try:
            records.append(json.loads(line))
        except Exception:
            pass
    return records


def analyze_metrics(records: list, only_errors: bool = False) -> dict:
    """Estadísticas de performance desde metrics.log."""
    if not records:
        return {"error": "Sin registros de metricas"}

    if only_errors:
        records = [r for r in records if r.get("error")]

    total = len(records)
    errors = [r for r in records if r.get("error")]
    faq_hits = [r for r in records if r.get("faq_hit")]
    latencies = sorted(r["latency_ms"] for r in records if r.get("latency_ms"))

    tool_counts: Counter = Counter(
        r["tool_used"] for r in records if r.get("tool_used")
    )

    # Patrones de error
    error_msgs: Counter = Counter()
    for r in errors:
        err = r.get("error", "")[:80]
        if err:
            error_msgs[err] += 1

    def pct(n, d):
        return round(n / d * 100, 1) if d else 0.0

    def percentile(data, p):
        if not data:
            return 0
        return data[min(int(len(data) * p / 100), len(data) - 1)]

    import statistics as _stats
    return {
        "total_requests": total,
        "error_count": len(errors),
        "error_rate_pct": pct(len(errors), total),
        "faq_hit_count": len(faq_hits),
        "faq_hit_rate_pct": pct(len(faq_hits), total),
        "latency": {
            "p50_ms": percentile(latencies, 50),
            "p95_ms": percentile(latencies, 95),
            "p99_ms": percentile(latencies, 99),
            "avg_ms": int(_stats.mean(latencies)) if latencies else 0,
        },
        "tools_used": dict(tool_counts.most_common()),
        "top_errors": error_msgs.most_common(5),
    }


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Analisis de conversaciones del agente")
    parser.add_argument("--last", type=int, help="Ultimas N sesiones")
    parser.add_argument("--session", help="ID de sesion especifica")
    parser.add_argument("--errors", action="store_true", help="Solo requests con error")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output JSON")
    parser.add_argument("--metrics-only", action="store_true", help="Solo metricas de logs")
    parser.add_argument("--sessions-only", action="store_true", help="Solo analisis de sesiones")
    args = parser.parse_args()

    result = {}

    if not args.metrics_only:
        sessions = load_sessions(last=args.last, session_id=args.session)
        result["conversations"] = analyze_sessions(sessions)

    if not args.sessions_only:
        records = load_metrics()
        result["metrics"] = analyze_metrics(records, only_errors=args.errors)

    if args.as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
        return

    # Output legible
    print()
    if "conversations" in result:
        c = result["conversations"]
        if "error" not in c:
            print(f"{'='*55}")
            print(f"  CONVERSACIONES")
            print(f"{'='*55}")
            print(f"  Sesiones analizadas:  {c['total_sessions']}")
            print(f"  Total de turnos:      {c['total_turns']}")
            print(f"  Promedio por sesion:  {c['avg_turns_per_session']} turnos")
            print(f"\n  Top palabras clave en preguntas:")
            for word, count in (c.get("top_keywords") or [])[:10]:
                bar = "#" * min(count, 30)
                print(f"    {word:<20} {count:>4}  {bar}")
            if c.get("sessions"):
                print(f"\n  Ultimas sesiones:")
                for s in c["sessions"][:5]:
                    print(f"    {s['session_id']:<20} {s['turns']} turnos  {s['last_activity']}")
        else:
            print(f"  Conversaciones: {c['error']}")

    if "metrics" in result:
        m = result["metrics"]
        if "error" not in m:
            print(f"\n{'='*55}")
            print(f"  METRICAS DE PERFORMANCE")
            print(f"{'='*55}")
            print(f"  Total requests:   {m['total_requests']}")
            print(f"  Error rate:       {m['error_rate_pct']}%  ({m['error_count']} errores)")
            print(f"  FAQ hit rate:     {m['faq_hit_rate_pct']}%  ({m['faq_hit_count']} hits)")
            print(f"  Latencia P50:     {m['latency']['p50_ms']} ms")
            print(f"  Latencia P95:     {m['latency']['p95_ms']} ms")
            print(f"  Latencia P99:     {m['latency']['p99_ms']} ms")
            if m["tools_used"]:
                print(f"\n  Tools mas usadas:")
                for tool, count in m["tools_used"].items():
                    print(f"    {tool:<35} {count:>4}")
            if m["top_errors"]:
                print(f"\n  Errores mas frecuentes:")
                for err, count in m["top_errors"]:
                    print(f"    [{count}x] {err}")
        else:
            print(f"  Metricas: {m['error']}")

    print()


if __name__ == "__main__":
    main()
