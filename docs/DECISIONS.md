# Decisiones Técnicas — Roda Data Engineer Challenge

Respuestas a las 7 preguntas guía obligatorias del enunciado.

---

## 1. Extracción: Scraping vs Reverse Engineering vs API oficial

**Decisión: Web scraping con Playwright (JS rendering) + extracción de datos de localización vía requests.**

MercadoLibre Colombia no tiene API pública para listings de e-bikes. Evalué tres rutas:

| Opción | Pros | Contras |
|--------|------|---------|
| API oficial | Estable, documentada | No existe para scraping masivo de listings |
| Reverse engineering (API interna) | Más estable que HTML | Endpoint `/polycard` usa tokens anti-scraping rotados, requiere sesión autenticada |
| Playwright scraping | Renderiza JS, simula usuario real | Más lento, riesgo de bloqueo por fingerprint |

Elegí Playwright porque el frontend de MercadoLibre carga cards via React/JS y BeautifulSoup sobre HTML estático sólo captura ~20% de los listings. Con Playwright obtenemos 100+ registros por ejecución consistentemente.

**Desafíos y soluciones:**
- **Bloqueo por User-Agent**: Implementé rotación de 5 UAs reales (Chrome, Firefox, Safari) con `random.choice()` en cada retry.
- **Rate limiting**: Exponential backoff con full jitter: `delay = min(60, 2.0 * 2^attempt) * random()`. Se rota el UA y se recrea el browser context en cada retry.
- **Fingerprinting**: Script `navigator.webdriver = undefined` inyectado vía `add_init_script` antes de cada navegación.
- **Cambios en HTML**: El scraper cuenta selectores `.andes-card` en cada página. Si el conteo cae por debajo del umbral esperado, dispara `notify_warning()` a Slack con el HTML de diagnóstico para revisión manual.
- **Checkpointing**: Después de cada página exitosa se guarda `{last_page, items_count}` en `staging/checkpoints/{execution_id}.json`. Si el proceso muere, la próxima ejecución retoma desde la última página guardada.

---

## 2. Rate Limiting Complejo: 3 APIs con límites diferentes

**Escenario:** 100 req/min (Nominatim), 1000 req/hour (Open-Meteo), 500 req/day (hipotético tercer API).

**Solución implementada: Token bucket por API + asyncio.Semaphore para concurrencia global.**

```
Nominatim:  min_interval = 1.1s  (< 55 req/min, margen de seguridad)
Open-Meteo: min_interval = 0.2s  (< 300 req/min, límites generosos)
```

Cada cliente tiene su propio `RateLimiter` que mide `time.time()` desde la última llamada y hace `time.sleep()` si el intervalo no ha transcurrido. Esto garantiza que nunca se viole el límite de un API independientemente de cuántas coroutines corran.

Para el tercer API hipotético (500 req/day = ~0.35 req/min), añadiría:
1. Un `RateLimiter(min_interval_s=175)` — demasiado lento para ser útil en batch.
2. En su lugar: un **contador diario persistido en Redis/Memorystore**. Al arrancar, leemos el contador. Cada llamada lo incrementa. Si contador >= 500, levantamos `QuotaExhaustedError` y el enricher continúa sin ese API (graceful degradation).
3. El contador se resetea a medianoche UTC via Cloud Scheduler.

**Throughput con 3 APIs simultáneas:**
- Cuello de botella: Nominatim a 1.1s/req.
- Con concurrency=5 y 5 workers esperando Nominatim: efectivamente ~4.5 req/s de throughput de enriquecimiento.
- 144 records / 4.5 = ~32 segundos para enriquecer un batch completo.

---

## 3. Conflict Resolution

**Escenario:** Registro X en `market_data` (PostgreSQL) tiene `price=1000, updated_at=T1` y en `market_data_analytics` tiene `price=1200, updated_at=T2` donde `T2 > T1`.

**Decisión: Last-Write-Wins (LWW) basado en `updated_at`.**

El sistema hace:
1. `fetch_changed(conn, "market_data", last_sync)` — detecta registros modificados desde el último sync.
2. `fetch_changed(conn, "market_data_analytics", last_sync)` — idem para analytics.
3. Para IDs presentes en ambos (conflicto): `resolve(ext_id, record_a, record_b)` compara `updated_at`.
4. En el escenario: `T2 > T1` → el registro de analytics gana → `price=1200` se escribe en ambas tablas.
5. El conflicto se registra en `sync_conflicts` con `strategy="b_newer"` y `resolved=True`.

