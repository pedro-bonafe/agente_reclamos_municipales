# Plan de Migración: Agente Reclamos

> Versión actual: v1.0 (MVP Productivo)
> Este documento describe los pasos para escalar y evolucionar el proyecto.

---

## MIGRACIÓN 1 — LLM: Qwen → Modelo Superior

**Trigger**: cuando se requiera mayor capacidad de razonamiento, mejor precisión en SQL, o mejoras en coherencia multiturno.

**Candidatos**:
| Modelo | Ventaja | Consideración |
|--------|---------|---------------|
| Claude Sonnet 4.x (Anthropic) | Razonamiento avanzado, tool use nativo | Costo por token |
| GPT-4o (OpenAI) | Tool use maduro, contexto largo | Costo por token |
| Llama 3.3 70B (local/Groq) | Sin costo por token, privacidad | Infra de hosting |
| Qwen2.5-72B (HuggingFace) | Upgrade natural del actual | Mismo proveedor |

**Pasos de migración**:
1. El agente ya usa `BaseLLM` abstracto en `src/agent/agent.py`
2. Crear `src/agent/llm_providers/anthropic.py` (o el proveedor elegido)
3. Cambiar variable `LLM_PROVIDER=anthropic` en `.env`
4. Re-correr test set completo: comparar métricas del nuevo modelo vs Qwen baseline
5. Si métricas mejoran (tool accuracy, answer relevance), hacer deploy
6. Actualizar `tasks/lessons.md` con resultados comparativos

**Código a modificar**:
- `src/agent/agent.py` → cambiar `create_llm()` factory
- `.env` → cambiar `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`
- `src/agent/prompts.py` → ajustar prompts si el nuevo modelo tiene instrucciones diferentes

**Sin cambios necesarios**: tools, rewriter, Qdrant, SQLite, API, logs.

---

## MIGRACIÓN 2 — FAQ Cache: SQLite → Redis

**Trigger**: cuando el volumen supere ~1000 queries/día O cuando se necesite TTL automático sin mantenimiento O cuando se despliegue en múltiples instancias (horizontal scaling).

**Pasos de migración**:
1. `src/database/faq_cache.py` ya tiene `BaseFAQCache` abstracto
2. Descomentar servicio `redis` en `docker-compose.yml`
3. Crear `src/database/redis_faq_cache.py` implementando `BaseFAQCache`
4. Cambiar `FAQ_BACKEND=redis` en `.env`
5. Script de migración de datos SQLite → Redis: `scripts/migrate_faq_to_redis.py`
6. Validar que cache hits funcionen igual en ambos backends

**Código a crear**: `src/database/redis_faq_cache.py`

**Código a modificar**:
- `src/database/faq_cache.py` → agregar `create_faq_cache()` factory que lee `.env`
- `docker-compose.yml` → descomentar bloque `redis`
- `.env` → agregar `FAQ_BACKEND=redis`, `REDIS_URL=redis://redis:6379`

**Ventajas de Redis para escala**:
- TTL nativo sin cronjob de limpieza
- Pub/sub para invalidar cache entre instancias
- Redis Cluster para >10k queries/día
- Redis Streams para event sourcing de conversaciones

**Sin cambios necesarios**: agent core, tools, API, logs, Qdrant.

---

## MIGRACIÓN 3 — Autenticación en la API

**Trigger**: cuando el endpoint sea accesible desde internet o múltiples clientes.

**Pasos de migración**:

### 3a. API Keys (primer paso, mínimo viable)
1. Crear tabla `api_keys` en SQLite: `key_hash`, `client_name`, `created_at`, `permissions`
2. `src/api/middleware/auth.py` — middleware que valida `X-API-Key` header
3. `scripts/create_api_key.py` — genera y registra nueva API key
4. Agregar `REQUIRE_AUTH=true` en `.env`

### 3b. JWT + OAuth2 (si hay usuarios con login)
1. Descomentar dependencias en `requirements.txt`: `python-jose`, `passlib[bcrypt]`
2. Crear tabla `users` en SQLite
3. `POST /auth/login` → devuelve JWT
4. `POST /auth/refresh` → renueva token
5. Middleware JWT en todos los endpoints protegidos

**Código a crear**:
- `src/api/middleware/auth.py`
- `src/api/routes/auth.py`
- `scripts/create_api_key.py`

**Código a modificar**:
- `src/api/main.py` → agregar middleware condicional según `REQUIRE_AUTH`
- `src/api/routes/chat.py` → agregar `Depends(verify_token)`

---

## MIGRACIÓN 4 — Embedding Model: MiniLM → Modelo Superior

**Trigger**: cuando se necesite mejor calidad semántica en búsquedas, especialmente con jerga local o términos técnicos municipales.

**Candidatos**:
| Modelo | Dims | Ventaja |
|--------|------|---------|
| `multilingual-e5-large` | 1024 | Mejor calidad multilingüe |
| `bge-m3` (BAAI) | 1024 | Estado del arte multilingüe |
| `text-embedding-3-small` (OpenAI) | 1536 | Simple, API managed |
| Fine-tuned MiniLM en corpus local | 384 | Dominio específico |

