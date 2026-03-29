# Plan de Implementación: Agente Reclamos (Producción)

> Estado: EN PLANIFICACIÓN
> Inicio: 2026-03-28
> Directorio: `agente_reclamos/`

---

## Criterios de Verificación

Cada tarea se marca como completada **solo** cuando se demuestra que funciona mediante:
- Test unitario pasando, o
- Llamada a endpoint con respuesta exitosa, o
- Log/output visible confirmando el comportamiento

---

## FASE 1 — Infraestructura y Setup del Proyecto ✅ COMPLETADA (2026-03-28)

### 1.1 Estructura y configuración base
- [x] Crear estructura de directorios completa
- [x] `docker-compose.yml` con todos los servicios activos + comentados para escala
- [x] `.env.example` con todas las variables documentadas
- [x] `requirements.txt` con todas las dependencias y versiones fijadas
- [x] `.gitignore` adecuado (excluir .env, __pycache__, logs, data/backups)
- [x] `src/__init__.py` + todos los `__init__.py` de módulos

**Verificación**: ✅ `docker-compose up -d qdrant` → Container `agente_qdrant` running. `curl http://localhost:6333/healthz` → `healthz check passed`

### 1.2 Inicialización de bases de datos
- [x] `scripts/init_db.py` — crea SQLite con tabla `reclamos`, carga `reclamos_sinteticos.csv`
- [x] Crear índices SQLite (14 índices: barrio, tipo, resuelto, fecha, compuestos)
- [x] `scripts/init_db.py` también inicializa tablas `faq_cache`, `usage_metrics`, `index_metadata`
- [x] Verificar integridad: **64 rows cargadas** (el CSV tiene 64 reclamos + 1 header)

**Verificación**: ✅ `python scripts/init_db.py` → 64 reclamos, 4 tablas, 14 índices creados.
- Tablas: `reclamos`, `faq_cache`, `index_metadata`, `usage_metrics`
- `.index_state.json` creado en `data/`
- Encoding del terminal Windows (CP1252) muestra caracteres extraños en logs — solo cosmético, DB en UTF-8 correctamente.

---

## FASE 2 — Capa de Embeddings y Vector Store (Qdrant) ✅ COMPLETADA (2026-03-28)

### 2.1 Embedding model
- [x] `src/retrieval/embeddings.py` — wrapper de `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`
- [x] Interfaz abstracta `BaseEmbedder` con factory `get_embedder()` (preparada para swap)
- [x] Test: dim=384, norm=1.0 (normalizado para cosine similarity) ✅

### 2.2 Qdrant vector store
- [x] `src/retrieval/qdrant_store.py`:
  - Conexión a Qdrant local (Docker)
  - Colección `reclamos` con vectores 384-dim, distancia Cosine, HNSW config
  - Payload indexes para filtrado eficiente (barrio, tipo_reclamo, resuelto, ciudad_id)
  - `upsert_documents()` con batch processing
  - `search()` con pre-filtros Qdrant (barrio, tipo, resuelto, ciudad_id, fechas)
  - `hybrid_search()` — semántico + filtros exactos combinados
  - `search_by_vector()` — para HyDE (vector pre-computado)
  - `SearchResult.to_text()` — formato legible para el prompt del agente

### 2.3 Indexador y Backup
- [x] `scripts/reindex.py` — indexado completo e incremental con `--full` / `--dry-run`
- [x] `scripts/backup.py` — snapshot Qdrant, retención 7 backups, log en `logs/backup.log`

**Verificación**: ✅ Todos los tests pasaron:
- 64 puntos indexados en Qdrant (status: green)
- Búsqueda semántica: "luminaria apagada" → Alumbrado score=0.746 ✅
- Filtro barrio=Centro: todos los resultados son de Centro ✅
- Filtro resuelto=no: 16 sin resolver (coincide con SQLite) ✅
- Centro: 21 reclamos (coincide con SQLite) ✅
- Backup: snapshot creado, retención gestionada ✅
- Lección: `sqlite3.Row` no tiene `.get()` — usar `dict(row)` para acceso seguro

