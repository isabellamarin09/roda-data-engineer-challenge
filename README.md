# Roda Data Engineer Challenge

Pipeline de inteligencia de mercado para e-bikes en Colombia: extrae listings de MercadoLibre, enriquece con datos de geolocalización y clima, calcula scores de competitividad y oportunidad, y sincroniza bidireccionalmente entre dos tablas PostgreSQL.

---

## 1. Executive Summary

### Fuente elegida: MercadoLibre Colombia — vehículos eléctricos

MercadoLibre es el marketplace dominante en Colombia con la mayor concentración de listings de e-bikes, e-scooters y motos eléctricas. Ofrece datos de precio, condición, ubicación aproximada y URL de listing — suficiente para construir un índice de mercado. No tiene API pública para listings masivos, por lo que se usa Playwright para renderizar el JS antes de extraer.

### Problema que resuelve

Roda opera una flota de e-bikes para reparto. Sin inteligencia de mercado, las decisiones de pricing, restock y expansión geográfica se toman con datos anecdóticos. Este pipeline provee:
- **Pricing en tiempo real**: ¿cuánto cuesta una e-bike hoy vs. ayer?
- **Oportunidades de compra**: listings baratos en zonas con buen clima = candidatos para restock de flota.
- **Análisis geográfico**: ¿qué localidades tienen alta oferta (competencia) vs. baja oferta (oportunidad)?

### Arquitectura

```
┌─────────────────────────────────────────────────────────────┐
│                   Cloud Scheduler (cada 6h)                 │
└──────────────────────┬──────────────────────────────────────┘
                       │
                       ▼
┌─────────────────────────────────────────────────────────────┐
│              Cloud Workflows (Orchestrator)                  │
│   Step 1: Extractor → Step 2: Enricher → Step 3: Syncer     │
│   Slack notification at each step + on error                 │
└──┬──────────────────┬──────────────────┬────────────────────┘
   │                  │                  │
   ▼                  ▼                  ▼
┌──────────────┐  ┌──────────────┐  ┌──────────────┐
│  Extractor   │  │  Enricher    │  │    Syncer    │
│ Cloud Run Job│  │ Cloud Run Job│  │ Cloud Run Job│
│              │  │              │  │              │
│ • Playwright │  │ • Nominatim  │  │ • CDC/Poll   │
│ • UA rotation│  │ • Open-Meteo │  │ • LWW resolve│
│ • Exp backoff│  │ • JSON cache │  │ • Atomic tx  │
│ • Checkpoint │  │ • Async conc │  │ • DLQ        │
└──────┬───────┘  └──────┬───────┘  └──────┬───────┘
       │                 │                 │
       ▼                 ▼                 ▼
┌──────────────┐  ┌──────────────┐  ┌──────────────┐
│ Cloud Storage│  │  PostgreSQL  │  │  PostgreSQL  │
│  (staging    │  │  market_data │  │  market_data │
│   JSONL)     │  │  (primary)   │  │  _analytics  │
└──────────────┘  └──────────────┘  └──────────────┘
                         │
                  ┌──────────────┐
                  │ JSON Cache   │
                  │ (geocode,    │
                  │  TTL 7 days) │
                  └──────────────┘
                         │
                  ┌──────────────┐
                  │ Cloud Logging│
                  │   + Slack    │
                  └──────────────┘
```

---

## 2. Decisiones Técnicas Críticas

### a) Estrategia de Extracción

**Elección: Playwright (JS rendering)**

MercadoLibre carga sus cards vía React post-hidratación. BeautifulSoup sobre HTML estático captura solo el skeleton. Playwright renderiza completamente antes de extraer.

**Manejo de cambios en estructura**: El scraper cuenta `.andes-card` en cada página. Si el conteo cae por debajo del umbral esperado → Slack WARNING inmediato con el HTML de diagnóstico. Si 3 páginas consecutivas retornan 0 cards → Slack CRITICAL + abort.

