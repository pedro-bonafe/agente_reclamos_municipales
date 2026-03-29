# Agente de Reclamos Municipales

Sistema de inteligencia artificial para gestión y consulta de reclamos municipales mediante lenguaje natural. Permite a ciudadanos y operadores consultar, buscar y analizar reclamos usando preguntas en español sin necesidad de conocer SQL ni interfaces específicas.

---

## Índice

1. [Características principales](#características)
2. [Arquitectura del sistema](#arquitectura)
3. [Lógica de procesamiento](#lógica)
4. [Componentes](#componentes)
5. [Estructura del proyecto](#estructura)
6. [Requisitos](#requisitos)
7. [Instalación y configuración](#instalación)
8. [Puesta en marcha](#puesta-en-marcha)
9. [API REST](#api)
10. [Herramientas disponibles](#herramientas)
11. [FAQ Cache](#faq-cache)
12. [Escalabilidad](#escalabilidad)
13. [Operaciones y mantenimiento](#operaciones)
14. [Evaluación de calidad](#evaluación)
15. [CI/CD](#cicd)

---

## Características principales {#características}

- **Lenguaje natural**: el usuario pregunta en español coloquial, el agente interpreta y responde
- **4 modos de búsqueda**: semántica (vectorial), estadística (SQL), por fecha y por proximidad geográfica
- **FAQ Cache**: respuestas frecuentes en <10ms via similitud semántica (threshold 0.90)
- **Memoria de sesión**: historial por conversación persistido en disco, ventana deslizante configurable
- **Streaming SSE**: respuestas progresivas token a token via Server-Sent Events
- **Logging estructurado**: JSON en `agent.log` y `metrics.log` con rotación diaria
- **Evaluación automática**: test set de 20 preguntas con métricas de tool accuracy y relevancia
- **Multi-localidad**: prompts y datos adaptables a cualquier municipio sin cambios de código
- **Model-agnostic**: JSON tool calling funciona con cualquier LLM (HuggingFace, Claude, GPT-4o)

---

## Arquitectura del sistema {#arquitectura}

```
                        ┌─────────────────────────────────────┐
                        │           USUARIO / CLIENTE          │
                        │   (browser, curl, app, Swagger UI)   │
                        └────────────────┬────────────────────┘
                                         │ HTTP
                        ┌────────────────▼────────────────────┐
                        │         FastAPI  (:8000)             │
                        │  POST /chat  (SSE streaming / JSON)  │
                        │  GET  /health | /metrics             │
                        │  POST /admin/reindex | /admin/backup │
                        └────────────────┬────────────────────┘
                                         │
                        ┌────────────────▼────────────────────┐
                        │         LangGraph Agent              │
                        │                                      │
                        │  START                               │
                        │    │                                 │
                        │  faq_check ──── HIT ──────────► END │
                        │    │ MISS                            │
                        │  assistant ◄──────────────────┐     │
                        │    │                           │     │
                        │  json_tools_condition          │     │
                        │    ├── tool call ──► tools ────┘     │
                        │    └── no tool  ──────────────► END  │
                        └──────┬──────────────┬───────────────┘
                               │              │
              ┌────────────────▼──┐    ┌──────▼──────────────┐
              │   LLM (Qwen 32B)  │    │   4 Tools           │
              │   HuggingFace     │    │   (ver sección)     │
              │   ~5-15s/resp.    │    └──────┬──────────────┘
              └───────────────────┘           │
                                    ┌─────────▼──────────────┐
                                    │   Fuentes de datos     │
                                    │                        │
                                    │  ┌─────────────────┐  │
                                    │  │ Qdrant (:6333)  │  │
                                    │  │ Vector Store    │  │
                                    │  │ 384 dims HNSW   │  │
                                    │  └─────────────────┘  │
                                    │  ┌─────────────────┐  │
                                    │  │ SQLite          │  │
                                    │  │ reclamos.db     │  │
                                    │  │ 14 índices      │  │
                                    │  └─────────────────┘  │
                                    └────────────────────────┘
```

### Flujo de una consulta

```
Usuario: "cuántos reclamos de alumbrado hay sin resolver en Centro?"
   │
   ▼
[1] FAQ Cache (SQLite)
    ¿Existe respuesta similar (cosine sim >= 0.90)?
    ├── SÍ → respuesta en <10ms  ✓
    └── NO → continuar
   │
   ▼
[2] LLM recibe: system prompt + historial + pregunta del usuario
    LLM decide: ¿necesito una herramienta?
    └── Responde JSON: {"tool": "consultar_estadisticas", "args": {"pregunta": "..."}}
   │
   ▼
[3] Tool ejecutada: genera SQL → valida → ejecuta → formatea resultado
    Resultado se agrega al contexto del LLM
   │
   ▼
[4] LLM genera respuesta final en español
    └── Se guarda en FAQ cache (si longitud >= 50 chars)
    └── Se guarda en memoria de sesión (disco)
   │
   ▼
[5] Respuesta streameada token a token via SSE al cliente
```

---

## Lógica de procesamiento {#lógica}

### JSON Tool Calling (model-agnostic)

El agente usa un sistema propio de tool calling basado en JSON en lugar del native function calling de los LLMs. Esto permite compatibilidad con cualquier modelo de texto, incluyendo los disponibles en HuggingFace que no soportan el formato OpenAI tools.

El LLM responde con JSON cuando quiere llamar una herramienta:
```json
{"tool": "buscar_reclamos_pro", "args": {"query": "alumbrado sin resolver", "barrio": "Centro"}}
```

El agente parsea ese JSON, ejecuta la herramienta real, y vuelve a invocar al LLM con el resultado. Si el LLM responde en texto libre (sin JSON), esa es la respuesta final.

**Ventaja**: cuando se migre a Claude o GPT-4o, se activa `USE_NATIVE_TOOL_CALLING=true` sin cambiar ninguna tool ni lógica de negocio.

### Query Rewriting

Antes de buscar en Qdrant, la pregunta del usuario pasa por un proceso de reescritura:

1. **Simple rewrite**: el LLM reformula la pregunta con vocabulario del dominio municipal
   - `"hay problemas con la luz"` → `"reclamos de alumbrado público sin resolver"`
2. **HyDE fallback**: si el top score de la búsqueda con simple rewrite es < 0.40, se genera un documento hipotético completo y se usa su embedding para buscar
   - Estrategia: generar "cómo se vería un reclamo que responda esta pregunta" → embedding de ese documento → búsqueda por vector

### FAQ Cache con similitud semántica

El cache no usa matching exacto de texto, sino similitud de embeddings:
- La pregunta nueva se embedea con MiniLM (384 dims)
- Se compara cosine similarity contra todos los embeddings guardados
- Si la similitud supera 0.90, se retorna la respuesta sin llamar al LLM
- Esto captura parafraseos: "reclamos pendientes" ≈ "reclamos sin resolver" (sim=0.946)

### Text-to-SQL con validación

La tool `consultar_estadisticas` genera SQL desde lenguaje natural y aplica múltiples capas de protección:
- **Bloqueo de palabras peligrosas**: INSERT, UPDATE, DELETE, DROP, ALTER, TRUNCATE, EXEC, PRAGMA
- **Forzado de LIMIT**: si el SQL generado no tiene LIMIT, se agrega `LIMIT 50` automáticamente
- **Validación de SELECT**: solo acepta consultas que comiencen con SELECT (después de parsear bloques markdown)

---

## Componentes {#componentes}

### `src/agent/`

| Archivo | Responsabilidad |
|---|---|
| `agent.py` | Grafo LangGraph: nodos, edges, estado, streaming SSE, JSON tool calling |
| `llm.py` | Singleton del LLM — factory con soporte HuggingFace (extensible a otros providers) |
| `memory.py` | `DiskMemory`: JSON por sesión en `data/conversations/`, ventana deslizante |
| `prompts.py` | System prompt dinámico (barrios y tipos cargados de SQLite), prompts de reescritura |
| `rewriter.py` | `simple_rewrite` + `hyde_embed` + `rewrite_and_search` con fallback automático |
| `tools.py` | 4 tools LangChain: buscar_reclamos_pro, consultar_estadisticas, buscar_por_fecha, buscar_por_proximidad |

### `src/retrieval/`

| Archivo | Responsabilidad |
|---|---|
| `embeddings.py` | `BaseEmbedder` abstracto + `SentenceTransformerEmbedder` (MiniLM 384 dims, normalizado) |
| `qdrant_store.py` | `QdrantStore`: colección HNSW cosine, upsert batch, búsqueda con prefiltros, HyDE vector search |

### `src/database/`

| Archivo | Responsabilidad |
|---|---|
| `faq_cache.py` | `BaseFAQCache` + `NullFAQCache` + `SQLiteFAQCache`; factory `get_faq_cache()` |

### `src/api/`

| Archivo | Responsabilidad |
|---|---|
| `main.py` | App FastAPI: lifespan, CORS, middleware de logging, error handler global |
| `models.py` | Modelos Pydantic: request/response para todos los endpoints |
| `routes/chat.py` | `POST /chat`: SSE streaming o JSON; singleton del grafo LangGraph |
| `routes/metrics.py` | `/health`, `/metrics`, `/metrics/conversations/{id}`, `/admin/reindex`, `/admin/backup` |

### `src/observability/`

| Archivo | Responsabilidad |
|---|---|
| `logging_setup.py` | `JSONFormatter`, dos archivos de log con rotación diaria, `log_agent_event` / `log_metrics_event`, persiste en SQLite |
| `langsmith.py` | Tracing opcional: `setup_langsmith()`, `@trace_fn()`, `log_feedback()` |
| `alerts.py` | `AlertMonitor`: error rate, latencia P95, disponibilidad Qdrant |

### `src/evaluation/`

| Archivo | Responsabilidad |
|---|---|
| `test_set.py` | 20 `TestCase`: 4 categorías × 5 preguntas, 3 niveles de dificultad |
| `metrics.py` | `EvalMetrics`: tool accuracy, answer relevance (keyword-based), latencia percentiles |

### `scripts/`

| Script | Uso |
|---|---|
| `init_db.py` | Crea SQLite (4 tablas, 14 índices), carga CSV |
| `reindex.py` | Indexa reclamos en Qdrant (incremental o completo) |
| `backup.py` | Snapshot de Qdrant con retención configurable |
| `manage_cache.py` | `stats` / `list` / `clear` / `clear-expired` / `warm` / `test` |
| `check_health.py` | Health check para crontab, exit codes 0/1/2 |
| `run_evaluation.py` | Evaluación completa con reporte JSON |
| `rotate_logs.py` | Limpieza de logs según retención |
| `analyze_conversations.py` | Análisis de sesiones y métricas de performance |

---

## Estructura del proyecto {#estructura}

```
agente_reclamos/
├── .env                          # Variables de entorno (no commitear)
├── .env.example                  # Plantilla de variables
├── .gitignore
├── requirements.txt              # Dependencias con versiones fijadas
├── docker-compose.yml            # Qdrant activo + servicios de escala comentados
│
├── data/
│   ├── reclamos.db               # SQLite: reclamos, faq_cache, usage_metrics
│   ├── reclamos_sinteticos.csv   # Dataset de 64 reclamos para desarrollo
│   ├── conversations/            # Historial de sesiones (JSON por sesión)
│   ├── backups/                  # Snapshots de Qdrant
│   └── .index_state.json         # Timestamp del último reindexado
│
├── logs/
│   ├── agent.log                 # Eventos de conversación (JSON, rotación diaria)
│   └── metrics.log               # Métricas de performance (JSON, rotación diaria)
│
├── reports/
│   ├── eval_latest.json          # Último reporte de evaluación
│   └── eval_YYYYMMDD_HHMMSS.json # Reportes históricos
│
├── src/
│   ├── agent/
│   │   ├── agent.py              # Grafo LangGraph principal
│   │   ├── llm.py                # Factory del LLM (singleton)
│   │   ├── memory.py             # Memoria persistida en disco
│   │   ├── prompts.py            # System prompt dinámico
│   │   ├── rewriter.py           # Query rewriting + HyDE
│   │   └── tools.py              # 4 herramientas del agente
│   ├── api/
│   │   ├── main.py               # App FastAPI
│   │   ├── models.py             # Modelos Pydantic
│   │   └── routes/
│   │       ├── chat.py           # POST /chat
│   │       └── metrics.py        # /health, /metrics, /admin/*
│   ├── database/
│   │   └── faq_cache.py          # FAQ cache con interfaz abstracta
│   ├── evaluation/
│   │   ├── metrics.py            # Cálculo de métricas
│   │   └── test_set.py           # 20 casos de evaluación
│   ├── observability/
│   │   ├── alerts.py             # Monitor de alertas
│   │   ├── langsmith.py          # Tracing opcional
│   │   └── logging_setup.py      # Logging estructurado JSON
│   └── retrieval/
│       ├── embeddings.py         # Wrapper MiniLM + interfaz abstracta
│       └── qdrant_store.py       # Vector store con filtros y HyDE
│
├── scripts/
│   ├── init_db.py
│   ├── reindex.py
│   ├── backup.py
│   ├── manage_cache.py
│   ├── check_health.py
│   ├── run_evaluation.py
│   ├── rotate_logs.py
│   └── analyze_conversations.py
│
├── docs/
│   └── runbook.md                # Procedimientos operacionales
│
├── tasks/
│   ├── todo.md                   # Plan de 10 fases con estado
│   └── lessons.md                # Lecciones aprendidas
│
├── plan_migracion.md             # 7 migraciones documentadas
│
└── .github/
    └── workflows/
        ├── evaluate.yml          # Pipeline CI/CD de evaluación
        └── health_check.yml      # Smoke tests post-deploy
```

---

## Requisitos {#requisitos}

- Python 3.11+
- Docker y Docker Compose
- Token de HuggingFace (`HF_TOKEN`) con acceso al modelo Qwen

**Hardware mínimo (desarrollo):**
- RAM: 4 GB
- Disco: 2 GB libres
- CPU: cualquiera (embeddings en CPU, modelo en HuggingFace cloud)

---

## Instalación y configuración {#instalación}

### 1. Clonar y crear entorno virtual

```bash
git clone <repo>
cd agente_reclamos
python -m venv venv
source venv/bin/activate        # Linux/Mac
# venv\Scripts\activate         # Windows
pip install -r requirements.txt
```

### 2. Configurar variables de entorno

```bash
cp .env.example .env
```

Editar `.env` con los valores reales:

```env
# LLM
LLM_PROVIDER=huggingface
LLM_MODEL=Qwen/Qwen2.5-Coder-32B-Instruct
HF_TOKEN=hf_...                       # Requerido

# Vector DB
QDRANT_URL=http://localhost:6333
QDRANT_COLLECTION=reclamos
EMBEDDING_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2

# Base de datos
DB_PATH=data/reclamos.db
CSV_PATH=data/reclamos_sinteticos.csv

# FAQ Cache
FAQ_BACKEND=sqlite                    # null | sqlite | redis (futuro)
FAQ_CACHE_TTL_DAYS=30
FAQ_SIMILARITY_THRESHOLD=0.90

# Localidad
CIUDAD=la ciudad
LOCALIDAD_DESCRIPCION=Sistema de gestión de reclamos municipales

# Observabilidad (opcional)
LANGSMITH_API_KEY=lsv2_...
LANGSMITH_TRACING=false
LANGSMITH_PROJECT=agente-reclamos
```

### 3. Levantar Qdrant

```bash
docker-compose up -d qdrant
curl http://localhost:6333/healthz
# Esperado: "healthz check passed"
```

### 4. Inicializar base de datos

```bash
python scripts/init_db.py
# Crea SQLite con 4 tablas, 14 índices, carga 64 reclamos sintéticos
```

### 5. Indexar en Qdrant

```bash
python scripts/reindex.py --full
# Indexa los 64 reclamos en la colección vectorial
```

---

## Puesta en marcha {#puesta-en-marcha}

```bash
uvicorn src.api.main:app --host 0.0.0.0 --port 8000
```

Verificar que todo funciona:

```bash
curl http://localhost:8000/health
```

Respuesta esperada:
```json
{
  "status": "ok",
  "services": {
    "sqlite":    {"status": "ok", "detail": "64 reclamos"},
    "qdrant":    {"status": "ok", "detail": "healthz check passed"},
    "faq_cache": {"status": "ok", "detail": "backend=sqlite entries=0"}
  },
  "version": "1.0.0"
}
```

La documentación interactiva (Swagger UI) queda disponible en:
```
http://localhost:8000/docs
```

---

## API REST {#api}

### `POST /chat` — Conversación con el agente

**Modo streaming (SSE)** — default:
```bash
curl -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "cuántos reclamos hay sin resolver en Centro?", "session_id": "usuario-123"}'
```

Eventos SSE:
```
data: {"type": "token",  "content": "Hay "}
data: {"type": "token",  "content": "16 reclamos..."}
data: {"type": "tool",   "name": "consultar_estadisticas", "input": {...}}
data: {"type": "done",   "metadata": {"latency_ms": 3200, "session_id": "usuario-123"}}
data: {"type": "error",  "content": "..."}  ← solo si hay error
```

**Modo JSON** (`stream: false`):
```bash
curl -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "qué pasó en enero?", "session_id": "s1", "stream": false}'
```

```json
{
  "response": "En enero de 2025 se registraron 12 reclamos...",
  "session_id": "s1",
  "tool_used": "buscar_por_fecha",
  "faq_hit": false,
  "latency_ms": 4100
}
```

### `GET /health`

Estado de los servicios dependientes (SQLite, Qdrant, FAQ cache).

### `GET /metrics`

Estadísticas de uso: total de queries, tasa de FAQ hits, latencia P50/P95, tools más usadas, error rate.

### `GET /metrics/conversations/{session_id}`

Historial completo de una sesión de conversación.

### `POST /admin/reindex`

```bash
curl -X POST http://localhost:8000/admin/reindex \
  -H "Content-Type: application/json" \
  -d '{"full": false, "dry_run": false}'
```

### `POST /admin/backup`

Crea un snapshot de Qdrant y lo guarda en `data/backups/`.

---

## Herramientas disponibles {#herramientas}

El agente selecciona automáticamente la herramienta correcta según la pregunta:

### `buscar_reclamos_pro`
Búsqueda semántica vectorial en Qdrant con filtros opcionales.

**Parámetros**: `query`, `barrio`, `tipo_reclamo`, `solo_sin_resolver`

**Pipeline**: pregunta → simple_rewrite → búsqueda HNSW cosine → HyDE fallback si score < 0.40

**Ejemplo de activación**: *"problemas con la luz en el barrio Centro"*, *"espacios verdes en mal estado"*

---

### `consultar_estadisticas`
Text-to-SQL: genera, valida y ejecuta una consulta SQL sobre los datos de reclamos.

**Parámetros**: `pregunta` (texto libre)

**Protecciones**: bloquea INSERT/UPDATE/DELETE/DROP/ALTER/TRUNCATE; fuerza LIMIT 50; solo SELECT

**Ejemplo de activación**: *"cuántos reclamos hay por barrio"*, *"porcentaje de reclamos resueltos"*

---

### `buscar_por_fecha`
Búsqueda en SQLite filtrada por rango de fechas.

**Parámetros**: `fecha_inicio` (YYYY-MM-DD), `fecha_fin` (YYYY-MM-DD), `tipo_reclamo`, `barrio`

**Ejemplo de activación**: *"reclamos en enero 2025"*, *"qué pasó entre febrero y marzo"*

---

### `buscar_por_proximidad`
Búsqueda geográfica usando la fórmula de Haversine.

**Parámetros**: `latitud`, `longitud`, `radio_km` (default: 1.0), `solo_sin_resolver`

**Ejemplo de activación**: *"problemas cerca de lat -34.6037, lon -58.3816"*, *"reclamos a 500 metros de aquí"*

---

## FAQ Cache {#faq-cache}

El sistema cachea respuestas del LLM usando embeddings semánticos:

```
Pregunta nueva → embedding (384 dims)
     │
     ▼
Comparar cosine similarity contra cache
     │
     ├── sim >= 0.90 → HIT: respuesta en <10ms (sin llamar al LLM)
     └── sim <  0.90 → MISS: se llama al LLM → respuesta se guarda en cache
```

**Gestión del cache:**

```bash
python scripts/manage_cache.py stats          # Estadísticas
python scripts/manage_cache.py list           # Top 20 entradas por hits
python scripts/manage_cache.py warm           # Pre-cargar preguntas frecuentes
python scripts/manage_cache.py clear-expired  # Borrar entradas vencidas (TTL 30 días)
python scripts/manage_cache.py test           # Test interactivo de similitud
python scripts/manage_cache.py clear          # Borrar todo el cache
```

**Parámetros configurables en `.env`:**
```env
FAQ_BACKEND=sqlite                # null (desactivado) | sqlite | redis (futuro)
FAQ_CACHE_TTL_DAYS=30             # Días hasta expiración
FAQ_SIMILARITY_THRESHOLD=0.90     # Umbral de similitud semántica
```

---

## Escalabilidad {#escalabilidad}

El proyecto está diseñado con interfaces abstractas en cada componente crítico, lo que permite migrar cada pieza de forma independiente. El plan completo está documentado en [plan_migracion.md](plan_migracion.md).

### Migraciones disponibles

| Migración | Qué cambia | Cuándo aplicar |
|---|---|---|
| **M1 — LLM** | Qwen → Claude / GPT-4o / Llama | Mayor precisión o tool calling nativo |
| **M2 — FAQ Cache** | SQLite → Redis | >1000 queries/día o múltiples instancias |
| **M3 — Auth** | Sin auth → API Keys → JWT | Antes de exponer a internet |
| **M4 — Embeddings** | MiniLM → E5-large / BGE-M3 | Mejor calidad semántica |
| **M5 — Multi-localidad** | 1 municipio → N municipios | Segunda localidad o datos reales |
| **M6 — Observabilidad** | Logs JSON → Prometheus + Grafana | Dashboard visual de métricas |
| **M7 — Scaling horizontal** | 1 instancia → N réplicas + Nginx | >100 req/min sostenidas |

### Preparación actual para escala

- **LLM**: `get_llm()` singleton con factory extensible — agregar un nuevo provider es implementar una función
- **FAQ Cache**: `BaseFAQCache` abstracto — `FAQ_BACKEND=redis` en `.env` activa Redis sin tocar el agente
- **Embeddings**: `BaseEmbedder` abstracto — cambiar modelo requiere solo nuevo `.env` + reindex
- **Memoria**: `BaseMemory` abstracto — migrar a Redis es crear `RedisMemory` sin cambiar el grafo
- **Docker Compose**: servicios Redis, PostgreSQL, Prometheus, Grafana y Nginx ya están definidos como bloques comentados, listos para descomentar

---

## Operaciones y mantenimiento {#operaciones}

### Crontab recomendado

```cron
# Reindexado incremental diario (solo registros nuevos)
0 3 * * * cd /path/to/agente_reclamos && python scripts/reindex.py >> logs/cron.log 2>&1

# Backup de Qdrant diario
0 4 * * * cd /path/to/agente_reclamos && python scripts/backup.py >> logs/cron.log 2>&1

# Health check cada 10 minutos
*/10 * * * * cd /path/to/agente_reclamos && python scripts/check_health.py --quiet >> logs/cron.log 2>&1

# Rotación manual de logs (los domingos)
0 2 * * 0 cd /path/to/agente_reclamos && python scripts/rotate_logs.py >> logs/cron.log 2>&1

# Limpieza de FAQ cache expirado (primer día del mes)
0 1 1 * * cd /path/to/agente_reclamos && python scripts/manage_cache.py clear-expired >> logs/cron.log 2>&1
```

### Diagnóstico rápido

```bash
# Estado general
python scripts/check_health.py --json

# Análisis de conversaciones y métricas de uso
python scripts/analyze_conversations.py

# Ver estadísticas del cache
python scripts/manage_cache.py stats

# Ver últimas métricas de performance (latencia, tools, FAQ hits)
python scripts/analyze_conversations.py --metrics-only
```

### Logs estructurados

Cada request genera entradas en dos archivos JSON:

**`logs/agent.log`** — eventos de conversación:
```json
{
  "timestamp": "2026-03-29T05:38:00Z",
  "session_id": "abc123",
  "user_message": "cuántos reclamos hay sin resolver?",
  "tool_used": "consultar_estadisticas",
  "faq_hit": false,
  "response_preview": "Hay 16 reclamos sin resolver..."
}
```

**`logs/metrics.log`** — métricas de performance:
```json
{
  "timestamp": "2026-03-29T05:38:01Z",
  "session_id": "abc123",
  "latency_ms": 3200,
  "model": "Qwen/Qwen2.5-Coder-32B-Instruct",
  "tool_used": "consultar_estadisticas",
  "faq_hit": false,
  "llm_ms": 2900,
  "sql_ms": 15
}
```

Para más procedimientos operacionales ver [docs/runbook.md](docs/runbook.md).

---

## Evaluación de calidad {#evaluación}

```bash
# Evaluación completa (llama al LLM, ~15 min)
python scripts/run_evaluation.py --no-cache

# Solo una categoría
python scripts/run_evaluation.py --category estadisticas

# Sin LLM (prueba la infraestructura)
python scripts/run_evaluation.py --dry-run
```

**Test set**: 20 preguntas en 4 categorías:
- `semantica` (5): búsqueda semántica vectorial → `buscar_reclamos_pro`
- `estadisticas` (5): estadísticas y SQL → `consultar_estadisticas`
- `fecha` (5): filtros temporales → `buscar_por_fecha`
- `proximidad` (5): búsqueda geográfica → `buscar_por_proximidad`

**Métricas calculadas**:

| Métrica | Descripción | Umbral mínimo |
|---|---|---|
| Tool Accuracy | % de casos donde se usó la herramienta correcta | 75% |
| Answer Relevance | % de keywords esperados presentes en la respuesta | 70% |
| Latencia P50/P95/P99 | Percentiles de tiempo de respuesta | — |
| Cache Hit Rate | % de queries servidas desde FAQ cache | — |
| Error Rate | % de casos con excepción | — |

El reporte se guarda en `reports/eval_latest.json` con desglose por categoría y dificultad.

---

## CI/CD {#cicd}

### `.github/workflows/evaluate.yml`

Se ejecuta en cada push y pull request a `main`. Levanta Qdrant como servicio Docker, inicializa los datos, corre la evaluación completa y falla el workflow si no se alcanzan los umbrales. Los resultados se comentan automáticamente en el PR.

**Secreto requerido en GitHub:** `HF_TOKEN`

### `.github/workflows/health_check.yml`

Smoke tests post-deploy: verifica que `/health`, `/chat` y `/metrics` respondan correctamente. Se invoca manualmente o desde otro workflow tras un deploy.

---

## Tecnologías utilizadas

| Categoría | Tecnología | Versión |
|---|---|---|
| Framework de agente | LangGraph | 0.2.28 |
| Framework LLM | LangChain | 0.2.16 |
| LLM (v1.0) | Qwen2.5-Coder-32B via HuggingFace | — |
| Vector DB | Qdrant | 1.10.1 |
| Embeddings | paraphrase-multilingual-MiniLM-L12-v2 | 384 dims |
| API | FastAPI + uvicorn | 0.115.0 |
| Base de datos | SQLite (built-in) | — |
| Containerización | Docker Compose | — |
| Observabilidad | Logging JSON + LangSmith (opcional) | — |
| Evaluación | Test set propio | — |
| CI/CD | GitHub Actions | — |