---

## FASE 3 — Core del Agente (LangGraph) ✅ COMPLETADA (2026-03-28)

### 3.1 Memoria persistida en disco
- [x] `src/agent/memory.py`: `BaseMemory` + `DiskMemory`
  - JSON por sesión en `data/conversations/{session_id}.json`
  - `load/append/save/clear/exists/get_window`
  - Ventana deslizante configurable (MEMORY_WINDOW_SIZE)
  - `to_langchain_messages()` para integración directa con el grafo

### 3.2 System Prompt
- [x] `src/agent/prompts.py`:
  - `build_system_prompt()` con barrios y tipos cargados dinámicamente de SQLite
  - Parámetros: `ciudad`, `descripcion`, `barrios`, `tipos_reclamo`
  - `REWRITE_SIMPLE_PROMPT` y `HYDE_PROMPT` para Fase 4 (query rewriting)
  - Multi-localidad: override completo por parámetros ✅

### 3.3 LangGraph Agent + FAQ Cache stub
- [x] `src/database/faq_cache.py`: `BaseFAQCache` + `NullFAQCache` + `SQLiteFAQCache` (activar en Fase 5)
- [x] `src/agent/agent.py`:
  - `AgentState`: messages (add_messages), session_id, faq_hit, tool_used, metadata
  - Nodos: `faq_check` → `assistant` → (con tools) → `tools` → loop
  - `create_agent(tools, system_prompt, session_id)` factory
  - `build_initial_state()`: carga historial de disco automáticamente
  - `stream_agent_response()`: generador async con SSE format

**Verificación**: ✅
- Memoria: 3 msgs escritos, reinicio Python, 3 msgs recuperados ✅
- Prompt: 2702 chars, barrios/tipos dinámicos de DB ✅
- Grafo: nodos `[__start__, faq_check, assistant, __end__]` compilados ✅
- Live test: respuesta coherente del LLM en 6.5s ✅
- Streaming: 44 tokens en 3.8s, formato SSE correcto ✅

---

## FASE 4 — Tools del Agente ✅ COMPLETADA (2026-03-28)

### 4.1 Query Rewriter (prerequisito para tool principal)
- [x] `src/agent/rewriter.py`:
  - `simple_rewrite(query)` — reformula con vocabulario del dominio
  - `hyde_rewrite(query)` — genera documento hipotético + embed
  - Estrategia: primero `simple_rewrite`, fallback a `hyde_rewrite` si similitud < umbral
  - Pipeline completo: `query → rewriter → retriever → resultados`

**Verificación**: `simple_rewrite("hay problemas con la luz")` → `"Reclamos de alumbrado público sin resolver"`. `hyde_rewrite(...)` devuelve embedding shape (384,).

### 4.2 Tool: `buscar_reclamos_pro`
- [x] `query + barrio + tipo_reclamo + solo_sin_resolver`
- [x] Pipeline: `query → simple_rewrite → HyDE fallback → Qdrant hybrid_search`

### 4.3 Tool: `consultar_estadisticas`
- [x] Text-to-SQL: genera, valida (bloquea DROP/DELETE/etc.), ejecuta y formatea
- [x] SQL generado: `SELECT barrio, COUNT(*) ... GROUP BY barrio ORDER BY COUNT(*) DESC`

### 4.4 Tool: `buscar_por_fecha`
- [x] Parámetros: `fecha_inicio`, `fecha_fin`, `tipo_reclamo`, `barrio`
- [x] Query SQLite con BETWEEN + resumen de resueltos/pendientes

### 4.5 Tool: `buscar_por_proximidad`
- [x] Haversine implementado, radio configurable, ordenado por distancia
- [x] 0.3km → 23 reclamos cerca del punto de prueba

