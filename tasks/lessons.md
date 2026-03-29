# Lecciones Aprendidas

> Este archivo se actualiza después de cada corrección o descubrimiento importante durante el desarrollo.
> Formato: Lección → Por qué importa → Cómo aplicarlo en el futuro.

---

---

### L1 — sqlite3.Row no tiene `.get()`
`sqlite3.Row` soporta acceso por clave (`row["campo"]`) pero no `.get()` como un dict.
**Fix**: usar `dict(row)` al convertir a dict, o `row["campo"]` con manejo explícito de columnas opcionales.
**Aplicar en**: cualquier lugar donde se iteren filas de SQLite y se necesite acceso con default.

---

### L4 — HuggingFace endpoint no soporta OpenAI-style `tools` (bind_tools)
`ChatHuggingFace.bind_tools()` envía el parámetro `tools` en formato OpenAI al router nscale,
que lo rechaza con `UNSUPPORTED_OPENAI_PARAMS` para muchos modelos.
**Fix**: usar JSON tool calling prompt-based. El LLM genera `{"tool": "nombre", "args": {...}}`
y el agente parsea y ejecuta manualmente.
**Aplicar en**: cualquier modelo HuggingFace. Migración 1 (Claude/GPT-4o) puede usar `bind_tools()` nativo.

### L5 — `tool_used` en AgentState se sobreescribe en el segundo turno del asistente
El asistente se invoca dos veces por pregunta: primero genera el tool call, luego genera la respuesta final.
En el segundo turno, retornar `{"tool_used": None}` sobreescribe el valor correcto del primer turno.
**Fix**: preservar el valor del estado con `state.get("tool_used")` en el turno final.
**Aplicar en**: cualquier campo de AgentState que no deba resetearse entre turnos del mismo ciclo.

---

### L3 — LangGraph streaming: los tokens llegan como AIMessage individuales
Con `stream_mode="messages"`, cada event es una tupla `(msg, metadata)`.
Los tokens del LLM llegan como `AIMessage` con content parcial.
Los tool calls llegan como `AIMessage` con `.tool_calls` poblado (content puede estar vacío).
**Aplicar en**: el endpoint SSE de FastAPI — filtrar por tipo antes de serializar.

---

### L2 — Qdrant `/healthz` devuelve texto plano, no JSON
El endpoint `GET /healthz` responde con `healthz check passed` (text/plain), no con JSON.
**Fix**: usar `urllib.request.urlopen` directo sin parsear JSON para health checks.
**Aplicar en**: scripts de monitoreo, backup, y cualquier verificación de salud de Qdrant.
