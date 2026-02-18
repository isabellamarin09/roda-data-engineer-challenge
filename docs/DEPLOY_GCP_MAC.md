# Guía de Despliegue GCP — macOS / bash

Guía completa basada en el despliegue real del proyecto. Incluye todos los errores encontrados y cómo resolverlos.

---

## Requisitos previos

```bash
# Homebrew (si no está instalado)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# Google Cloud SDK
brew install --cask google-cloud-sdk

# Docker Desktop
brew install --cask docker

# Recargar shell
source ~/.zshrc
```

Verificar instalación:
```bash
gcloud --version
docker --version
```

---

## Paso 0 — Variables de entorno

Definir una sola vez en la sesión de terminal:

```bash
export PROJECT_ID="roda-challenge-2026"
export REGION="us-central1"
export REPO="roda-challenge"
export DB_INSTANCE="roda-postgres"
export DB_NAME="roda_db"
export DB_USER="roda"
export DB_PASSWORD="RodaSecure2026!"
export GCS_BUCKET="${PROJECT_ID}-roda-staging"
export SA_NAME="roda-pipeline-sa"
export SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export IMAGE_BASE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}"
```

---

## Paso 1 — Proyecto y autenticación

```bash
# Autenticarse
gcloud auth login

# Crear proyecto (omitir si ya existe)
gcloud projects create "${PROJECT_ID}" --name="Roda Challenge"

# Seleccionar proyecto
gcloud config set project "${PROJECT_ID}"

# Listar cuentas de facturación
gcloud billing accounts list

# Vincular billing (reemplaza BILLING_ID)
gcloud billing projects link "${PROJECT_ID}" --billing-account="BILLING_ID"

# Credenciales para aplicaciones (necesario para Cloud SQL Proxy)
gcloud auth application-default login
```

---

## Paso 2 — Habilitar APIs

```bash
gcloud services enable \
  run.googleapis.com \
  sqladmin.googleapis.com \
  storage.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  workflows.googleapis.com \
  cloudscheduler.googleapis.com \
  cloudbuild.googleapis.com \
  servicenetworking.googleapis.com

echo "APIs habilitadas ✓"
```

---

## Paso 3 — Service Account

```bash
# Crear
gcloud iam service-accounts create "${SA_NAME}" \
  --display-name="Roda Pipeline SA" \
  --project="${PROJECT_ID}"

# Roles necesarios
for ROLE in \
  "roles/cloudsql.client" \
  "roles/storage.objectAdmin" \
  "roles/secretmanager.secretAccessor" \
  "roles/run.invoker" \
  "roles/logging.logWriter" \
  "roles/run.admin"; do
    gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
      --member="serviceAccount:${SA_EMAIL}" \
      --role="${ROLE}" \
      --quiet
done

echo "Service account creado ✓"
```

> **Nota:** `roles/run.admin` es necesario para que Cloud Workflows pueda ejecutar y monitorear los Cloud Run Jobs. Sin él, el workflow falla con error 403 en `run.executions.get`.

---

## Paso 4 — GCS Bucket

```bash
gcloud storage buckets create "gs://${GCS_BUCKET}" \
  --location="${REGION}" \
  --uniform-bucket-level-access

echo "Bucket creado ✓"
```

---

## Paso 5 — Artifact Registry

```bash
gcloud artifacts repositories create "${REPO}" \
  --repository-format=docker \
  --location="${REGION}" \
  --description="Roda pipeline Docker images"

# Autenticar Docker con el registry
gcloud auth configure-docker "${REGION}-docker.pkg.dev"

echo "Artifact Registry creado ✓"
```

---

## Paso 6 — Cloud SQL (PostgreSQL 15)

```bash
gcloud sql instances create "${DB_INSTANCE}" \
  --database-version=POSTGRES_15 \
  --region="${REGION}" \
  --tier=db-f1-micro \
  --storage-size=10GB \
  --storage-auto-increase \
  --authorized-networks=0.0.0.0/0 \
  --backup-start-time=03:00

echo "Cloud SQL creando (tarda 5-15 min)..."
```

