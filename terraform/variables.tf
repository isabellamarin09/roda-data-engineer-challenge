variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "region" {
  description = "GCP region for all resources"
  type        = string
  default     = "us-central1"
}

variable "artifact_repo" {
  description = "Artifact Registry repository name"
  type        = string
  default     = "roda-challenge"
}

variable "db_instance_name" {
  description = "Cloud SQL instance name"
  type        = string
  default     = "roda-postgres"
}

variable "db_name" {
  description = "PostgreSQL database name"
  type        = string
  default     = "roda_db"
}

variable "db_user" {
  description = "PostgreSQL user"
  type        = string
  default     = "roda"
}

variable "db_password" {
  description = "PostgreSQL password (store in terraform.tfvars, never commit)"
  type        = string
  sensitive   = true
}

variable "slack_webhook_url" {
  description = "Slack webhook URL for pipeline notifications"
  type        = string
  sensitive   = true
  default     = ""
}

variable "gcs_bucket_name" {
  description = "GCS bucket name for staging JSONL files"
  type        = string
  default     = ""  # defaults to {project_id}-roda-staging if empty
}

variable "extractor_image" {
  description = "Full image URI for the extractor Cloud Run Job"
  type        = string
  default     = ""
}

variable "enricher_image" {
  description = "Full image URI for the enricher Cloud Run Job"
  type        = string
  default     = ""
}

variable "syncer_image" {
  description = "Full image URI for the syncer Cloud Run Job"
  type        = string
  default     = ""
}
