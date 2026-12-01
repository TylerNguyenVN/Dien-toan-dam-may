variable "location" {
  description = "Azure region (Azure for Students allowed: koreacentral, eastasia, malaysiawest, indiasouthcentral, uaenorth)"
  type        = string
  default     = "koreacentral"
}

variable "project_prefix" {
  description = "Short lowercase alphanumeric prefix for Azure resources"
  type        = string
  default     = "csvlab09"
}

variable "image_tag" {
  description = "Docker image tag in Azure Container Registry"
  type        = string
  default     = "v1"
}

variable "alert_email" {
  description = "Email address for Azure Monitor Failure Drill alert notifications (leave empty to skip alert email)"
  type        = string
  default     = ""
}

variable "owner_api_token" {
  description = "Bearer token for DATASET_OWNER role stored in Key Vault"
  type        = string
  sensitive   = true
  default     = "owner-token-2026"
}

variable "analyst_api_token" {
  description = "Bearer token for ANALYST role stored in Key Vault"
  type        = string
  sensitive   = true
  default     = "analyst-token-2026"
}

variable "pg_sku_name" {
  description = "PostgreSQL Flexible Server SKU (e.g., B_Standard_B1ms, B_Standard_B2s, GP_Standard_D2s_v3)"
  type        = string
  default     = "B_Standard_B2s"
}