> **Este paso tarda 5–15 minutos.** Puedes continuar con los Pasos 7–9 mientras espera.

> **Error común — `INTERNAL_ERROR`:** Si aparece este error pero la instancia se creó de todas formas, es un falso positivo. Verificar con `gcloud sql instances list`. Si aparece, el create funcionó.

Esperar hasta que el estado sea `RUNNABLE`:
```bash
gcloud sql instances describe "${DB_INSTANCE}" --format="value(state)"
```

Una vez `RUNNABLE`, obtener la IP y crear la base de datos:
```bash
# Obtener IP
export DB_HOST=$(gcloud sql instances describe "${DB_INSTANCE}" \
  --format="value(ipAddresses[0].ipAddress)")
echo "DB_HOST=${DB_HOST}"

# Crear base de datos y usuario
gcloud sql databases create "${DB_NAME}" --instance="${DB_INSTANCE}"
gcloud sql users create "${DB_USER}" --instance="${DB_INSTANCE}" --password="${DB_PASSWORD}"

echo "BD y usuario creados ✓"
```

---

## Paso 7 — Aplicar schema SQL

Usar Cloud SQL Auth Proxy para conectarse a la BD desde local.

**Descargar el proxy:**
```bash
# Apple Silicon (M1/M2/M3)
curl -o cloud-sql-proxy \
  "https://storage.googleapis.com/cloud-sql-connectors/cloud-sql-proxy/v2.13.0/cloud-sql-proxy.darwin.arm64"

# Intel Mac
# curl -o cloud-sql-proxy \
#   "https://storage.googleapis.com/cloud-sql-connectors/cloud-sql-proxy/v2.13.0/cloud-sql-proxy.darwin.amd64"

chmod +x cloud-sql-proxy
```

**En una terminal separada**, iniciar el proxy:
```bash
export DB_CONNECTION=$(gcloud sql instances describe "${DB_INSTANCE}" \
  --format="value(connectionName)")
echo "Conexión: ${DB_CONNECTION}"

./cloud-sql-proxy "${DB_CONNECTION}" --port=5432
# Dejar esta terminal abierta
```

> **Error común:** `failed to create default credentials` → Ejecutar `gcloud auth application-default login` primero.

**En la terminal original**, aplicar el schema:
```bash
# Opción A: psql instalado (brew install postgresql@15)
psql "host=127.0.0.1 port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" \
  -f sql/init.sql

# Opción B: usar Docker (si no tienes psql)
docker run --rm -v "${PWD}:/sql" postgres:15 psql \
  "host=host.docker.internal port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" \
  -f /sql/sql/init.sql

echo "Schema aplicado ✓"
```

---

## Paso 8 — Secret Manager

```bash
# Crear secreto para el password de la BD
echo -n "${DB_PASSWORD}" | gcloud secrets create roda-pgpassword \
  --data-file=- \
  --project="${PROJECT_ID}"

# Dar acceso al service account
gcloud secrets add-iam-policy-binding roda-pgpassword \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/secretmanager.secretAccessor" \
  --project="${PROJECT_ID}"

echo "Secreto creado ✓"
```

---

## Paso 9 — Build y Push de imágenes Docker

Ejecutar desde el directorio raíz del proyecto:

```bash
# Build (el punto al final es obligatorio)
docker build -f Dockerfile.extractor -t "${IMAGE_BASE}/roda-extractor:latest" .
docker build -f Dockerfile.enricher  -t "${IMAGE_BASE}/roda-enricher:latest"  .
docker build -f Dockerfile.syncer    -t "${IMAGE_BASE}/roda-syncer:latest"    .

# Push
docker push "${IMAGE_BASE}/roda-extractor:latest"
docker push "${IMAGE_BASE}/roda-enricher:latest"
docker push "${IMAGE_BASE}/roda-syncer:latest"

echo "Imágenes pusheadas ✓"
```

