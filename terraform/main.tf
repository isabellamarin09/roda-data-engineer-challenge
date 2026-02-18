terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# ── Local values ──────────────────────────────────────────────────────────────

locals {
  bucket_name = var.gcs_bucket_name != "" ? var.gcs_bucket_name : "${var.project_id}-roda-staging"

  # Common env vars shared by all Cloud Run Jobs
  common_env = [
    { name = "PGHOST",     value = google_sql_database_instance.postgres.private_ip_address },
    { name = "PGPORT",     value = "5432" },
    { name = "PGDATABASE", value = var.db_name },
    { name = "PGUSER",     value = var.db_user },
    { name = "PGPASSWORD_SECRET", value = google_secret_manager_secret_version.pgpassword_version.name },
    { name = "GCS_BUCKET", value = google_storage_bucket.staging.name },
    { name = "SLACK_WEBHOOK_URL_SECRET", value = var.slack_webhook_url != "" ? google_secret_manager_secret_version.slack_webhook_version[0].name : "" },
    { name = "PYTHONUNBUFFERED", value = "1" },
  ]
}

# ── Enable APIs ───────────────────────────────────────────────────────────────

resource "google_project_service" "apis" {
  for_each = toset([
    "run.googleapis.com",
    "sqladmin.googleapis.com",
    "storage.googleapis.com",
    "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com",
    "workflows.googleapis.com",
    "cloudscheduler.googleapis.com",
    "cloudbuild.googleapis.com",
    "servicenetworking.googleapis.com",
  ])
  service            = each.key
  disable_on_destroy = false
}

# ── Service Account ───────────────────────────────────────────────────────────

resource "google_service_account" "pipeline_sa" {
  account_id   = "roda-pipeline-sa"
  display_name = "Roda Pipeline Service Account"
  description  = "Used by Cloud Run Jobs for the data pipeline"
}

resource "google_project_iam_member" "sa_roles" {
  for_each = toset([
    "roles/cloudsql.client",
    "roles/storage.objectAdmin",
    "roles/secretmanager.secretAccessor",
    "roles/run.invoker",
    "roles/logging.logWriter",
  ])
  project = var.project_id
  role    = each.key
  member  = "serviceAccount:${google_service_account.pipeline_sa.email}"
}

# ── Artifact Registry ─────────────────────────────────────────────────────────

resource "google_artifact_registry_repository" "repo" {
  location      = var.region
  repository_id = var.artifact_repo
  format        = "DOCKER"
  description   = "Roda pipeline Docker images"

  depends_on = [google_project_service.apis]
}

# ── Cloud Storage (staging) ───────────────────────────────────────────────────

resource "google_storage_bucket" "staging" {
  name          = local.bucket_name
  location      = var.region
  force_destroy = false

  uniform_bucket_level_access = true

  lifecycle_rule {
    condition { age = 30 }
    action    { type = "Delete" }
  }

  depends_on = [google_project_service.apis]
}

# ── Cloud SQL (PostgreSQL 15) ─────────────────────────────────────────────────

resource "google_sql_database_instance" "postgres" {
  name             = var.db_instance_name
  database_version = "POSTGRES_15"
  region           = var.region

  settings {
    tier              = "db-f1-micro"
    availability_type = "ZONAL"
    disk_size         = 10
    disk_autoresize   = true

    backup_configuration {
      enabled    = true
      start_time = "03:00"
    }

    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.vpc.id
    }

    database_flags {
      name  = "log_min_duration_statement"
      value = "1000"
    }
  }

  deletion_protection = false
  depends_on = [
    google_project_service.apis,
    google_service_networking_connection.private_vpc_connection,
  ]
}

resource "google_sql_database" "roda_db" {
  name     = var.db_name
  instance = google_sql_database_instance.postgres.name
}

resource "google_sql_user" "roda_user" {
  name     = var.db_user
  instance = google_sql_database_instance.postgres.name
  password = var.db_password
}

# ── VPC (required for private Cloud SQL) ─────────────────────────────────────

resource "google_compute_network" "vpc" {
  name                    = "roda-vpc"
  auto_create_subnetworks = false
  depends_on              = [google_project_service.apis]
}

resource "google_compute_global_address" "private_ip_range" {
  name          = "roda-private-ip"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 16
  network       = google_compute_network.vpc.id
}

resource "google_service_networking_connection" "private_vpc_connection" {
  network                 = google_compute_network.vpc.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.private_ip_range.name]
}

