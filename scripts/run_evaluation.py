"""
run_evaluation.py — Ejecuta el test set de evaluación y genera reporte JSON

Uso:
  python scripts/run_evaluation.py                    # evaluación completa
  python scripts/run_evaluation.py --category sql     # solo estadísticas
  python scripts/run_evaluation.py --dry-run          # sin llamar al LLM (mock)
  python scripts/run_evaluation.py --no-cache         # limpia cache antes de correr
  python scripts/run_evaluation.py --output mi_reporte.json

Genera:
  reports/eval_YYYYMMDD_HHMMSS.json    (siempre)
  reports/eval_latest.json             (symlink/copia al más reciente)

Exit codes:
  0 — evaluación pasó (tool_accuracy >= 0.75 y answer_relevance >= 0.70)
  1 — evaluación falló umbrales
  2 — error crítico
"""

import argparse
import asyncio
import io
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

# Forzar UTF-8 en stdout para Windows (evita UnicodeEncodeError con CP1252)
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))

env_path = ROOT_DIR / ".env"
if env_path.exists():
    from dotenv import load_dotenv
    load_dotenv(env_path)

from src.observability.logging_setup import setup_logging
setup_logging(level="WARNING")   # silencioso durante evaluación

log = logging.getLogger("run_evaluation")
logging.getLogger("run_evaluation").setLevel(logging.INFO)

REPORTS_DIR = ROOT_DIR / os.getenv("EVAL_REPORTS_PATH", "reports")
MIN_TOOL_ACCURACY = float(os.getenv("EVAL_MIN_TOOL_ACCURACY", "0.75"))
MIN_ANSWER_RELEVANCE = float(os.getenv("EVAL_MIN_ANSWER_RELEVANCE", "0.70"))


# =============================================================================
# Invocación del agente
# =============================================================================

async def invoke_agent(graph, message: str, session_id: str) -> dict:
    """
    Invoca el grafo y retorna:
      response, tool_used, faq_hit, latency_ms, error
    """
    from langchain_core.messages import AIMessage
    from src.agent.agent import build_initial_state

    state = build_initial_state(message, session_id)
    start_ms = int(time.time() * 1000)
    error = None
    tool_used = None
    faq_hit = False
    response = ""

    try:
        result = await graph.ainvoke(state)
        tool_used = result.get("tool_used")
        faq_hit = result.get("faq_hit", False)
        ai_msgs = [m for m in result["messages"] if isinstance(m, AIMessage) and m.content]
        response = ai_msgs[-1].content if ai_msgs else ""
    except Exception as e:
        error = str(e)
        log.error(f"Error en sesión {session_id}: {e}")

    latency_ms = int(time.time() * 1000) - start_ms
    return {
        "response": response,
        "tool_used": tool_used,
        "faq_hit": faq_hit,
        "latency_ms": latency_ms,
        "error": error,
    }


# =============================================================================
# Runner
# =============================================================================

async def run_eval(
    category: str = None,
    dry_run: bool = False,
    no_cache: bool = False,
) -> dict:
    from src.evaluation.test_set import get_test_set, summary as ts_summary
    from src.evaluation.metrics import EvalMetrics
    from src.agent.agent import create_agent
    from src.agent.tools import get_all_tools
    from src.database.faq_cache import reset_faq_cache, get_faq_cache

    test_cases = get_test_set(category=category)
    print(f"\n{'=' * 60}")
    print(f"  EVALUACIÓN DEL AGENTE DE RECLAMOS")
    print(f"{'=' * 60}")
    print(f"  Casos a evaluar: {len(test_cases)}")
    if category:
        print(f"  Categoría:       {category}")
    if dry_run:
        print(f"  Modo:            DRY RUN (sin LLM)")
    print(f"{'=' * 60}\n")

    # Limpiar cache para evitar que preguntas anteriores inflen el score
    if no_cache:
        reset_faq_cache()
        faq_cache = get_faq_cache()
        try:
            import sqlite3
            db_path = os.getenv("DB_PATH", str(ROOT_DIR / "data" / "reclamos.db"))
            conn = sqlite3.connect(db_path)
            conn.execute("DELETE FROM faq_cache")
            conn.commit()
            conn.close()
            print("  Cache limpiado para evaluación limpia.\n")
        except Exception as e:
            log.warning(f"No se pudo limpiar cache: {e}")

    # Compilar agente (una vez)
    if not dry_run:
        tools = get_all_tools()
        graph = create_agent(tools=tools, session_id="eval")
    else:
        graph = None

    metrics = EvalMetrics()
    start_total = time.time()

    for i, tc in enumerate(test_cases, 1):
        session_id = f"eval_{tc.id}"
        print(f"  [{i:>2}/{len(test_cases)}] {tc.id} ({tc.category}/{tc.difficulty})")
        print(f"         Q: {tc.input[:80]}")

        if dry_run:
            # Mock: retorna respuesta vacía con tool correcta para simular 0%
            result = {
                "response": "[DRY RUN]",
                "tool_used": None,
                "faq_hit": False,
                "latency_ms": 0,
                "error": None,
            }
        else:
            result = await invoke_agent(graph, tc.input, session_id)

        metrics.add_result(
            test_case=tc,
            response=result["response"],
            actual_tool=result["tool_used"],
            latency_ms=result["latency_ms"],
            faq_hit=result["faq_hit"],
            error=result["error"],
        )

        # Mostrar resultado inline
        tool_ok = "OK" if (not tc.expected_tool or result["tool_used"] == tc.expected_tool) else "FAIL"
        print(
            f"         Tool: {result['tool_used'] or '—'} {tool_ok}  "
            f"Latencia: {result['latency_ms']}ms  "
            f"FAQ: {'HIT' if result['faq_hit'] else 'miss'}"
        )
        if result["error"]:
            print(f"         ERROR: {result['error'][:100]}")
        print()

    elapsed = int(time.time() - start_total)
    report = metrics.compute()
    report["meta"] = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "elapsed_s": elapsed,
        "category_filter": category,
        "dry_run": dry_run,
        "model": os.getenv("LLM_MODEL", "unknown"),
        "test_set_summary": ts_summary(),
        "thresholds": {
            "tool_accuracy_min": MIN_TOOL_ACCURACY,
            "answer_relevance_min": MIN_ANSWER_RELEVANCE,
        },
    }
    return report