> **Error común:** `docker build` sin el `.` al final → `"docker build" requires exactly 1 argument`. El punto indica el contexto de build.

> **Error común:** `denied: Unauthenticated` al hacer push → Ejecutar `gcloud auth configure-docker "${REGION}-docker.pkg.dev"` de nuevo.

Verificar que las imágenes subieron:
```bash
gcloud artifacts docker images list "${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}"
```

---

## Paso 10 — Cloud Run Jobs

> **Importante:** Pasar **todos** los env vars en un solo `--set-env-vars`. Si actualizas el job después con solo algunos vars, `--set-env-vars` reemplaza TODOS los existentes y los demás quedan vacíos.

```bash
COMMON_ENV="PGHOST=${DB_HOST},PGPORT=5432,PGDATABASE=${DB_NAME},PGUSER=${DB_USER},PGPASSWORD=${DB_PASSWORD},GCS_BUCKET=${GCS_BUCKET},PYTHONUNBUFFERED=1"
```

**Extractor:**
```bash
gcloud run jobs create roda-extractor-job \
  --image="${IMAGE_BASE}/roda-extractor:latest" \
  --region="${REGION}" \
  --service-account="${SA_EMAIL}" \
  --max-retries=1 \
  --task-timeout=3600 \
  --cpu=2 \
  --memory=2Gi \
  --set-env-vars="${COMMON_ENV},MAX_PAGES=3,HEADLESS=true"
```

**Enricher:**
```bash
gcloud run jobs create roda-enricher-job \
  --image="${IMAGE_BASE}/roda-enricher:latest" \
  --region="${REGION}" \
  --service-account="${SA_EMAIL}" \
  --max-retries=1 \
  --task-timeout=1800 \
  --cpu=1 \
  --memory=1Gi \
  --set-env-vars="${COMMON_ENV},ENRICHER_CONCURRENCY=5"
```

**Syncer:**
```bash
gcloud run jobs create roda-syncer-job \
  --image="${IMAGE_BASE}/roda-syncer:latest" \
  --region="${REGION}" \
  --service-account="${SA_EMAIL}" \
  --max-retries=1 \
  --task-timeout=600 \
  --cpu=1 \
  --memory=512Mi \
  --set-env-vars="${COMMON_ENV},SYNCER_BATCH_SIZE=500"
```

> **Error común:** `Job already exists` → Usar `gcloud run jobs update` en lugar de `create`.

> **Error común:** `--set-secrets` para el password no funciona bien si luego hay que actualizar. Pasar `PGPASSWORD` directamente en `--set-env-vars` es más confiable.

---

## Paso 11 — Cloud Workflows

```bash
gcloud workflows deploy roda-pipeline \
  --location="${REGION}" \
  --source=workflows/pipeline.yaml \
  --service-account="${SA_EMAIL}"

echo "Workflow desplegado ✓"
```

> **Nota:** El archivo `workflows/pipeline.yaml` debe tener las notificaciones de Slack como opcionales. Si `SLACK_WEBHOOK_URL` no está configurado y el workflow intenta llamarlo, falla con `'url' is null`. La versión correcta verifica `slack_url != ""` antes de hacer el POST.

---

## Paso 12 — Permisos adicionales para Workflows

El service account necesita permisos a nivel de cada job para que Workflows pueda ejecutarlos y monitorearlos:

```bash
for JOB in roda-extractor-job roda-enricher-job roda-syncer-job; do
  gcloud run jobs add-iam-policy-binding "${JOB}" \
    --region="${REGION}" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/run.invoker"
done
```

> Si el workflow falla con `run.executions.get denied`, asegurarse de que `roles/run.admin` ya fue asignado en el Paso 3.

---