**Si te bloquean**:
1. Exponential backoff con full jitter: `delay = min(60s, 2.0 * 2^attempt) * random()`
2. User-Agent rotation (pool de 5 UAs reales: Chrome, Safari, Firefox)
3. `navigator.webdriver = undefined` para evadir detección básica
4. Recreación del browser context en cada retry (limpia cookies/fingerprint)
5. Checkpointing por página → la siguiente ejecución retoma sin repetir páginas exitosas

Ver detalles en [docs/SCRAPING_STRATEGY.md](docs/SCRAPING_STRATEGY.md).

### b) Enriquecimiento

**APIs elegidas**:
- **Nominatim (OpenStreetMap)**: Geocodificación gratuita, sin API key, cobertura excelente en Colombia. Trade-off: límite de 1 req/s.
- **Open-Meteo**: Clima histórico y actual, gratuito, sin autenticación. Sin límite estricto documentado.

**Rate limiting múltiple simultáneo**: Cada cliente tiene su propio `RateLimiter` (token bucket). Nominatim: `min_interval=1.1s`. Open-Meteo: `min_interval=0.2s`. Los dos clientes corren en paralelo vía `asyncio.Semaphore(concurrency=5)` — un worker puede estar esperando Nominatim mientras otro ya está haciendo la llamada a Open-Meteo.

**Qué cacheamos**: Resultados de geocodificación por `location_raw` normalizado. TTL: 7 días (el barrio de una dirección no cambia). El clima no se cachea (se obtiene en cada ejecución para datos frescos).

Formato de cache: JSON en disco (`staging/geocode_cache.json`). **Write-through**: cada `set()` persiste inmediatamente. En producción: Redis/Memorystore para cache compartido entre instancias.

### c) Sincronización

**Detección de cambios**: Polling por `updated_at`. `SELECT ... WHERE updated_at > last_sync_timestamp`. Simple y confiable para esta escala; CDC (Debezium/pg_logical) sería más eficiente a 100K+ records/día.

**Conflict resolution: Last-Write-Wins (LWW)** basado en `updated_at`.
- El registro más reciente gana, independientemente de la fuente.
- Empate exacto → `record_a` (market_data) gana siempre (determinístico).
- Ambos `updated_at=NULL` → Dead Letter Queue para revisión manual.

**Por qué LWW**: Para datos de mercado, el precio más reciente es la verdad. Alternativas como "merge manual" o "fuente dominante fija" generan complejidad sin beneficio real para el caso de uso de Roda.

**Transacciones atómicas**: Ambas tablas (`market_data` + `market_data_analytics`) se escriben en un único `conn.commit()`. Si alguna escritura falla, `psycopg2` hace rollback automático.

### d) Orquestación

**Elección: Cloud Workflows (Opción A del enunciado)**

- **vs Pub/Sub**: Pub/Sub es mejor para pipelines event-driven con alta frecuencia. Para 4 ejecuciones/día con pasos secuenciales, Cloud Workflows es más simple y tiene manejo de errores nativo.
- **vs Cloud Scheduler**: Scheduler solo dispara; no sabe si el paso anterior terminó. Workflows espera la completion de cada Job antes de continuar.

**Manejo de fallos parciales**: Cada step tiene un `try/except`. Si el Extractor falla → Slack CRITICAL + re-raise (el Enricher no se ejecuta, no hay datos parciales). Si el Enricher falla → los datos del Extractor permanecen en GCS y pueden reprocessarse manualmente con el `execution_id`.

---

## 3. Escalabilidad

| Escenario | Registros/día | Cambio necesario |
|-----------|--------------|-----------------|
| Actual | ~576 | Sin cambios |
| 10K/día | 10,000 | `MAX_PAGES=17`, más CPU/RAM en Cloud Run |
| 100K/día | 100,000 | Parallel sharding del extractor, Redis cache, DB partitioning, Pub/Sub orquestación |
| Real-time | Continuo | Extractor como daemon, CDC con Debezium, streaming enrichment |