# =============================================================================
# Guardar reporte
# =============================================================================

def save_report(report: dict, output_path: str = None) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    out = Path(output_path) if output_path else REPORTS_DIR / f"eval_{ts}.json"

    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    # Copia como eval_latest.json para referencia fácil
    latest = REPORTS_DIR / "eval_latest.json"
    latest.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    return out


def print_report(report: dict):
    s = report["summary"]
    th = report["thresholds"]
    print(f"\n{'=' * 60}")
    print(f"  RESULTADOS DE EVALUACIÓN")
    print(f"{'=' * 60}")
    print(f"  Casos evaluados:    {s['total_cases']}")
    print(f"  Tool Accuracy:      {s['tool_accuracy']:.1%}  {'PASS' if th['tool_accuracy_pass'] else 'FAIL'} (min {th['tool_accuracy_min']:.0%})")
    print(f"  Answer Relevance:   {s['answer_relevance']:.1%}  {'PASS' if th['answer_relevance_pass'] else 'FAIL'} (min {th['answer_relevance_min']:.0%})")
    print(f"  Latencia P50:       {s['latency_p50_ms']} ms")
    print(f"  Latencia P95:       {s['latency_p95_ms']} ms")
    print(f"  Cache Hit Rate:     {s['cache_hit_rate']:.1%}")
    print(f"  Error Rate:         {s['error_rate']:.1%}")
    print()
    print(f"  Por categoría:")
    for cat, data in report["by_category"].items():
        ta = f"{data['tool_accuracy']:.1%}" if data.get("tool_accuracy") is not None else "N/A"
        ar = f"{data['answer_relevance']:.1%}"
        print(f"    {cat:<15} tool_acc={ta}  relevance={ar}  n={data['n']}")
    print()
    if report["failures"]:
        print(f"  Casos fallidos ({len(report['failures'])}):")
        for f in report["failures"][:5]:
            print(f"    [{f['id']}] {f['input'][:60]}")
            print(f"      tool: {f['expected_tool']} -> {f['actual_tool']}  contains={f['contains_score']}")
        if len(report["failures"]) > 5:
            print(f"    ... y {len(report['failures']) - 5} más (ver reporte completo)")
    overall = "EVALUACION PASADA [OK]" if th["overall_pass"] else "EVALUACION FALLIDA [FAIL]"
    print(f"\n  {overall}")
    print(f"{'=' * 60}\n")


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Evaluación del agente de reclamos")
    parser.add_argument("--category", choices=["semantica", "estadisticas", "fecha", "proximidad"],
                        help="Filtrar por categoría")
    parser.add_argument("--dry-run", action="store_true",
                        help="Sin llamar al LLM (prueba la infraestructura)")
    parser.add_argument("--no-cache", action="store_true",
                        help="Limpia el FAQ cache antes de evaluar")
    parser.add_argument("--output", help="Ruta del reporte JSON de salida")
    args = parser.parse_args()

    try:
        report = asyncio.run(run_eval(
            category=args.category,
            dry_run=args.dry_run,
            no_cache=args.no_cache,
        ))

        print_report(report)
        out_path = save_report(report, args.output)
        print(f"  Reporte guardado en: {out_path}\n")

        overall_pass = report["thresholds"]["overall_pass"]
        sys.exit(0 if overall_pass else 1)

    except KeyboardInterrupt:
        print("\nEvaluación interrumpida.")
        sys.exit(2)
    except Exception as e:
        log.error(f"Error crítico: {e}", exc_info=True)
        print(f"\nERROR: {e}")
        sys.exit(2)


if __name__ == "__main__":
    main()
