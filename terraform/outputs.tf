output "gcs_bucket" {
  description = "GCS staging bucket name"
  value       = google_storage_bucket.staging.name
}

output "db_connection_name" {
  description = "Cloud SQL connection name"
  value       = google_sql_database_instance.postgres.connection_name
}

output "db_private_ip" {
  description = "Cloud SQL private IP"
  value       = google_sql_database_instance.postgres.private_ip_address
}

output "artifact_registry_url" {
  description = "Artifact Registry repository URL"
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${var.artifact_repo}"
}

output "service_account_email" {
  description = "Cloud Run service account email"
  value       = google_service_account.pipeline_sa.email
}

output "extractor_job_name" {
  description = "Cloud Run extractor job name"
  value       = google_cloud_run_v2_job.extractor.name
}

output "enricher_job_name" {
  description = "Cloud Run enricher job name"
  value       = google_cloud_run_v2_job.enricher.name
}

output "syncer_job_name" {
  description = "Cloud Run syncer job name"
  value       = google_cloud_run_v2_job.syncer.name
}

output "workflow_name" {
  description = "Cloud Workflows pipeline name"
  value       = google_workflows_workflow.pipeline.name
}

output "pgpassword_secret_name" {
  description = "Secret Manager secret name for DB password"
  value       = google_secret_manager_secret.pgpassword.name
}