**Cuello de botella actual**: Playwright (1.8s/página × sleeps). Con 3 páginas tarda ~4 min.

**Con 10K records/día**: Sigue siendo Nominatim (1 req/s), pero la cache warm (85% hit rate tras la primera semana) lo hace casi irrelevante — solo 15% de registros necesitan lookup nuevo.

Ver estrategia detallada en [docs/SCALING.md](docs/SCALING.md).

---

## 4. Monitoreo y Alerting

**¿Cómo sé que el pipeline está funcionando?**
- Slack recibe un mensaje INFO al inicio y al final de cada ejecución con métricas.
- `pipeline_logs` en PostgreSQL registra cada run con `records_processed`, `records_failed`, `duration_seconds`.

**¿Cómo debugueo cuando falla?**
1. El mensaje CRITICAL en Slack incluye el `execution_id`.
2. Busco ese ID en Cloud Logging: `jsonPayload.execution_id="<ID>"`.
3. Reviso `pipeline_logs` y `sync_conflicts` en PostgreSQL.

**Métricas que rastreo**:
- Records extraídos/run (alerta si < 50)
- Cache hit rate del enricher (alerta si < 50%)
- Conflictos de sync/run (alerta si > 20)
- Tamaño del DLQ (alerta si > 0)

Ver guía completa en [docs/MONITORING.md](docs/MONITORING.md).

---

## 5. Costos

**Estimación para producción (4 ejecuciones/día, ~150 records/run):**

| Servicio | Costo/mes |
|----------|-----------|
| Cloud Run Jobs (Extractor: 2vCPU/2Gi, 5min/run) | ~$8 |
| Cloud Run Jobs (Enricher: 1vCPU/1Gi, 2min/run) | ~$2 |
| Cloud Run Jobs (Syncer: 1vCPU/512Mi, 1min/run) | ~$1 |
| Cloud SQL PostgreSQL (db-f1-micro) | ~$10 |
| Cloud Storage (staging ~50MB/día) | ~$0.05 |
| Cloud Workflows (4 runs × 30 steps) | ~$0.01 |
| Cloud Logging (~10MB/día) | ~$0.50 |
| **Total** | **~$22/mes** |

**Costos más altos**: Cloud SQL (fijo) y Extractor (Playwright consume CPU).

**Optimizaciones**:
1. Cloud SQL solo activo durante ejecuciones (ahorra ~$5/mes).
2. Reemplazar Playwright por reverse-engineering de API interna (reduce CPU del extractor ~60%).
3. Cache persistente en Redis evita re-geocodificación ($6/mes en Memorystore Basic).

---

## 6. Setup Local

### Requisitos
- Python 3.9+
- Docker + Docker Compose
- Node.js (para Playwright browsers)

### Setup en 5 comandos

```bash
# 1. Clonar e instalar dependencias
pip install -r requirements.txt
playwright install chromium

# 2. Levantar PostgreSQL
docker-compose up -d postgres

# 3. Crear schema
psql postgresql://roda:roda123@localhost:5432/roda_db -f sql/init.sql

# 4. Ejecutar pipeline completo
PYTHONPATH=. python -m src.extractor.main
PYTHONPATH=. python -m src.enricher.run_enricher --input examples/scraped_data.json
PYTHONPATH=. python -m src.enricher.scorer --input examples/enriched_data.json

# 5. Verificar resultados
psql postgresql://roda:roda123@localhost:5432/roda_db \
  -c "SELECT title, price, city, competitiveness_score, opportunity_flag FROM market_data LIMIT 10;"
```

### Variables de entorno

