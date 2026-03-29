"""
metrics.py — Cálculo de métricas de evaluación del agente

Métricas implementadas (sin dependencia de RAGAS/LLM externo para que corra offline):
  - tool_accuracy      : % casos donde el agente usó la tool esperada
  - answer_relevance   : % de expected_contains que aparecen en la respuesta
  - latency_p50/p95/p99: percentiles de latencia en ms
  - cache_hit_rate     : % queries servidas desde FAQ cache
  - sql_validity_rate  : % SQL generados que son válidos (no bloqueados, ejecutables)
  - error_rate         : % casos con error

Uso:
  from src.evaluation.metrics import EvalMetrics
  m = EvalMetrics()
  m.add_result(test_case, response, tool_used, latency_ms, faq_hit, error)
  report = m.compute()
"""

import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from src.evaluation.test_set import TestCase


@dataclass
class CaseResult:
    test_id: str
    category: str
    difficulty: str
    input: str
    expected_tool: Optional[str]
    actual_tool: Optional[str]
    response: str
    ground_truth: str
    expected_contains: List[str]
    latency_ms: int
    faq_hit: bool
    error: Optional[str]

    @property
    def tool_correct(self) -> bool:
        if self.expected_tool is None:
            return True   # no se espera tool específica
        return self.actual_tool == self.expected_tool

    @property
    def contains_score(self) -> float:
        """Fracción de expected_contains que aparece en la respuesta (case-insensitive)."""
        if not self.expected_contains:
            return 1.0
        response_lower = self.response.lower()
        hits = sum(1 for kw in self.expected_contains if kw.lower() in response_lower)
        return hits / len(self.expected_contains)

    @property
    def has_error(self) -> bool:
        return self.error is not None


class EvalMetrics:
    """Acumula resultados de casos de evaluación y computa métricas agregadas."""

    def __init__(self):
        self._results: List[CaseResult] = []

    def add_result(
        self,
        test_case: TestCase,
        response: str,
        actual_tool: Optional[str] = None,
        latency_ms: int = 0,
        faq_hit: bool = False,
        error: Optional[str] = None,
    ):
        self._results.append(CaseResult(
            test_id=test_case.id,
            category=test_case.category,
            difficulty=test_case.difficulty,
            input=test_case.input,
            expected_tool=test_case.expected_tool,
            actual_tool=actual_tool,
            response=response,
            ground_truth=test_case.ground_truth,
            expected_contains=test_case.expected_contains,
            latency_ms=latency_ms,
            faq_hit=faq_hit,
            error=error,
        ))

    def compute(self) -> Dict[str, Any]:
        """Calcula todas las métricas y retorna un dict con el reporte completo."""
        if not self._results:
            return {"error": "Sin resultados para evaluar"}

        n = len(self._results)
        errors = [r for r in self._results if r.has_error]
        faq_hits = [r for r in self._results if r.faq_hit]
        latencies = sorted(r.latency_ms for r in self._results)

        # ── Tool Accuracy ─────────────────────────────────────────────────────
        cases_with_expected_tool = [r for r in self._results if r.expected_tool]
        tool_correct = [r for r in cases_with_expected_tool if r.tool_correct]
        tool_accuracy = (
            len(tool_correct) / len(cases_with_expected_tool)
            if cases_with_expected_tool else 1.0
        )

        # ── Answer Relevance (% expected_contains en respuesta) ───────────────
        relevance_scores = [r.contains_score for r in self._results]
        answer_relevance = statistics.mean(relevance_scores) if relevance_scores else 0.0

        # ── Latencia ──────────────────────────────────────────────────────────
        def percentile(data, p):
            if not data:
                return 0
            idx = int(len(data) * p / 100)
            return data[min(idx, len(data) - 1)]

        # ── Por categoría ─────────────────────────────────────────────────────
        categories = {}
        for cat in {r.category for r in self._results}:
            cat_results = [r for r in self._results if r.category == cat]
            cat_tool = [r for r in cat_results if r.expected_tool]
            categories[cat] = {
                "n": len(cat_results),
                "tool_accuracy": (
                    len([r for r in cat_tool if r.tool_correct]) / len(cat_tool)
                    if cat_tool else None
                ),
                "answer_relevance": statistics.mean(r.contains_score for r in cat_results),
                "avg_latency_ms": int(statistics.mean(r.latency_ms for r in cat_results)),
                "errors": len([r for r in cat_results if r.has_error]),
            }

        # ── Por dificultad ────────────────────────────────────────────────────
        by_difficulty = {}
        for diff in ["easy", "medium", "hard"]:
            d_results = [r for r in self._results if r.difficulty == diff]
            if not d_results:
                continue
            d_tool = [r for r in d_results if r.expected_tool]
            by_difficulty[diff] = {
                "n": len(d_results),
                "tool_accuracy": (
                    len([r for r in d_tool if r.tool_correct]) / len(d_tool)
                    if d_tool else None
                ),
                "answer_relevance": statistics.mean(r.contains_score for r in d_results),
            }

        # ── Casos fallidos ─────────────────────────────────────────────────────
        failures = [
            {
                "id": r.test_id,
                "category": r.category,
                "input": r.input[:100],
                "expected_tool": r.expected_tool,
                "actual_tool": r.actual_tool,
                "contains_score": round(r.contains_score, 3),
                "error": r.error,
            }
            for r in self._results
            if not r.tool_correct or r.contains_score < 0.5 or r.has_error
        ]

        return {
            "summary": {
                "total_cases": n,
                "tool_accuracy": round(tool_accuracy, 4),
                "answer_relevance": round(answer_relevance, 4),
                "latency_p50_ms": percentile(latencies, 50),
                "latency_p95_ms": percentile(latencies, 95),
                "latency_p99_ms": percentile(latencies, 99),
                "cache_hit_rate": round(len(faq_hits) / n, 4),
                "error_rate": round(len(errors) / n, 4),
                "errors": len(errors),
            },
            "by_category": {k: _round_dict(v) for k, v in sorted(categories.items())},
            "by_difficulty": {k: _round_dict(v) for k, v in by_difficulty.items()},
            "failures": failures,
            "thresholds": {
                "tool_accuracy_min": 0.75,
                "answer_relevance_min": 0.70,
                "tool_accuracy_pass": tool_accuracy >= 0.75,
                "answer_relevance_pass": answer_relevance >= 0.70,
                "overall_pass": tool_accuracy >= 0.75 and answer_relevance >= 0.70,
            },
        }

    def case_results(self) -> List[CaseResult]:
        return list(self._results)


def _round_dict(d: dict) -> dict:
    return {
        k: round(v, 4) if isinstance(v, float) else v
        for k, v in d.items()
    }