**Lección clave**: HuggingFace nscale router rechaza `bind_tools()` (OpenAI format).
Implementado JSON tool calling prompt-based — agnóstico al provider.

**Verificación end-to-end** ✅ (sesiones independientes, sin historial):
| Pregunta | Tool esperada | Tool usada | OK |
|----------|--------------|------------|-----|
| cuántos sin resolver por barrio | consultar_estadisticas | consultar_estadisticas | ✅ |
| alumbrado pendientes en Centro | buscar_reclamos_pro | buscar_reclamos_pro | ✅ |
| reclamos en enero 2025 | buscar_por_fecha | buscar_por_fecha | ✅ |
| problemas cerca de coords | buscar_por_proximidad | buscar_por_proximidad | ✅ |

---

## FASE 5 — FAQ Cache (SQLite con abstracción) ✅ COMPLETADA (2026-03-28)

### 5.1 Interfaz abstracta y implementación SQLite
- [x] `src/database/faq_cache.py`: `BaseFAQCache` + `NullFAQCache` + `SQLiteFAQCache`
  - Interfaz abstracta con `find_similar`, `store`, `increment_hits`, `clear_expired`, `stats`
  - `SQLiteFAQCache`: cosine similarity en embeddings, TTL (30 días), threshold=0.90
  - `CacheHit` / `CacheMiss` dataclasses, multi-locality con `ciudad_id`
  - Factory `get_faq_cache()` + `reset_faq_cache()`: `null` | `sqlite` (futuro: `redis`)
- [x] `.env` actualizado: `FAQ_BACKEND=sqlite`
- [x] `agent.py` actualizado: `AgentState.current_query`, almacenamiento auto en `make_assistant_node`
- [x] `scripts/manage_cache.py`: comandos `stats`, `list`, `clear`, `clear-expired`, `warm`, `test`

**Verificación**: ✅
- Exact match: sim=1.0 ✅
- Parafraseo (threshold 0.90): sim=0.946 → cache HIT ✅
- Pregunta diferente: sim < 0.90 → cache MISS ✅
- Agente almacena respuestas LLM en cache automáticamente (len >= 50 chars) ✅

---

## FASE 6 — API FastAPI con Streaming ✅ COMPLETADA (2026-03-29)

### 6.1 Modelos Pydantic
- [x] `src/api/models.py`: `ChatRequest`, `ChatResponse`, `HealthResponse`, `MetricsResponse`,
  `ConversationHistoryResponse`, `ReindexRequest/Response`, `BackupResponse`

### 6.2 Endpoints
- [x] `src/api/routes/chat.py`:
  - `POST /chat` — SSE streaming (`stream=true`) o JSON (`stream=false`)
  - Singleton del grafo LangGraph: compilado una vez al startup
  - Manejo de errores dentro del stream (event type=error)
- [x] `src/api/routes/metrics.py`:
  - `GET /health` — SQLite (64 reclamos ✅), Qdrant ✅, FAQ cache ✅
  - `GET /metrics` — total_queries, faq_hit_rate, p95_latency, tools_used, faq_cache stats
  - `GET /metrics/conversations/{session_id}` — historial desde disco
  - `POST /admin/reindex` — subprocess reindex.py (full/incremental/dry-run)
  - `POST /admin/backup` — subprocess backup.py

### 6.3 App principal
- [x] `src/api/main.py`:
  - CORS configurado
  - Lifespan: inicializa conexiones al startup, cierra al shutdown
  - Lifespan: pre-compila grafo LangGraph al startup
  - Middleware de logging de requests (método, path, status, latency_ms)
  - Manejo global de excepciones (500 JSON)
  - CORS configurable via CORS_ORIGINS env

**Verificación**: ✅
- TestClient: `/health` → 200 `{status: ok, services: {sqlite: ok (64 reclamos), qdrant: ok, faq_cache: ok}}` ✅
- TestClient: `/metrics` → 200 con faq_cache stats ✅
- Rutas registradas: POST /chat, GET /health, GET /metrics, GET /metrics/conversations/{session_id}, POST /admin/reindex, POST /admin/backup ✅