**Pasos de migración** (⚠️ requiere reindexado completo):
1. `src/retrieval/embeddings.py` ya tiene `BaseEmbedder` abstracto
2. Crear nueva implementación: `src/retrieval/embeddings/e5_embedder.py`
3. **Crear nueva colección** Qdrant con las nuevas dimensiones (no borrar la vieja)
4. Cambiar `EMBEDDING_MODEL` y `QDRANT_COLLECTION` en `.env`
5. Ejecutar `python scripts/reindex.py --full` para reindexar todo
6. Correr test set completo y comparar métricas de retrieval (context recall)
7. Si mejoran: eliminar colección vieja
8. Si empeoran: rollback cambiando `.env` de vuelta

**⚠️ Nota**: NO hacer rollup incremental. Las dimensiones deben coincidir exactamente.

---

## MIGRACIÓN 5 — Multi-localidad (Datos Reales)

**Trigger**: cuando se implemente en una segunda localidad o se pasen a datos reales de producción.

**Pasos de migración**:

### 5a. Adaptación de prompts
1. `src/agent/prompts.py` ya tiene parámetro `ciudad` en el system prompt
2. En `.env`: agregar `CIUDAD="Buenos Aires"`, `LOCALIDAD_DESCRIPCION="..."`
3. Los tipos de reclamo y barrios se leen dinámicamente desde SQLite (no hardcodeados)
4. El prompt incluye lista dinámica de barrios disponibles y tipos de reclamo

### 5b. Adaptación del esquema de datos
1. Si los datos reales tienen campos distintos:
   - Crear `scripts/data_migration/transform_<origen>.py`
   - Mapeo de campos: `campo_origen → campo_interno`
   - Script valida que todos los campos requeridos estén presentes
2. La tabla SQLite tiene el mismo schema siempre; el script de ingesta hace el mapeo

### 5c. Multi-tenant (múltiples localidades en la misma instancia)
1. Agregar columna `ciudad_id` en tabla `reclamos`
2. Crear colección Qdrant por ciudad: `reclamos_{ciudad_id}`
3. El agente recibe `ciudad_id` en el request y filtra todo por esa ciudad
4. Cada ciudad puede tener su propio system prompt

**Campos mínimos requeridos** (el agente espera estos):
```
Fecha_creacion, Direccion, lat, long, Barrio, TipoReclamo,
Detalle, Resuelto, Fecha_Resolucion, quien_resolvio
```

---

## MIGRACIÓN 6 — Observabilidad: Logs → Stack Completo (Prometheus + Grafana)

**Trigger**: cuando se quiera dashboard visual de métricas en tiempo real o alertas automáticas más sofisticadas.

**Pasos de migración**:
1. Descomentar servicios `prometheus` y `grafana` en `docker-compose.yml`
2. `src/api/main.py` → agregar endpoint `GET /metrics` en formato Prometheus (usando `prometheus-client`)
3. Configurar scrape en `ci/prometheus.yml`
4. Importar dashboard en Grafana: `ci/grafana_dashboard.json`

**Métricas a exponer en formato Prometheus**:
- `agent_requests_total` (counter, por tool)
- `agent_latency_seconds` (histogram)
- `agent_errors_total` (counter, por tipo)
- `faq_cache_hits_total` / `faq_cache_misses_total`
- `qdrant_search_latency_seconds`
- `llm_tokens_used_total`

---

## MIGRACIÓN 7 — Horizontal Scaling (múltiples instancias de la API)

**Trigger**: cuando una sola instancia no alcance (>100 req/min sostenidas).

**Cambios requeridos**:
1. **Session storage**: mover memoria de conversaciones de disco a Redis (ya abstraído en `BaseMemory`)
2. **FAQ cache**: ya migrada a Redis (Migración 2)
3. **Qdrant**: ya es servicio externo, no necesita cambio
4. **SQLite → PostgreSQL**: si hay escrituras concurrentes desde múltiples instancias
   - Código a modificar: `src/database/sql_db.py` → cambiar driver SQLite por psycopg2
   - Descomentar servicio `postgres` en `docker-compose.yml`
5. **Load balancer**: descomentar `nginx` en `docker-compose.yml`
6. **Docker Swarm / Kubernetes**: escalar servicio `api` a N réplicas

---

## Resumen de Dependencias entre Migraciones

```
Migración 1 (LLM)          → Independiente, cualquier momento
Migración 2 (Redis cache)   → Independiente, se recomienda antes de prod masivo
Migración 3 (Auth)          → Independiente, se recomienda antes de exponer a internet
Migración 4 (Embeddings)    → Requiere downtime de Qdrant (~30 min)
Migración 5 (Multi-local)   → Requiere Migración 4 completada (mejor modelo para nuevas localidades)
Migración 6 (Prometheus)    → Independiente, enriquece Migración 2 (Redis metrics)
Migración 7 (Scaling)       → Requiere Migraciones 2, 3, y si hay escrituras masivas → Migración 5b
```

---

## Checklist de Migración por Versión

### v1.0 — MVP (actual)
- [x] Qwen via HuggingFace
- [x] SQLite para FAQ cache
- [x] Qdrant local Docker
- [x] Sin autenticación
- [x] MiniLM embeddings
- [x] Datos sintéticos

### v1.1 — Hardening
- [ ] Migración 3a: API Keys
- [ ] Migración 6: Prometheus + Grafana básico

### v1.2 — Escala media
- [ ] Migración 2: Redis para FAQ cache
- [ ] Migración 5: Adaptación a datos reales de producción

### v2.0 — Producción multi-localidad
- [ ] Migración 1: LLM superior
- [ ] Migración 4: Mejor modelo de embeddings
- [ ] Migración 5c: Multi-tenant
- [ ] Migración 7: Horizontal scaling