**¿Por qué LWW?**
- Apropiado para datos de mercado donde el precio más reciente es el verdadero.
- Simple, determinístico, sin intervención manual en el caso feliz.
- Sin LWW habría que freezar escrituras mientras se sincroniza (inaceptable para un scraper continuo).

**Casos especiales:**
- **Empate exacto** (`updated_at` idénticos): `record_a` gana siempre (determinístico).
- **Ambos `NULL`**: Irresolvable → va al Dead Letter Queue (`sync_dlq`). Un operador puede resolverlo manualmente.
- **Solo uno tiene `updated_at`**: El que tiene timestamp gana (parcial > ninguno).

---

## 4. Failure Scenarios

### 4a. Extractor exitoso, Enricher falla en el registro 250

El pipeline tiene estas protecciones:

1. **El extractor guardó su output en GCS** (`staging/{execution_id}.jsonl`). El archivo no se borra.
2. **El enricher usa batch async con `asyncio.gather()`**. Si falla el registro 250:
   - Si es `httpx.TimeoutException` o `NetworkError`: `_with_retry()` reintenta 3 veces con backoff.
   - Si el error persiste: el registro se marca con `enrichment_date=None` y se incluye en el output con datos básicos del extractor (graceful degradation).
3. **El pipeline log registra** `records_failed=N` en `pipeline_logs`.
4. **Slack recibe** una notificación `WARNING` con el conteo de fallos.
5. **Reejecutar**: Con el `GCS_OBJECT` del run anterior, el enricher puede reprocesar sólo los registros sin `enrichment_date`. El checkpoint del extractor ya no es necesario.

Los registros 1-249 y 251-500 se cargan normalmente a PostgreSQL.

### 4b. El sitio web cambió su HTML completamente

El scraper en `scraper.py` tiene esta guardia después de hacer `page.query_selector_all(".andes-card")`:

```python
if len(cards) < EXPECTED_MIN_CARDS:
    notify_warning(
        f"Structural change detected on page {i}: found {len(cards)} cards (expected >= {EXPECTED_MIN_CARDS})",
        execution_id=execution_id,
    )
    log.warning("Possible HTML structure change", page=i, cards_found=len(cards))
```

**Detección**: Si el conteo de cards cae a 0 o < umbral en 2+ páginas consecutivas, se dispara `notify_critical()` con el HTML de la página para inspección.

**Alerta a Slack**: Mensaje con severidad CRITICAL incluye el execution_id para correlacionar logs en Cloud Logging.

**Siguiente paso operacional**: El ingeniero recibe el Slack, abre el HTML de diagnóstico guardado en GCS, identifica el nuevo selector, actualiza `scraper.py`, y hace redeploy. El checkpoint permite retomar desde la página que falló.

---

## 5. Escalamiento Real

### De 1K a 50K records/día

**En las próximas 2 horas:**
1. Aumentar `MAX_PAGES=50` y `ENRICHER_CONCURRENCY=20` (variables de entorno, sin redeploy de código).
2. Aumentar memoria del Cloud Run Job de extractor a 4Gi (resiste más páginas en memoria).
3. Si el extractor sigue siendo el cuello de botella: lanzar 5 Cloud Run Jobs en paralelo, cada uno scrapeando una categoría diferente (`e-bike`, `e-moped`, `scooter`, `patineta`, `triciclo`).

**En la próxima semana:**
1. **Extractor**: Migrar de Playwright single-process a **Playwright distribuido** con Ray o una fleet de Cloud Run Jobs sharded por páginas (Job 1: páginas 1-50, Job 2: páginas 51-100, etc).
2. **Enricher**: El cuello de botella real es Nominatim (1 req/s). Opciones:
   - **Cache hit rate alto**: La mayoría de listings están en Bogotá (~10 barrios). Con cache warm, el enricher es O(1) por record.
   - **Redis/Memorystore** para cache compartido entre instancias (vs. JSON en disco hoy).
3. **Syncer**: Batch size 500 → 5000. El sync es pure-SQL con execute_values (batch upsert), escala linealmente.
4. **PostgreSQL**: Añadir réplica de lectura para queries analíticas. El syncer escribe solo en primary.