---

## FASE 7 — Logging Estructurado y Observabilidad ✅ COMPLETADA (2026-03-29)

### 7.1 Sistema de logs (dos archivos separados)
- [x] `src/observability/logging_setup.py`:
  - `JSONFormatter`: cada línea es JSON completo con todos los campos
  - `logs/agent.log`: session_id, user_message, tool_used, faq_hit, response_preview, error
  - `logs/metrics.log`: latency_ms, tokens, model, qdrant_ms, sql_ms, llm_ms
  - Rotación `TimedRotatingFileHandler`: midnight, backupCount=30
  - `log_agent_event()` + `log_metrics_event()` helpers
  - `_persist_usage_metrics()`: inserta en SQLite `usage_metrics` para `/metrics` endpoint
  - Integrado en `chat.py`: logging en SSE y modo no-streaming
  - `setup_logging()` llamado en lifespan de `main.py`

### 7.2 LangSmith (opcional)
- [x] `src/observability/langsmith.py`:
  - `setup_langsmith()`: activa si LANGSMITH_API_KEY + LANGSMITH_TRACING=true
  - No-op silencioso si falta la key o el paquete
  - `@trace_fn(run_name)`: decorador sync/async con fallback a ejecución directa
  - `log_feedback()`: registra scores en LangSmith

### 7.3 Sistema de alertas
- [x] `src/observability/alerts.py`:
  - `AlertMonitor.check()`: 3 checks (error_rate, latency_p95, qdrant)
  - Ventana configurable: ALERT_WINDOW_MINUTES=10
  - Umbrales: ALERT_ERROR_RATE=0.05, ALERT_LATENCY_P95_MS=10000
  - Alertas escritas en logger raíz con nivel CRITICAL/WARNING
- [x] `scripts/check_health.py`: cronjob, exit codes (0/1/2), output JSON o texto

**Verificación**: ✅
- `logs/agent.log` genera JSON con campos: timestamp, level, session_id, user_message, tool_used, faq_hit, response_preview ✅
- `logs/metrics.log` genera JSON con campos: latency_ms, tokens, model, qdrant_ms, llm_ms ✅
- `python scripts/check_health.py --json` → `{"alerts": 0, "critical": 0, "warnings": 0}` ✅

---

## FASE 8 — Evaluación y Test Set ✅ COMPLETADA (2026-03-29)

### 8.1 Test set de evaluación
- [x] `src/evaluation/test_set.py`:
  - 20 casos: 5 semantica + 5 estadisticas + 5 fecha + 5 proximidad
  - `TestCase` dataclass: id, input, expected_tool, expected_contains, ground_truth, category, difficulty
  - 8 easy / 7 medium / 5 hard
  - Helpers: `get_test_set(category, difficulty)`, `summary()`

### 8.2 Métricas automáticas
- [x] `src/evaluation/metrics.py`:
  - `CaseResult`: tool_correct, contains_score (fracción de expected_contains en respuesta)
  - `EvalMetrics.compute()`: tool_accuracy, answer_relevance, latency P50/P95/P99, cache_hit_rate, error_rate
  - Desglose por categoría y dificultad
  - Lista de casos fallidos con detalle
  - Thresholds: tool_accuracy >= 0.75, answer_relevance >= 0.70
- [x] `scripts/run_evaluation.py`:
  - `--dry-run`, `--category`, `--no-cache`, `--output`
  - Stdout UTF-8 (fix Windows CP1252)
  - Exit codes: 0=PASS, 1=FAIL, 2=error crítico
  - Guarda `reports/eval_YYYYMMDD_HHMMSS.json` + `eval_latest.json`