## Paso 13 — Subir datos al bucket (primer run)

El extractor usa Playwright para scrapear MercadoLibre. **Las IPs de GCP son bloqueadas automáticamente por MercadoLibre** (y por la mayoría de sitios con anti-bot). El extractor funciona localmente pero no desde Cloud Run.

Para demostrar el pipeline completo, subir datos scraped localmente:

```bash
# Ver archivos disponibles
ls examples/

# Subir al bucket
gcloud storage cp examples/scraped_*.jsonl "gs://${GCS_BUCKET}/staging/"

# Verificar
gcloud storage ls "gs://${GCS_BUCKET}/staging/"
```

---

## Paso 14 — Ejecutar el pipeline

Ejecutar cada job en orden:

```bash
# Enricher (lee el JSONL más reciente del bucket automáticamente)
gcloud run jobs execute roda-enricher-job --region="${REGION}" --wait

# Syncer
gcloud run jobs execute roda-syncer-job --region="${REGION}" --wait
```

O ejecutar el workflow completo (extractor → enricher → syncer):
```bash
gcloud workflows run roda-pipeline --location="${REGION}"
```

Ver el estado de la última ejecución:
```bash
gcloud workflows executions list roda-pipeline --location="${REGION}" --limit=3
```

---

## Paso 15 — Verificar resultados

Con el Cloud SQL Auth Proxy corriendo en otra terminal:

```bash
# Contar registros
psql "host=127.0.0.1 port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" \
  -c "SELECT COUNT(*) as total FROM market_data;"

# Ver logs del pipeline
psql "host=127.0.0.1 port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" \
  -c "SELECT service, status, records_processed, duration_seconds, created_at FROM pipeline_logs ORDER BY created_at DESC LIMIT 10;"

# Ver datos enriquecidos
psql "host=127.0.0.1 port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" \
  -c "SELECT title, price, city, competitiveness_score, opportunity_flag FROM market_data LIMIT 5;"
```

Si no tienes psql, usar Docker:
```bash
docker run --rm postgres:15 psql \
  "host=host.docker.internal port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" \
  -c "SELECT COUNT(*) FROM market_data;"
```

---

## Paso 16 — Scheduler (opcional)

Para correr el pipeline automáticamente cada 6 horas:

```bash
gcloud scheduler jobs create http roda-pipeline-trigger \
  --location="${REGION}" \
  --schedule="0 */6 * * *" \
  --time-zone="America/Bogota" \
  --uri="https://workflowexecutions.googleapis.com/v1/projects/${PROJECT_ID}/locations/${REGION}/workflows/roda-pipeline/executions" \
  --message-body='{"argument": "{}"}' \
  --oauth-service-account-email="${SA_EMAIL}"
```

---

## Problemas comunes y soluciones

### 1. `docker build requires exactly 1 argument`
Falta el `.` al final del comando:
```bash
docker build -f Dockerfile.extractor -t imagen:tag .  # el punto es obligatorio
```

### 2. Cloud SQL `INTERNAL_ERROR` al crear
Generalmente es un falso positivo. Verificar:
```bash
gcloud sql instances list
```
Si aparece la instancia, el create funcionó. Continuar normalmente.

### 3. Cloud SQL tarda más de 10 minutos en `PENDING_CREATE`
Es normal. El tiempo promedio es 8–12 minutos. Continuar con otros pasos mientras espera.

### 4. Cloud SQL Auth Proxy: `could not find default credentials`
```bash
gcloud auth application-default login
```

### 5. `denied: Unauthenticated` al hacer docker push
```bash
gcloud auth configure-docker "${REGION}-docker.pkg.dev"
```

### 6. Workflow falla: `'url' is null`
El archivo `workflows/pipeline.yaml` intenta enviar a Slack sin URL configurada. La versión del archivo ya maneja esto con un `switch condition: ${slack_url != ""}`. Si sigue fallando, redesplegar el workflow:
```bash
gcloud workflows deploy roda-pipeline \
  --location="${REGION}" \
  --source=workflows/pipeline.yaml \
  --service-account="${SA_EMAIL}"
```

