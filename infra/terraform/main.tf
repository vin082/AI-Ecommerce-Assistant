terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# 1. EU Artifact Registry (Docker)
resource "google_artifact_registry_repository" "ecom_repo" {
  location      = var.region
  repository_id = "ecom-support"
  description   = "EU container images for E-Com Customer Representative"
  format        = "DOCKER"
}

# 2. Secret Manager Shells (values populated out-of-band / CI)
resource "google_secret_manager_secret" "customer_jwt_key" {
  secret_id = "ecom-customer-jwt-key"
  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }
}

resource "google_secret_manager_secret" "supervisor_admin_token" {
  secret_id = "ecom-supervisor-admin-token"
  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }
}

resource "google_secret_manager_secret" "cloudsql_app_dsn" {
  secret_id = "ecom-cloudsql-app-dsn"
  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }
}

# 3. Dedicated Least-Privilege Service Accounts (per 04_gcp_reference_architecture.md)
locals {
  services = ["web-bff", "support-agent", "orders-gateway", "ingestion", "hitl-worker"]
}

resource "google_service_account" "svc_accounts" {
  for_each     = toset(local.services)
  account_id   = "sa-ecom-${each.key}-${var.environment}"
  display_name = "E-Com ${each.key} (${var.environment})"
}

resource "google_project_iam_member" "vertex_user" {
  for_each = toset(["support-agent", "ingestion"])
  project  = var.project_id
  role     = "roles/aiplatform.user"
  member   = "serviceAccount:${google_service_account.svc_accounts[each.key].email}"
}

resource "google_project_iam_member" "dlp_user" {
  for_each = toset(["support-agent", "ingestion", "hitl-worker"])
  project  = var.project_id
  role     = "roles/dlp.user"
  member   = "serviceAccount:${google_service_account.svc_accounts[each.key].email}"
}

# 4. EU GCS Bucket (Public Access Prevention + Uniform Access + 180-day TTL)
resource "google_storage_bucket" "artifacts" {
  name                        = "ecom-support-artifacts-${var.project_id}-${var.environment}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  lifecycle_rule {
    condition {
      age = 180
    }
    action {
      type = "Delete"
    }
  }
}

# 5. EU Pub/Sub HITL Escalation Topic + DLQ (Storage pinned to EU region per INV-01)
resource "google_pubsub_topic" "hitl_dlq" {
  name = "hitl-escalations-dlq-${var.environment}"
  message_storage_policy {
    allowed_persistence_regions = [var.region]
  }
}

resource "google_pubsub_topic" "hitl_escalations" {
  name = "hitl-escalations-${var.environment}"
  message_storage_policy {
    allowed_persistence_regions = [var.region]
  }
}

# 6. Cloud Armor Security Policy (OWASP WAF + Rate Limiting against LLM cost exhaustion)
resource "google_compute_security_policy" "ecom_armor" {
  name        = "ecom-support-armor-${var.environment}"
  description = "OWASP WAF and rate-limiting policy protecting web-bff"

  rule {
    action   = "deny(403)"
    priority = 1000
    match {
      expr {
        expression = "evaluatePreconfiguredWaf('sqli-v33-stable') || evaluatePreconfiguredWaf('xss-v33-stable')"
      }
    }
    description = "Block SQLi and XSS payloads"
  }

  rule {
    action   = "throttle"
    priority = 2000
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
    rate_limit_options {
      conform_action = "allow"
      exceed_action  = "deny(429)"
      rate_limit_threshold {
        count        = 40
        interval_sec = 60
      }
    }
    description = "Rate-limit customer chat bursts per IP"
  }

  rule {
    action   = "allow"
    priority = 2147483647
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
    description = "Default allow"
  }
}
