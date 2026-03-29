# Runbook — Agente de Reclamos Municipales

> Procedimientos operacionales para el equipo de soporte y operaciones.
> Actualizado: 2026-03-29

---

## Índice

1. [Arquitectura del sistema](#arquitectura)
2. [Startup y shutdown](#startup)
3. [Qdrant no responde](#qdrant-caido)
4. [El LLM hace timeout](#llm-timeout)
5. [SQLite está corrupta](#sqlite-corrupta)
6. [Reindexado manual](#reindexado-manual)
7. [Restaurar backup de Qdrant](#restaurar-backup)
8. [Limpiar logs y liberar espacio](#limpiar-logs)
9. [Crontab recomendado](#crontab)
10. [Diagnóstico rápido](#diagnostico)

---

## 1. Arquitectura del sistema {#arquitectura}

```
Usuario
  ↓ HTTP
FastAPI (puerto 8000)
  ├── POST /chat  → LangGraph Agent
  │     ├── FAQ Cache (SQLite)     ← respuesta en <10ms si hay hit
  │     ├── LLM (HuggingFace)      ← ~5-15s
  │     └── Tools:
  │           ├── buscar_reclamos_pro  → Qdrant (semántico)
  │           ├── consultar_estadisticas → SQLite (Text-to-SQL)
  │           ├── buscar_por_fecha      → SQLite
  │           └── buscar_por_proximidad → SQLite (Haversine)
  ├── GET  /health
  ├── GET  /metrics
  └── POST /admin/reindex|backup

Almacenamiento:
  data/reclamos.db          ← SQLite: reclamos, faq_cache, usage_metrics
  data/conversations/       ← Memoria de sesiones (JSON)
  data/backups/             ← Snapshots de Qdrant
  logs/agent.log            ← Eventos de conversación (JSON, rotación diaria)
  logs/metrics.log          ← Métricas de performance (JSON, rotación diaria)
```

---

## 2. Startup y shutdown {#startup}

### Iniciar todos los servicios

```bash
# 1. Levantar Qdrant (Docker)
docker-compose up -d qdrant

# 2. Verificar que Qdrant está listo
curl http://localhost:6333/healthz
# Esperado: "healthz check passed"

# 3. Inicializar base de datos (solo primera vez o tras reset)
python scripts/init_db.py

# 4. Indexar reclamos en Qdrant (solo primera vez o tras reset)
python scripts/reindex.py --full

# 5. Levantar la API
uvicorn src.api.main:app --host 0.0.0.0 --port 8000

# O con Docker Compose completo:
docker-compose up -d
```

### Shutdown limpio

```bash
# Detener API (Ctrl+C o)
docker-compose stop api

# Detener todo
docker-compose down

# Detener todo y eliminar volúmenes (DESTRUCTIVO)
# docker-compose down -v
```

### Verificar estado

```bash
curl http://localhost:8000/health
# Esperado: {"status": "ok", "services": {"sqlite": ..., "qdrant": ..., "faq_cache": ...}}

python scripts/check_health.py
# Esperado: "OK - Sin alertas activas"
```

---

## 3. Qdrant no responde {#qdrant-caido}

**Síntomas:** `/health` retorna `qdrant: {status: error}`, las búsquedas semánticas fallan.

### Diagnóstico

```bash
# Ver estado del container
docker ps | grep qdrant
docker logs agente_qdrant --tail 50

# Verificar conectividad
curl http://localhost:6333/healthz
curl http://localhost:6333/collections
```

### Solución 1 — Reiniciar container

```bash
docker-compose restart qdrant
sleep 10
curl http://localhost:6333/healthz
```

### Solución 2 — Container no existe / fue eliminado

```bash
docker-compose up -d qdrant
sleep 15

# Verificar que la colección existe
curl http://localhost:6333/collections/reclamos

# Si la colección no existe, reindexar
python scripts/reindex.py --full
```

### Solución 3 — Puerto ocupado

```bash
# Ver qué proceso usa el puerto 6333
netstat -tulpn | grep 6333   # Linux
# netstat -ano | findstr 6333  # Windows

# Cambiar QDRANT_URL en .env si se movió a otro puerto
```

### Impacto mientras Qdrant está caído

- FAQ cache sigue funcionando (respuestas cacheadas)
- Text-to-SQL (`consultar_estadisticas`, `buscar_por_fecha`, `buscar_por_proximidad`) sigue funcionando
- `buscar_reclamos_pro` falla — el agente informará al usuario

---

## 4. El LLM hace timeout {#llm-timeout}

**Síntomas:** Respuestas lentas (>30s), errores `ReadTimeout` o `ConnectionError` en logs.

### Diagnóstico

```bash
# Verificar logs recientes
tail -100 logs/agent.log | python -c "
import sys, json
for line in sys.stdin:
    try:
        d = json.loads(line)
        if d.get('error'):
            print(d['error'][:200])
    except: pass
"

# Verificar latencias
tail -100 logs/metrics.log | python -c "
import sys, json, statistics
lats = []
for line in sys.stdin:
    try:
        d = json.loads(line)
        if d.get('latency_ms'):
            lats.append(d['latency_ms'])
    except: pass
if lats:
    print(f'P50={statistics.median(lats)}ms P95={sorted(lats)[int(len(lats)*0.95)]}ms')
"
```

### Soluciones

**Opción A — Reducir carga del prompt (temporal)**

```bash
# En .env, reducir ventana de memoria
MEMORY_WINDOW_SIZE=10   # default: 20
```

**Opción B — Cambiar modelo a uno más liviano**

```bash
# En .env
LLM_MODEL=Qwen/Qwen2.5-7B-Instruct   # más rápido, menos preciso
```

**Opción C — Migrar a Claude/GPT-4o (Migración 1)**

Ver `plan_migracion.md → Migración 1`.

### Si el endpoint de HuggingFace está caído

```bash
# Verificar estado del servicio
curl -H "Authorization: Bearer $HF_TOKEN" \
  "https://api-inference.huggingface.co/models/Qwen/Qwen2.5-Coder-32B-Instruct"
```

---

## 5. SQLite está corrupta {#sqlite-corrupta}

**Síntomas:** Errores `DatabaseError`, `disk I/O error`, queries que fallan.

### Diagnóstico

```bash
python -c "
import sqlite3
try:
    conn = sqlite3.connect('data/reclamos.db')
    result = conn.execute('PRAGMA integrity_check').fetchone()
    print('Integrity:', result[0])
    conn.close()
except Exception as e:
    print('ERROR:', e)
"
```

### Reparación

```bash
# 1. Hacer backup del archivo corrupto
cp data/reclamos.db data/reclamos.db.corrupt.$(date +%Y%m%d)

# 2. Intentar recuperar datos
sqlite3 data/reclamos.db ".dump" > data/dump_recovery.sql

# 3. Recrear base de datos desde cero
rm data/reclamos.db
python scripts/init_db.py

# 4. Reindexar en Qdrant
python scripts/reindex.py --full

# Nota: El historial de conversaciones (data/conversations/) se conserva separado
# La tabla faq_cache se perderá — se reconstruirá automáticamente con el uso
```

---

## 6. Reindexado manual {#reindexado-manual}

### Reindexado incremental (solo registros nuevos)

```bash
python scripts/reindex.py
# Lee last_indexed_at de data/.index_state.json
# Solo indexa reclamos creados después de ese timestamp
```

### Reindexado completo (recrea colección)

```bash
python scripts/reindex.py --full
# ATENCIÓN: elimina y recrea la colección entera
# Tarda ~1 min para 64 registros, más con más datos
```

### Dry-run (contar sin indexar)

```bash
python scripts/reindex.py --dry-run
# Muestra cuántos documentos se indexarían
```

### Vía API (sin acceso a servidor)

```bash
curl -X POST http://localhost:8000/admin/reindex \
  -H "Content-Type: application/json" \
  -d '{"full": false, "dry_run": false}'
```

---

## 7. Restaurar backup de Qdrant {#restaurar-backup}

### Ver backups disponibles

```bash
ls -lh data/backups/
cat data/backups/backup_registry.json
```

### Restaurar snapshot

```bash
# 1. Ver snapshots disponibles en Qdrant
curl http://localhost:6333/collections/reclamos/snapshots

# 2. Restaurar desde archivo local
SNAPSHOT_NAME="snapshot-nombre.snapshot"
curl -X POST "http://localhost:6333/collections/reclamos/snapshots/upload?priority=snapshot" \
  -H "Content-Type: multipart/form-data" \
  -F "snapshot=@data/backups/$SNAPSHOT_NAME"

# 3. Verificar restauración
curl http://localhost:6333/collections/reclamos
```

### Crear backup manual

```bash
python scripts/backup.py

# Vía API:
curl -X POST http://localhost:8000/admin/backup
```

---

## 8. Limpiar logs y liberar espacio {#limpiar-logs}

### Rotación manual de logs

```bash
python scripts/rotate_logs.py
# Elimina logs con más de 30 días
# Muestra espacio liberado
```

### Limpieza manual

```bash
# Ver tamaño de logs
du -sh logs/

# Eliminar logs antiguos manualmente (>30 días)
find logs/ -name "*.log.*" -mtime +30 -delete

# Limpiar FAQ cache expirado
python scripts/manage_cache.py clear-expired

# Limpiar historial de conversaciones (CUIDADO: irreversible)
# rm -rf data/conversations/*.json

# Limpiar backups antiguos (se gestiona automáticamente con retención)
ls data/backups/ | head -20
```

### Espacio libre recomendado

| Componente | Tamaño típico (64 reclamos) | Escala (10k reclamos) |
|---|---|---|
| SQLite | < 1 MB | ~50 MB |
| Qdrant (volumen Docker) | ~10 MB | ~500 MB |
| Logs (30 días) | ~5 MB | ~100 MB |
| Backups (7 snapshots) | ~20 MB | ~1 GB |

---

## 9. Crontab recomendado {#crontab}

```bash
# Editar crontab del usuario que corre la app
crontab -e
```

```cron
# Reindexado incremental diario a las 3am
0 3 * * * cd /path/to/agente_reclamos && python scripts/reindex.py >> logs/cron.log 2>&1

# Backup de Qdrant diario a las 4am
0 4 * * * cd /path/to/agente_reclamos && python scripts/backup.py >> logs/cron.log 2>&1

# Health check cada 10 minutos
*/10 * * * * cd /path/to/agente_reclamos && python scripts/check_health.py --quiet >> logs/cron.log 2>&1

# Rotación de logs los domingos a las 2am
0 2 * * 0 cd /path/to/agente_reclamos && python scripts/rotate_logs.py >> logs/cron.log 2>&1

# Limpieza de FAQ cache expirado, primer día de cada mes
0 1 1 * * cd /path/to/agente_reclamos && python scripts/manage_cache.py clear-expired >> logs/cron.log 2>&1
```

> **Nota Windows:** Usar el Programador de tareas (Task Scheduler) en lugar de crontab.
> Ver instrucciones en: https://docs.microsoft.com/en-us/windows/win32/taskschd/task-scheduler-start-page

---

## 10. Diagnóstico rápido {#diagnostico}

```bash
# Estado general en 30 segundos
python scripts/check_health.py --json

# Últimas 10 conversaciones
python scripts/analyze_conversations.py --last 10

# Estadísticas del cache
python scripts/manage_cache.py stats

# Ver últimas métricas
python -c "
import json
from pathlib import Path
lines = Path('logs/metrics.log').read_text(encoding='utf-8').strip().split('\n')
for line in lines[-5:]:
    d = json.loads(line)
    print(f\"  {d['timestamp'][:19]} lat={d['latency_ms']}ms tool={d['tool_used']} faq={d['faq_hit']}\")
"

# Ver errores recientes
python -c "
import json
from pathlib import Path
lines = Path('logs/agent.log').read_text(encoding='utf-8').strip().split('\n')
errors = [json.loads(l) for l in lines if '\"error\"' in l and 'null' not in l]
for e in errors[-5:]:
    print(f\"  {e['timestamp'][:19]} {e.get('error','')[:100]}\")
"
```