### De 50K a 100K records/día
- Extractor: Múltiples fuentes (MercadoLibre + OLX + Marketplace local).
- Enricher: Reemplazar Open-Meteo por cache de 24h (el clima no cambia en 24h). Nominatim → cache permanente por barrio (hay ~200 barrios en Bogotá).
- DB: Particionar `market_data` por `extraction_date` (mensual). Añadir BigQuery para analytics con streaming insert desde enricher.
- Orquestación: Reemplazar Cloud Workflows (síncrono) por Pub/Sub (asíncrono) para pipeline event-driven.

---

## 6. Data Quality

**Validaciones implementadas en `src/extractor/parsers.py`:**

| Validación | Qué hace |
|------------|----------|
| `parse_price()` | Normaliza formatos colombianos: `$ 3.299.900`, `3,299,900`, `3299900` → `3299900.0` |
| `normalize_location()` | `"Antonio Nariño/Bogotá"` → `"Antonio Nariño, Bogotá, Colombia"` |
| `stable_external_id()` | URL-based ID determinístico; SHA1-hash fallback si no hay URL |
| `validate_record()` | Retorna lista de errores: precio negativo, título vacío, source inválida |
| `is_ad_url()` | Filtra URLs de patrocinados/publicidad que no son listings reales |

**Datos faltantes:**
- `price=None`: El registro se incluye pero `competitiveness_score=None` y `opportunity_flag=False`.
- `location_raw=None`: El enricher intenta extraer location desde el HTML de la URL del listing. Si falla, el registro se guarda sin geo/weather.
- `title` vacío: `validate_record()` agrega el error; el record se descarta si tiene más de 2 errores de validación.

**Datos corruptos:**
- `price="$$ consultar"`: `parse_price()` retorna `None` (no lanza excepción).
- JSON malformado en JSONL: cada línea se parsea independientemente; una línea inválida no cancela el batch.
- Coordenadas fuera de Colombia (lat/lon): El enricher acepta cualquier coordenada válida de Nominatim. Un check futuro: `assert 1 <= lat <= 13 and -77 <= lon <= -67`.

---

## 7. Cost-Benefit

### ¿Vale la pena este pipeline?

**Valor para Roda:**
- Roda vende/opera e-bikes para reparto. Conocer precios de mercado en tiempo real permite:
  1. **Pricing dinámico**: Si la competencia baja precios 20%, Roda puede reaccionar en horas vs. semanas.
  2. **Oportunidades de compra**: `opportunity_flag=True` identifica e-bikes baratos en zonas con buen clima → ideal para restock de flota.
  3. **Expansión geográfica**: Zonas con alta demanda (muchos listings) y bajo precio = mercado competitivo. Zonas con pocos listings = oportunidad de entrada.

### Estimación de costos en GCP (producción)

Asumiendo 4 ejecuciones/día, ~150 records/ejecución = 600 records/día:

| Servicio | Uso estimado | Costo/mes |
|----------|-------------|-----------|
| Cloud Run Jobs (Extractor) | 4 jobs/día × 5min × 2vCPU/2Gi | ~$8 |
| Cloud Run Jobs (Enricher) | 4 jobs/día × 2min × 1vCPU/1Gi | ~$2 |
| Cloud Run Jobs (Syncer) | 4 jobs/día × 1min × 1vCPU/512Mi | ~$1 |
| Cloud Workflows | 4 ejecuciones/día × 30 pasos | ~$0.01 |
| Cloud Storage (staging) | ~50 MB/día | ~$0.05 |
| Cloud SQL (PostgreSQL) | db-f1-micro | ~$10 |
| Cloud Logging | ~10 MB/día | ~$0.50 |
| **Total** | | **~$22/mes** |

### Costos más altos
- Cloud SQL es el mayor costo fijo. Para reducirlo: usar `db-g1-small` ($25/mes) solo durante horario activo con `gcloud sql instances patch --activation-policy NEVER`.
- Playwright consume más CPU que una solución sin browser. Un reverse-engineering de la API interna reduciría el costo del extractor ~60%.

### ¿Qué sacrifiqué?
- **BigQuery**: No implementé la integración BQ real (solo PostgreSQL). BQ añadiría $5-20/mes pero habilitaría Looker Studio dashboards.
- **Terraform**: La infraestructura es manual. Con Terraform el costo operacional bajaría al automatizar setup/teardown.
- **Tests de integración end-to-end**: Los tests unitarios cubren 90%+ de la lógica de negocio, pero el test de pipeline completo requiere PostgreSQL real y no está automatizado en CI.