**Verificación**: ✅
- `python scripts/run_evaluation.py --dry-run` → 20 casos, reporte JSON generado ✅
- `reports/eval_latest.json` keys: summary, by_category, by_difficulty, failures, thresholds, meta ✅
- Exit code 1 correcto (dry-run sin LLM da 0% — esperado) ✅

---

## FASE 9 — CI/CD ✅ COMPLETADA (2026-03-29)

### 9.1 Pipeline de evaluación
- [x] `.github/workflows/evaluate.yml`:
  - Triggers: push/PR a main + workflow_dispatch (con inputs: category, no_cache)
  - Services: qdrant (Docker, health check integrado)
  - Steps: checkout → python 3.11 → pip install → .env CI → init_db → reindex --full → run_evaluation
  - Falla con exit 1 si tool_accuracy < 0.75 o answer_relevance < 0.70
  - Sube `reports/eval_latest.json` como artefacto (30 días)
  - Comenta tabla de resultados en PR via actions/github-script
  - Secret requerido: `HF_TOKEN`
- [x] `.github/workflows/health_check.yml`:
  - Triggers: workflow_dispatch + workflow_call (reusable)
  - Checks: GET /health → status ok/degraded, POST /chat → campo 'response', GET /metrics → 'total_queries'

**Verificación**: ✅ YAML válido (yaml.safe_load OK) | triggers=[push, pull_request, workflow_dispatch] | 9 steps en job evaluate ✅

---

## FASE 10 — Operaciones ✅ COMPLETADA (2026-03-29)

### 10.1 Runbook
- [x] `docs/runbook.md`: 10 secciones:
  - Arquitectura del sistema (diagrama ASCII)
  - Startup y shutdown
  - Qdrant caído (diagnóstico + 3 soluciones)
  - LLM timeout (diagnóstico + opciones A/B/C)
  - SQLite corrupta (PRAGMA integrity_check + reparación)
  - Reindexado manual (incremental, completo, dry-run, vía API)
  - Restaurar backup de Qdrant (snapshots)
  - Limpiar logs y liberar espacio
  - Crontab recomendado (reindex, backup, health, rotate, cache)
  - Diagnóstico rápido (comandos de una línea)

### 10.2 Scripts operacionales
- [x] `scripts/rotate_logs.py`: elimina archivos `.log.*` > N días, `--dry-run`, `--verbose`
- [x] `scripts/analyze_conversations.py`: sesiones + métricas, keywords frecuentes, errores
  - `--last N`, `--session ID`, `--errors`, `--json`, `--metrics-only`, `--sessions-only`

**Verificación**: ✅
- `rotate_logs.py --dry-run`: 3 archivos conservados, 0 eliminados (todos recientes) ✅
- `analyze_conversations.py`: 8 sesiones, 11 turnos, top keyword "reclamos" (7 veces) ✅

---

## Resumen de Fases

| Fase | Descripción | Estado |
|------|-------------|--------|
| 1 | Infraestructura + Setup | ⬜ Pendiente |
| 2 | Embeddings + Qdrant | ⬜ Pendiente |
| 3 | Core Agent (LangGraph) | ⬜ Pendiente |
| 4 | Tools del agente | ⬜ Pendiente |
| 5 | FAQ Cache (SQLite) | ⬜ Pendiente |
| 6 | API FastAPI + Streaming | ⬜ Pendiente |
| 7 | Logging + Observabilidad | ⬜ Pendiente |
| 8 | Evaluación + Test Set | ⬜ Pendiente |
| 9 | CI/CD | ⬜ Pendiente |
| 10 | Operaciones + Runbook | ⬜ Pendiente |

---

## Revisión de Resultados

*(Se completa al finalizar cada fase)*

---

## Notas de Arquitectura

- Todo el código usa interfaces abstractas para facilitar migración (ver `plan_migracion.md`)
- Los prompts tienen parámetro `ciudad` para ser multi-localidad
- El agente funciona sin LangSmith (configurable vía .env)
- SQLite → Redis: cambio de driver sin tocar lógica de negocio