| Variable | Default | Descripción |
|----------|---------|-------------|
| `PGHOST` | localhost | Host de PostgreSQL |
| `PGPORT` | 5432 | Puerto de PostgreSQL |
| `PGDATABASE` | roda_db | Base de datos |
| `PGUSER` | roda | Usuario |
| `PGPASSWORD` | roda123 | Contraseña |
| `GCS_BUCKET` | (vacío) | Bucket de Cloud Storage |
| `SLACK_WEBHOOK_URL` | (vacío) | Webhook de Slack para alertas |
| `MAX_PAGES` | 3 | Páginas a scrapear |
| `HEADLESS` | true | Playwright en modo headless |
| `ENRICHER_CONCURRENCY` | 5 | Workers async del enricher |
| `CACHE_TTL_S` | 604800 | TTL del cache (7 días) |

### Deploy en GCP

```bash
# Setup inicial
./scripts/setup_local.sh

# Deploy todos los servicios
export PROJECT_ID=<tu-proyecto>
./scripts/deploy_all.sh

# Test end-to-end
./scripts/test_pipeline.sh
```

### Correr tests

```bash
PYTHONPATH=. py -3 -m pytest tests/unit/ -v
# Con coverage:
PYTHONPATH=. py -3 -m pytest tests/unit/ --cov=src --cov-config=.coveragerc -W ignore -q
```

**Resultado esperado**: 102 tests passed, ~90% coverage en módulos de lógica de negocio.

---

## 7. Trade-offs y Mejoras Futuras

### Qué sacrifiqué por el tiempo

1. **BigQuery real**: La tabla `market_data_analytics` simula la segunda fuente de sync (PostgreSQL ↔ PostgreSQL). En producción sería PostgreSQL ↔ BigQuery. La lógica del syncer es idéntica; solo cambia el cliente de BD.
2. **Terraform**: La infraestructura se despliega con scripts `gcloud`. Terraform habilitaría reproducibilidad completa y destroy/recreate en minutos.
3. **CI/CD**: No hay Cloud Build trigger en push a main. Añadir `.cloudbuild.yaml` con `gcloud builds submit` sería el siguiente paso.
4. **Proxy support**: El extractor confía en que la IP del Cloud Run Job no esté bloqueada. Para mayor resiliencia: `PLAYWRIGHT_PROXY_URL` con un proxy rotativo.
5. **Data quality framework**: Las validaciones son custom (`parsers.py`). Great Expectations o Soda añadirían assertions declarativas y reportes automáticos.

### Qué haría con 2 semanas más

1. **BigQuery integration**: Streaming insert desde el enricher a BQ usando `google-cloud-bigquery`. Habilitaría Looker Studio dashboards sin impacto en el PostgreSQL operacional.
2. **Circuit breaker**: Si Nominatim falla 5 veces consecutivas, abrir el circuito y continuar sin geo-enriquecimiento por 10 minutos. Actualmente: el enricher reintenta 3 veces y degrada; un circuit breaker evitaría los 3 retries en el estado abierto.
3. **ML scoring**: Reemplazar el score de percentil simple por un modelo de regresión que combine precio, zona, clima y demanda histórica para predecir "probabilidad de venta rápida".
4. **Real-time webhook**: Cloud Run Service (no Job) que expone `/webhook` y dispara enrichment + Slack alert inmediatamente cuando se detecta un listing con `opportunity_flag=True` y precio < percentil 20.
5. **Backfilling automatizado**: El script `scripts/backfill.sh` es manual. Con Airflow/Cloud Composer, un DAG de backfill procesaría los últimos N días automáticamente con idempotencia garantizada.

### Qué no me convenció de mi solución

- **JSON cache en disco**: Funciona localmente pero en Cloud Run el filesystem es efímero (se pierde entre ejecuciones del Job). En producción necesita Cloud Storage o Redis. El código está preparado (`GEOCODE_CACHE_PATH` env var) pero la implementación de GCS-backed cache no está lista.
- **Playwright en Cloud Run**: Consume mucho RAM y tiene cold start lento. Si encontrara un endpoint de API estable en MercadoLibre (aunque no oficial), lo usaría.
- **sync_dlq sin retry automático**: Los registros en DLQ requieren intervención manual. Un worker que reintente DLQ items cada hora, después de que se corrija el dato upstream, sería más robusto.