resource "google_vpc_access_connector" "connector" {
  name          = "roda-vpc-connector"
  region        = var.region
  ip_cidr_range = "10.8.0.0/28"
  network       = google_compute_network.vpc.name
  depends_on    = [google_project_service.apis]
}

# ── Secret Manager ────────────────────────────────────────────────────────────

resource "google_secret_manager_secret" "pgpassword" {
  secret_id = "roda-pgpassword"
  replication { auto {} }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "pgpassword_version" {
  secret      = google_secret_manager_secret.pgpassword.id
  secret_data = var.db_password
}

resource "google_secret_manager_secret" "slack_webhook" {
  count     = var.slack_webhook_url != "" ? 1 : 0
  secret_id = "roda-slack-webhook"
  replication { auto {} }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "slack_webhook_version" {
  count       = var.slack_webhook_url != "" ? 1 : 0
  secret      = google_secret_manager_secret.slack_webhook[0].id
  secret_data = var.slack_webhook_url
}

# ── Cloud Run Jobs ────────────────────────────────────────────────────────────

resource "google_cloud_run_v2_job" "extractor" {
  name     = "roda-extractor-job"
  location = var.region

  template {
    template {
      service_account = google_service_account.pipeline_sa.email
      max_retries     = 1
      timeout         = "3600s"

      vpc_access {
        connector = google_vpc_access_connector.connector.id
        egress    = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image = var.extractor_image != "" ? var.extractor_image : "us-docker.pkg.dev/cloudrun/container/hello"

        resources {
          limits = {
            cpu    = "2"
            memory = "2Gi"
          }
        }

        dynamic "env" {
          for_each = local.common_env
          content {
            name  = env.value.name
            value = env.value.value
          }
        }
        env { name = "MAX_PAGES";  value = "3" }
        env { name = "HEADLESS";   value = "true" }
      }
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_cloud_run_v2_job" "enricher" {
  name     = "roda-enricher-job"
  location = var.region

  template {
    template {
      service_account = google_service_account.pipeline_sa.email
      max_retries     = 1
      timeout         = "1800s"

      vpc_access {
        connector = google_vpc_access_connector.connector.id
        egress    = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image = var.enricher_image != "" ? var.enricher_image : "us-docker.pkg.dev/cloudrun/container/hello"

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
        }

        dynamic "env" {
          for_each = local.common_env
          content {
            name  = env.value.name
            value = env.value.value
          }
        }
        env { name = "ENRICHER_CONCURRENCY"; value = "5" }
      }
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_cloud_run_v2_job" "syncer" {
  name     = "roda-syncer-job"
  location = var.region

  template {
    template {
      service_account = google_service_account.pipeline_sa.email
      max_retries     = 1
      timeout         = "600s"

      vpc_access {
        connector = google_vpc_access_connector.connector.id
        egress    = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image = var.syncer_image != "" ? var.syncer_image : "us-docker.pkg.dev/cloudrun/container/hello"

        resources {
          limits = {
            cpu    = "1"
            memory = "512Mi"
          }
        }

        dynamic "env" {
          for_each = local.common_env
          content {
            name  = env.value.name
            value = env.value.value
          }
        }
        env { name = "SYNCER_BATCH_SIZE"; value = "500" }
      }
    }
  }

  depends_on = [google_project_service.apis]
}

# ── Cloud Workflows ───────────────────────────────────────────────────────────

resource "google_workflows_workflow" "pipeline" {
  name            = "roda-pipeline"
  region          = var.region
  description     = "Orchestrates Extractor → Enricher → Syncer with Slack notifications"
  service_account = google_service_account.pipeline_sa.email
  source_contents = file("${path.module}/../workflows/pipeline.yaml")

  depends_on = [google_project_service.apis]
}

# ── Cloud Scheduler (trigger every 6 hours) ───────────────────────────────────

resource "google_cloud_scheduler_job" "pipeline_trigger" {
  name        = "roda-pipeline-trigger"
  description = "Triggers the Roda pipeline workflow every 6 hours"
  schedule    = "0 */6 * * *"
  time_zone   = "America/Bogota"
  region      = var.region

  http_target {
    uri         = "https://workflowexecutions.googleapis.com/v1/projects/${var.project_id}/locations/${var.region}/workflows/${google_workflows_workflow.pipeline.name}/executions"
    http_method = "POST"
    body        = base64encode(jsonencode({ argument = "{}" }))

    oauth_token {
      service_account_email = google_service_account.pipeline_sa.email
    }
  }

  depends_on = [google_project_service.apis]
}
