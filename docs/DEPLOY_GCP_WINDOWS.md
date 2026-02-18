# Guía de Despliegue GCP — Windows / PowerShell

Guía completa basada en el despliegue real del proyecto. Incluye todos los errores encontrados y cómo resolverlos.

---

## Requisitos previos

Instalar antes de comenzar:

- [Google Cloud SDK](https://cloud.google.com/sdk/docs/install) — `gcloud`
- [Docker Desktop](https://www.docker.com/products/docker-desktop/)
- Cuenta de GCP con billing habilitado

Verificar instalación:
```powershell
gcloud --version
docker --version
```

---

## Paso 0 — Variables de entorno

Definir una sola vez en la sesión de PowerShell. **Reemplaza los valores según tu proyecto.**

```powershell
$PROJECT_ID   = "roda-challenge-2026"
$REGION       = "us-central1"
$REPO         = "roda-challenge"
$DB_INSTANCE  = "roda-postgres"
$DB_NAME      = "roda_db"
$DB_USER      = "roda"
$DB_PASSWORD  = "RodaSecure2026!"
$GCS_BUCKET   = "${PROJECT_ID}-roda-staging"
$SA_NAME      = "roda-pipeline-sa"
$SA_EMAIL     = "${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
$IMAGE_BASE   = "${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}"
```

> **Importante:** En PowerShell usar `$VAR = "valor"`, NO `export VAR="valor"` (eso es bash).

---

## Paso 1 — Proyecto y autenticación

```powershell
# Autenticarse
gcloud auth login

# Crear proyecto (omitir si ya existe)
gcloud projects create $PROJECT_ID --name="Roda Challenge"

# Seleccionar proyecto
gcloud config set project $PROJECT_ID

# Listar cuentas de facturación
gcloud billing accounts list

# Vincular billing (reemplaza BILLING_ID)
gcloud billing projects link $PROJECT_ID --billing-account="BILLING_ID"

# Credenciales para aplicaciones (necesario para Cloud SQL Proxy)
gcloud auth application-default login
```

---

## Paso 2 — Habilitar APIs

```powershell
gcloud services enable `
  run.googleapis.com `
  sqladmin.googleapis.com `
  storage.googleapis.com `
  artifactregistry.googleapis.com `
  secretmanager.googleapis.com `
  workflows.googleapis.com `
  cloudscheduler.googleapis.com `
  cloudbuild.googleapis.com `
  servicenetworking.googleapis.com
```

> **Error común:** Si pegas el comando como una sola línea con `echo` al final, el echo se interpreta como un servicio a habilitar. Cada servicio va en su propia línea con backtick `` ` `` para continuar.

---

## Paso 3 — Service Account

```powershell
# Crear
gcloud iam service-accounts create $SA_NAME `
  --display-name="Roda Pipeline SA" `
  --project=$PROJECT_ID

# Roles necesarios
$ROLES = @(
  "roles/cloudsql.client",
  "roles/storage.objectAdmin",
  "roles/secretmanager.secretAccessor",
  "roles/run.invoker",
  "roles/logging.logWriter",
  "roles/run.admin"
)

foreach ($ROLE in $ROLES) {
  gcloud projects add-iam-policy-binding $PROJECT_ID `
    --member="serviceAccount:${SA_EMAIL}" `
    --role=$ROLE `
    --quiet
}
```

> **Nota:** `roles/run.admin` es necesario para que Cloud Workflows pueda ejecutar y monitorear los Cloud Run Jobs. Sin él, el workflow falla con error 403 en `run.executions.get`.

---

## Paso 4 — GCS Bucket

```powershell
gcloud storage buckets create "gs://${GCS_BUCKET}" `
  --location=$REGION `
  --uniform-bucket-level-access
```

---

## Paso 5 — Artifact Registry

```powershell
gcloud artifacts repositories create $REPO `
  --repository-format=docker `
  --location=$REGION `
  --description="Roda pipeline Docker images"

# Autenticar Docker con el registry
gcloud auth configure-docker "${REGION}-docker.pkg.dev"
```

> **Error común:** `"${REGION}-docker.pkg.dev"` debe ir con llaves. Si usas `"$REGION-docker.pkg.dev"`, PowerShell expande `$REGION` y el resto `-docker.pkg.dev` se interpreta como un flag.

---

## Paso 6 — Cloud SQL (PostgreSQL 15)

```powershell
gcloud sql instances create $DB_INSTANCE `
  --database-version=POSTGRES_15 `
  --region=$REGION `
  --tier=db-f1-micro `
  --storage-size=10GB `
  --storage-auto-increase `
  --authorized-networks=0.0.0.0/0 `
  --backup-start-time=03:00
```

> **Este paso tarda 5–15 minutos.** Puedes continuar con los Pasos 7–9 mientras espera.

> **Error común — `INTERNAL_ERROR`:** Si aparece este error pero la instancia se creó de todas formas (verificar con `gcloud sql instances list`), ignorarlo. El create sí funcionó.

Esperar hasta que el estado sea `RUNNABLE`:
```powershell
gcloud sql instances describe $DB_INSTANCE --format="value(state)"
```

Una vez `RUNNABLE`, obtener la IP y crear la base de datos:
```powershell
# Obtener IP
$DB_HOST = gcloud sql instances describe $DB_INSTANCE --format="value(ipAddresses[0].ipAddress)"
echo "DB_HOST = $DB_HOST"

# Crear base de datos y usuario
gcloud sql databases create $DB_NAME --instance=$DB_INSTANCE
gcloud sql users create $DB_USER --instance=$DB_INSTANCE --password=$DB_PASSWORD
```

---

## Paso 7 — Aplicar schema SQL

`psql` no viene instalado en Windows por defecto. Usar Docker para ejecutarlo.

**Descargar Cloud SQL Auth Proxy:**
```powershell
Invoke-WebRequest `
  -Uri "https://storage.googleapis.com/cloud-sql-connectors/cloud-sql-proxy/v2.13.0/cloud-sql-proxy.x64.exe" `
  -OutFile "cloud-sql-proxy.exe"
```

**En una ventana de PowerShell separada**, iniciar el proxy:
```powershell
$DB_CONNECTION = gcloud sql instances describe roda-postgres --format="value(connectionName)"
.\cloud-sql-proxy.exe $DB_CONNECTION --port=5432
```

> **Error común:** `failed to create default credentials` → Ejecutar `gcloud auth application-default login` primero.

**En la ventana original**, aplicar el schema con Docker:
```powershell
docker run --rm -v "${PWD}:/sql" postgres:15 psql `
  "host=host.docker.internal port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" `
  -f /sql/sql/init.sql
```

---

## Paso 8 — Secret Manager

```powershell
# Crear secreto para el password de la BD
echo $DB_PASSWORD | gcloud secrets create roda-pgpassword `
  --data-file=- `
  --project=$PROJECT_ID

# Dar acceso al service account
gcloud secrets add-iam-policy-binding roda-pgpassword `
  --member="serviceAccount:${SA_EMAIL}" `
  --role="roles/secretmanager.secretAccessor" `
  --project=$PROJECT_ID
```

---

## Paso 9 — Build y Push de imágenes Docker

```powershell
# Build (el punto al final es obligatorio)
docker build -f Dockerfile.extractor -t "${IMAGE_BASE}/roda-extractor:latest" .
docker build -f Dockerfile.enricher  -t "${IMAGE_BASE}/roda-enricher:latest"  .
docker build -f Dockerfile.syncer    -t "${IMAGE_BASE}/roda-syncer:latest"    .

# Push
docker push "${IMAGE_BASE}/roda-extractor:latest"
docker push "${IMAGE_BASE}/roda-enricher:latest"
docker push "${IMAGE_BASE}/roda-syncer:latest"
```

> **Error común:** `docker build` sin el `.` al final → `"docker build" requires exactly 1 argument`. El punto indica el contexto de build (directorio actual).

> **Error común:** `denied: Unauthenticated` al hacer push → Ejecutar `gcloud auth configure-docker "${REGION}-docker.pkg.dev"` de nuevo.

Verificar que las imágenes subieron:
```powershell
gcloud artifacts docker images list "${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}"
```

---

## Paso 10 — Cloud Run Jobs

> **Importante:** Pasar **todos** los env vars en un solo `--set-env-vars`. Si actualizas el job después con solo algunos vars, `--set-env-vars` reemplaza TODOS los existentes y los demás quedan vacíos.

```powershell
$COMMON_ENV = "PGHOST=${DB_HOST},PGPORT=5432,PGDATABASE=${DB_NAME},PGUSER=${DB_USER},PGPASSWORD=${DB_PASSWORD},GCS_BUCKET=${GCS_BUCKET},PYTHONUNBUFFERED=1"
```

**Extractor:**
```powershell
gcloud run jobs create roda-extractor-job `
  --image="${IMAGE_BASE}/roda-extractor:latest" `
  --region=$REGION `
  --service-account=$SA_EMAIL `
  --max-retries=1 `
  --task-timeout=3600 `
  --cpu=2 `
  --memory=2Gi `
  --set-env-vars="${COMMON_ENV},MAX_PAGES=3,HEADLESS=true"
```

**Enricher:**
```powershell
gcloud run jobs create roda-enricher-job `
  --image="${IMAGE_BASE}/roda-enricher:latest" `
  --region=$REGION `
  --service-account=$SA_EMAIL `
  --max-retries=1 `
  --task-timeout=1800 `
  --cpu=1 `
  --memory=1Gi `
  --set-env-vars="${COMMON_ENV},ENRICHER_CONCURRENCY=5"
```

**Syncer:**
```powershell
gcloud run jobs create roda-syncer-job `
  --image="${IMAGE_BASE}/roda-syncer:latest" `
  --region=$REGION `
  --service-account=$SA_EMAIL `
  --max-retries=1 `
  --task-timeout=600 `
  --cpu=1 `
  --memory=512Mi `
  --set-env-vars="${COMMON_ENV},SYNCER_BATCH_SIZE=500"
```

> **Error común:** `Job already exists` → Usar `gcloud run jobs update` en lugar de `create`.

> **Error común:** `--set-secrets` para el password no funciona bien si luego hay que actualizar. Pasar `PGPASSWORD` directamente en `--set-env-vars` es más confiable.

---

## Paso 11 — Cloud Workflows

```powershell
gcloud workflows deploy roda-pipeline `
  --location=$REGION `
  --source=workflows/pipeline.yaml `
  --service-account=$SA_EMAIL
```

> **Nota:** El archivo `workflows/pipeline.yaml` debe tener las notificaciones de Slack como opcionales. Si `SLACK_WEBHOOK_URL` no está configurado y el workflow intenta llamarlo, falla con `'url' is null`. La versión correcta verifica `slack_url != ""` antes de hacer el POST.

---

## Paso 12 — Permisos adicionales para Workflows

El service account necesita permisos a nivel de cada job para que Workflows pueda ejecutarlos y monitorearlos:

```powershell
# Invoker por job
gcloud run jobs add-iam-policy-binding roda-extractor-job `
  --region=$REGION --member="serviceAccount:${SA_EMAIL}" --role="roles/run.invoker"

gcloud run jobs add-iam-policy-binding roda-enricher-job `
  --region=$REGION --member="serviceAccount:${SA_EMAIL}" --role="roles/run.invoker"

gcloud run jobs add-iam-policy-binding roda-syncer-job `
  --region=$REGION --member="serviceAccount:${SA_EMAIL}" --role="roles/run.invoker"
```

> Si el workflow falla con `run.executions.get denied`, asegurarse de que `roles/run.admin` ya fue asignado en el Paso 3.

---

## Paso 13 — Subir datos al bucket (primer run)

El extractor usa Playwright para scrapear MercadoLibre. **Las IPs de GCP son bloqueadas automáticamente por MercadoLibre** (y por la mayoría de sitios con anti-bot). El extractor funciona localmente pero no desde Cloud Run.

Para demostrar el pipeline completo, subir datos scraped localmente:

```powershell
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

```powershell
# Enricher (lee el JSONL más reciente del bucket automáticamente)
gcloud run jobs execute roda-enricher-job --region=$REGION --wait

# Syncer
gcloud run jobs execute roda-syncer-job --region=$REGION --wait
```

O ejecutar el workflow completo (incluye extractor → enricher → syncer):
```powershell
gcloud workflows run roda-pipeline --location=$REGION
```

---

## Paso 15 — Verificar resultados

Con el Cloud SQL Auth Proxy corriendo en otra ventana:

```powershell
# Contar registros
docker run --rm postgres:15 psql `
  "host=host.docker.internal port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" `
  -c "SELECT COUNT(*) as total FROM market_data;"

# Ver logs del pipeline
docker run --rm postgres:15 psql `
  "host=host.docker.internal port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" `
  -c "SELECT service, status, records_processed, duration_seconds, created_at FROM pipeline_logs ORDER BY created_at DESC LIMIT 10;"

# Ver datos enriquecidos
docker run --rm postgres:15 psql `
  "host=host.docker.internal port=5432 user=${DB_USER} dbname=${DB_NAME} password=${DB_PASSWORD}" `
  -c "SELECT title, price, city, competitiveness_score, opportunity_flag FROM market_data LIMIT 5;"
```

---

## Paso 16 — Scheduler (opcional)

Para correr el pipeline automáticamente cada 6 horas:

```powershell
gcloud scheduler jobs create http roda-pipeline-trigger `
  --location=$REGION `
  --schedule="0 */6 * * *" `
  --time-zone="America/Bogota" `
  --uri="https://workflowexecutions.googleapis.com/v1/projects/${PROJECT_ID}/locations/${REGION}/workflows/roda-pipeline/executions" `
  --message-body='{"argument": "{}"}' `
  --oauth-service-account-email=$SA_EMAIL
```

---

## Problemas comunes y soluciones

### 1. `export: command not found`
PowerShell no usa `export`. Usar:
```powershell
$VAR = "valor"   # correcto
```

### 2. `docker build requires exactly 1 argument`
Falta el `.` al final del comando:
```powershell
docker build -f Dockerfile.extractor -t imagen:tag .  # el punto es obligatorio
```

### 3. Cloud SQL `INTERNAL_ERROR` al crear
Generalmente es un falso positivo. Verificar:
```powershell
gcloud sql instances list
```
Si aparece la instancia, el create funcionó. Continuar normalmente.

### 4. Cloud SQL tarda más de 10 minutos en `PENDING_CREATE`
Es normal. El tiempo promedio es 8–12 minutos. Continuar con otros pasos mientras espera.

### 5. Cloud SQL Auth Proxy: `could not find default credentials`
```powershell
gcloud auth application-default login
```

### 6. `psql: command not found`
Usar Docker en lugar de psql local:
```powershell
docker run --rm -v "${PWD}:/sql" postgres:15 psql "host=host.docker.internal ..." -f /sql/sql/init.sql
```

### 7. Workflow falla: `'url' is null`
El archivo `workflows/pipeline.yaml` intenta enviar a Slack sin URL configurada. La versión del archivo ya maneja esto con un `switch condition: ${slack_url != ""}`.

### 8. Workflow falla: `Permission 'run.jobs.run' denied (403)`
```powershell
gcloud projects add-iam-policy-binding $PROJECT_ID `
  --member="serviceAccount:${SA_EMAIL}" --role="roles/run.admin"
```

### 9. Workflow falla: `Permission 'run.executions.get' denied (403)`
Mismo fix que el punto anterior — `roles/run.admin` incluye este permiso.

### 10. Enricher falla: `--input is required`
La imagen fue desplegada antes del fix que hace `--input` opcional. Reconstruir y re-push la imagen del enricher.

### 11. Enricher falla: `No scraped JSONL files found in gs://...`
El bucket está vacío. Subir los datos scraped localmente:
```powershell
gcloud storage cp examples/scraped_*.jsonl "gs://${GCS_BUCKET}/staging/"
```

### 12. Syncer falla: `password authentication failed`
`--set-secrets` mapea el secreto pero no siempre se propaga correctamente. Usar el password directamente como env var. Además, si el job ya tenía `PGPASSWORD` como secreto, hay que eliminarlo antes:
```powershell
gcloud run jobs update roda-syncer-job --region=$REGION --remove-secrets="PGPASSWORD"
```
Luego actualizar con todos los env vars completos (ver Paso 10).

### 13. Job actualizado pero PGHOST quedó vacío (conexión a localhost)
`--set-env-vars` **reemplaza todos los env vars**. Siempre pasar el conjunto completo al actualizar:
```powershell
gcloud run jobs update roda-syncer-job `
  --region=$REGION `
  --set-env-vars="PGHOST=...,PGPORT=5432,PGDATABASE=...,PGUSER=...,PGPASSWORD=...,..."
```

### 14. Extractor retorna 0 registros (`SOFT_BLOCK`)
MercadoLibre detecta y bloquea las IPs de los datacenters de GCP. El extractor funciona bien desde una IP residencial/local. Opciones:
- Correr el extractor localmente y subir el JSONL resultante a GCS
- Usar un proxy residencial (BrightData, Oxylabs, etc.)

---

## Teardown — Eliminar todos los recursos

```powershell
gcloud run jobs delete roda-extractor-job --region=$REGION --quiet
gcloud run jobs delete roda-enricher-job  --region=$REGION --quiet
gcloud run jobs delete roda-syncer-job    --region=$REGION --quiet
gcloud workflows delete roda-pipeline --location=$REGION --quiet
gcloud scheduler jobs delete roda-pipeline-trigger --location=$REGION --quiet
gcloud sql instances delete $DB_INSTANCE --quiet
gcloud storage rm -r "gs://${GCS_BUCKET}"
gcloud artifacts repositories delete $REPO --location=$REGION --quiet
gcloud secrets delete roda-pgpassword --quiet
gcloud iam service-accounts delete $SA_EMAIL --quiet
```