---

## Estructura del Repositorio

```
.
├── README.md
├── ARCHITECTURE.md              # Decisiones arquitectónicas profundas
├── Dockerfile.extractor
├── Dockerfile.enricher
├── Dockerfile.syncer
├── Dockerfile.pipeline
├── docker-compose.yml           # PostgreSQL local
├── requirements.txt
├── pytest.ini
├── .coveragerc
│
├── src/
│   ├── common/
│   │   ├── config.py            # Configuración centralizada (env vars)
│   │   ├── db.py                # Conexión y upserts a PostgreSQL
│   │   ├── logger.py            # JSON structured logging
│   │   └── slack_notifier.py    # Notificaciones Slack con severidad
│   ├── extractor/
│   │   ├── scraper.py           # Playwright scraping con backoff/checkpoint
│   │   ├── parsers.py           # Limpieza y normalización de datos
│   │   ├── checkpoint.py        # Persistencia de estado entre páginas
│   │   ├── gcs_storage.py       # Upload a Cloud Storage
│   │   └── main.py              # Entry point del extractor
│   ├── enricher/
│   │   ├── api_clients.py       # Nominatim + Open-Meteo con rate limiting
│   │   ├── cache_manager.py     # Cache JSON write-through con TTL
│   │   ├── transformer.py       # Enriquecimiento geo + clima
│   │   ├── scorer.py            # Score de competitividad y opportunity flag
│   │   ├── loader.py            # Persistencia a PostgreSQL
│   │   └── run_enricher.py      # Entry point del enricher (async)
│   ├── syncer/
│   │   ├── change_detector.py   # CDC por polling de updated_at
│   │   ├── conflict_resolver.py # LWW + DLQ
│   │   ├── sync_engine.py       # Motor de sync bidireccional atómico
│   │   └── run_syncer.py        # Entry point del syncer
│   └── pipeline/
│       └── run_pipeline.py      # Orquestador local (sin Cloud Workflows)
│
├── sql/
│   ├── init.sql                 # Schema completo
│   └── migrations/
│       └── 001_initial.sql
│
├── workflows/
│   └── pipeline.yaml            # Cloud Workflows definition
│
├── scripts/
│   ├── setup_local.sh
│   ├── deploy_all.sh
│   ├── deploy_extractor.sh
│   ├── deploy_enricher.sh
│   ├── deploy_syncer.sh
│   ├── test_pipeline.sh
│   └── backfill.sh
│
├── tests/
│   ├── unit/
│   │   ├── test_parsers.py      # 28 tests
│   │   ├── test_enricher.py     # 20 tests
│   │   ├── test_syncer.py       # 11 tests
│   │   ├── test_db.py           # 6 tests
│   │   ├── test_scraper.py      # 7 tests (checkpoint logic)
│   │   ├── test_api_clients.py  # 12 tests
│   │   ├── test_scorer.py       # 6 tests
│   │   └── test_slack_notifier.py # 8 tests
│   └── integration/
│       └── test_pipeline.py     # Requiere PostgreSQL
│
├── examples/
│   ├── scraped_data.json        # Ejemplo output extractor
│   ├── enriched_data.json       # Ejemplo post-enriquecimiento
│   └── sync_payload.json        # Ejemplo payload de sync
│
└── docs/
    ├── DECISIONS.md             # 7 preguntas guía respondidas
    ├── SCRAPING_STRATEGY.md     # Detalles de anti-bot y evasión
    ├── SCALING.md               # Estrategia para 10K/100K records/día
    ├── MONITORING.md            # Setup de logs, alertas, métricas
    └── TROUBLESHOOTING.md       # Guía de debugging por escenario
```