### 7. Workflow falla: `Permission 'run.jobs.run' denied (403)`
```bash
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/run.admin"
```
Esperar ~30 segundos para que se propague el permiso.

### 8. Workflow falla: `Permission 'run.executions.get' denied (403)`
Mismo fix que el punto anterior — `roles/run.admin` incluye este permiso.

### 9. Enricher falla: `--input is required` (exit code 2)
La imagen fue desplegada antes del fix que hace `--input` opcional. Reconstruir y re-push:
```bash
docker build -f Dockerfile.enricher -t "${IMAGE_BASE}/roda-enricher:latest" .
docker push "${IMAGE_BASE}/roda-enricher:latest"
gcloud run jobs update roda-enricher-job \
  --image="${IMAGE_BASE}/roda-enricher:latest" \
  --region="${REGION}"
```

### 10. Enricher falla: `No scraped JSONL files found in gs://...`
El bucket está vacío. Subir los datos scraped localmente:
```bash
gcloud storage cp examples/scraped_*.jsonl "gs://${GCS_BUCKET}/staging/"
```

### 11. Syncer falla: `password authentication failed`
`--set-secrets` mapea el secreto pero puede no propagarse bien. Usar el password directamente. Si el job ya tiene `PGPASSWORD` como secreto, removerlo primero:
```bash
gcloud run jobs update roda-syncer-job --region="${REGION}" --remove-secrets="PGPASSWORD"
```
Luego actualizar con todos los env vars completos (ver Paso 10).

### 12. Job actualizado pero PGHOST quedó vacío (conexión a localhost)
`--set-env-vars` **reemplaza todos los env vars**. Siempre pasar el conjunto completo al actualizar:
```bash
gcloud run jobs update roda-syncer-job \
  --region="${REGION}" \
  --set-env-vars="PGHOST=${DB_HOST},PGPORT=5432,PGDATABASE=${DB_NAME},PGUSER=${DB_USER},PGPASSWORD=${DB_PASSWORD},GCS_BUCKET=${GCS_BUCKET},PYTHONUNBUFFERED=1,SYNCER_BATCH_SIZE=500"
```

### 13. Extractor retorna 0 registros (`SOFT_BLOCK`)
MercadoLibre detecta y bloquea las IPs de los datacenters de GCP. El extractor funciona bien desde una IP residencial/local. Opciones:
- Correr el extractor localmente y subir el JSONL resultante a GCS (Paso 13)
- Usar un proxy residencial (BrightData, Oxylabs, etc.)

### 14. `Job already exists` al crear un Cloud Run Job
```bash
# Usar update en lugar de create
gcloud run jobs update roda-extractor-job \
  --image="${IMAGE_BASE}/roda-extractor:latest" \
  --region="${REGION}" \
  # ... resto de flags
```

---

## Teardown — Eliminar todos los recursos

```bash
gcloud run jobs delete roda-extractor-job --region="${REGION}" --quiet
gcloud run jobs delete roda-enricher-job  --region="${REGION}" --quiet
gcloud run jobs delete roda-syncer-job    --region="${REGION}" --quiet
gcloud workflows delete roda-pipeline --location="${REGION}" --quiet
gcloud scheduler jobs delete roda-pipeline-trigger --location="${REGION}" --quiet
gcloud sql instances delete "${DB_INSTANCE}" --quiet
gcloud storage rm -r "gs://${GCS_BUCKET}"
gcloud artifacts repositories delete "${REPO}" --location="${REGION}" --quiet
gcloud secrets delete roda-pgpassword --quiet
gcloud iam service-accounts delete "${SA_EMAIL}" --quiet

echo "Todos los recursos eliminados ✓"
```
