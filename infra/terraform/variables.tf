variable "project_id" {
  description = "EU-resident GCP Project ID"
  type        = string
}

variable "region" {
  description = "Approved EU GCP Region (e.g., europe-west1 or europe-west4)"
  type        = string
  default     = "europe-west1"

  validation {
    condition = contains([
      "europe-west1",
      "europe-west3",
      "europe-west4",
      "europe-west8",
      "europe-west9",
      "europe-north1",
      "europe-central2",
      "europe-southwest1"
    ], var.region)
    error_message = "INV-01 EU Residency Violation: region must be an approved European GCP region."
  }
}

variable "environment" {
  description = "Deployment environment (dev, staging, prod)"
  type        = string
  default     = "dev"
}
