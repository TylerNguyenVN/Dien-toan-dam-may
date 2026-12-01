terraform {
  required_version = ">= 1.5.0"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

provider "azurerm" {
  features {
    key_vault {
      purge_soft_delete_on_destroy = true
    }
  }
}

data "azurerm_client_config" "current" {}

resource "random_string" "suffix" {
  length  = 6
  special = false
  upper   = false
}

resource "random_password" "pg_admin" {
  length  = 24
  special = false
}

resource "azurerm_resource_group" "main" {
  name     = "rg-${var.project_prefix}-${random_string.suffix.result}"
  location = var.location
}

# 1. Private Network & DNS Isolation (DB has zero public internet exposure)
resource "azurerm_virtual_network" "main" {
  name                = "vnet-${var.project_prefix}"
  address_space       = ["10.0.0.0/16"]
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
}

resource "azurerm_subnet" "apps" {
  name                 = "snet-container-apps"
  resource_group_name  = azurerm_resource_group.main.name
  virtual_network_name = azurerm_virtual_network.main.name
  address_prefixes     = ["10.0.0.0/23"]

  delegation {
    name = "container-apps-delegation"
    service_delegation {
      name = "Microsoft.App/environments"
      actions = [
        "Microsoft.Network/virtualNetworks/subnets/join/action",
      ]
    }
  }
}

resource "azurerm_subnet" "postgres" {
  name                 = "snet-postgres"
  resource_group_name  = azurerm_resource_group.main.name
  virtual_network_name = azurerm_virtual_network.main.name
  address_prefixes     = ["10.0.2.0/24"]

  delegation {
    name = "postgres-flexible-delegation"
    service_delegation {
      name = "Microsoft.DBforPostgreSQL/flexibleServers"
      actions = [
        "Microsoft.Network/virtualNetworks/subnets/join/action",
      ]
    }
  }
}

resource "azurerm_private_dns_zone" "postgres" {
  name                = "${var.project_prefix}${random_string.suffix.result}.private.postgres.database.azure.com"
  resource_group_name = azurerm_resource_group.main.name
}

resource "azurerm_private_dns_zone_virtual_network_link" "postgres" {
  name                  = "vnet-link-postgres"
  resource_group_name   = azurerm_resource_group.main.name
  private_dns_zone_name = azurerm_private_dns_zone.postgres.name
  virtual_network_id    = azurerm_virtual_network.main.id
}

# 2. Private Container Registry
resource "azurerm_container_registry" "acr" {
  name                = "${var.project_prefix}acr${random_string.suffix.result}"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  sku                 = "Basic"
  admin_enabled       = false
}

# 3. Private Object Storage (CSV Raw + Result Summaries)
resource "azurerm_storage_account" "csv" {
  name                            = "${var.project_prefix}st${random_string.suffix.result}"
  resource_group_name             = azurerm_resource_group.main.name
  location                        = azurerm_resource_group.main.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false

  blob_properties {
    versioning_enabled = true
  }
}

resource "azurerm_storage_container" "csv_data" {
  name                  = "csv-data"
  storage_account_id    = azurerm_storage_account.csv.id
  container_access_type = "private"
}

# 4. Durable Queue + Built-in Dead-Letter Queue (Service Bus Basic)
resource "azurerm_servicebus_namespace" "sb" {
  name                = "${var.project_prefix}-sb-${random_string.suffix.result}"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  sku                 = "Basic"
}

resource "azurerm_servicebus_queue" "ingestion" {
  name                                = "csv-ingestion-jobs"
  namespace_id                        = azurerm_servicebus_namespace.sb.id
  max_delivery_count                  = 3
  dead_lettering_on_message_expiration = true
  lock_duration                       = "PT2M"
}

# 5. Private Managed PostgreSQL Flexible Server (Burstable B1ms for Student Budget)
resource "azurerm_postgresql_flexible_server" "pg" {
  name                          = "${var.project_prefix}-pg-${random_string.suffix.result}"
  resource_group_name           = azurerm_resource_group.main.name
  location                      = azurerm_resource_group.main.location
  version                       = "15"
  delegated_subnet_id           = azurerm_subnet.postgres.id
  private_dns_zone_id           = azurerm_private_dns_zone.postgres.id
  public_network_access_enabled = false
  administrator_login           = "pgadmin"
  administrator_password        = random_password.pg_admin.result
  sku_name                      = "B_Standard_B1ms"
  storage_mb                    = 32768
  backup_retention_days         = 7
  geo_redundant_backup_enabled  = false

  depends_on = [azurerm_private_dns_zone_virtual_network_link.postgres]
}

resource "azurerm_postgresql_flexible_server_database" "db" {
  name      = "csv_analytics"
  server_id = azurerm_postgresql_flexible_server.pg.id
  collation = "en_US.utf8"
  charset   = "utf8"
}

# 6. Workload Identities & Least-Privilege RBAC
resource "azurerm_user_assigned_identity" "api" {
  name                = "id-${var.project_prefix}-api"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
}

resource "azurerm_user_assigned_identity" "worker" {
  name                = "id-${var.project_prefix}-worker"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
}

resource "azurerm_key_vault" "kv" {
  name                       = "${var.project_prefix}kv${random_string.suffix.result}"
  location                   = azurerm_resource_group.main.location
  resource_group_name        = azurerm_resource_group.main.name
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  soft_delete_retention_days = 7
  purge_protection_enabled   = false
}

resource "azurerm_role_assignment" "deployer_kv_officer" {
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "azurerm_role_assignment" "api_kv_user" {
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.api.principal_id
}

resource "azurerm_role_assignment" "worker_kv_user" {
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.worker.principal_id
}

resource "azurerm_role_assignment" "api_acr_pull" {
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.api.principal_id
}

resource "azurerm_role_assignment" "worker_acr_pull" {
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.worker.principal_id
}

resource "azurerm_role_assignment" "api_blob_contrib" {
  scope                = azurerm_storage_account.csv.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.api.principal_id
}

resource "azurerm_role_assignment" "worker_blob_contrib" {
  scope                = azurerm_storage_account.csv.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.worker.principal_id
}

resource "azurerm_role_assignment" "api_sb_sender" {
  scope                = azurerm_servicebus_queue.ingestion.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = azurerm_user_assigned_identity.api.principal_id
}

resource "azurerm_role_assignment" "worker_sb_receiver" {
  scope                = azurerm_servicebus_queue.ingestion.id
  role_definition_name = "Azure Service Bus Data Receiver"
  principal_id         = azurerm_user_assigned_identity.worker.principal_id
}

resource "azurerm_role_assignment" "worker_sb_sender" {
  scope                = azurerm_servicebus_queue.ingestion.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = azurerm_user_assigned_identity.worker.principal_id
}

resource "azurerm_key_vault_secret" "database_url" {
  name         = "database-url"
  value        = "postgresql+psycopg2://pgadmin:${random_password.pg_admin.result}@${azurerm_postgresql_flexible_server.pg.fqdn}:5432/csv_analytics?sslmode=require"
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [azurerm_role_assignment.deployer_kv_officer]
}

resource "azurerm_key_vault_secret" "owner_token" {
  name         = "owner-api-token"
  value        = var.owner_api_token
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [azurerm_role_assignment.deployer_kv_officer]
}

resource "azurerm_key_vault_secret" "analyst_token" {
  name         = "analyst-api-token"
  value        = var.analyst_api_token
  key_vault_id = azurerm_key_vault.kv.id
  depends_on   = [azurerm_role_assignment.deployer_kv_officer]
}

# 7. Observability: Log Analytics & Actionable Failure Drill Alert
resource "azurerm_log_analytics_workspace" "logs" {
  name                = "law-${var.project_prefix}-${random_string.suffix.result}"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  sku                 = "PerGB2018"
  retention_in_days   = 30
}

resource "azurerm_monitor_action_group" "ops" {
  count               = var.alert_email != "" ? 1 : 0
  name                = "ag-${var.project_prefix}-ops"
  resource_group_name = azurerm_resource_group.main.name
  short_name          = "csvops"

  email_receiver {
    name          = "OpsEmail"
    email_address = var.alert_email
  }
}

resource "azurerm_monitor_scheduled_query_rules_alert_v2" "failure_drill" {
  count                = var.alert_email != "" ? 1 : 0
  name                 = "alert-${var.project_prefix}-job-failed"
  resource_group_name  = azurerm_resource_group.main.name
  location             = azurerm_resource_group.main.location
  evaluation_frequency = "PT1M"
  window_duration      = "PT5M"
  scopes               = [azurerm_log_analytics_workspace.logs.id]
  severity             = 2
  description          = "Condition: JOB_FAILED count >= 1 in 5m window (1m evaluation, ~1-2m expected delay). First Recovery Action: Verify last PUBLISHED dashboard snapshot remains online, inspect failed job_id in /api/v1/jobs?status=FAILED and Service Bus DLQ, then trigger POST /api/v1/jobs/{job_id}/retry."

  criteria {
    query                   = "ContainerAppConsoleLogs_CL | where Log_s contains \"JOB_FAILED\""
    time_aggregation_method = "Count"
    threshold               = 1
    operator                = "GreaterThanOrEqual"

    failing_periods {
      minimum_failing_periods_to_trigger_alert = 1
      number_of_evaluation_periods             = 1
    }
  }

  action {
    action_groups = [azurerm_monitor_action_group.ops[0].id]
  }
}

# 8. Compute: Container Apps Environment + API (Public HTTPS) + Worker (Internal Only)
resource "azurerm_container_app_environment" "env" {
  name                       = "cae-${var.project_prefix}"
  location                   = azurerm_resource_group.main.location
  resource_group_name        = azurerm_resource_group.main.name
  log_analytics_workspace_id = azurerm_log_analytics_workspace.logs.id
  infrastructure_subnet_id   = azurerm_subnet.apps.id

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}

resource "azurerm_container_app" "api" {
  name                         = "ca-${var.project_prefix}-api"
  container_app_environment_id = azurerm_container_app_environment.env.id
  resource_group_name          = azurerm_resource_group.main.name
  revision_mode                = "Multiple"
  workload_profile_name        = "Consumption"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.api.id]
  }

  registry {
    server   = azurerm_container_registry.acr.login_server
    identity = azurerm_user_assigned_identity.api.id
  }

  secret {
    name                = "database-url"
    key_vault_secret_id = azurerm_key_vault_secret.database_url.versionless_id
    identity            = azurerm_user_assigned_identity.api.id
  }

  secret {
    name                = "owner-api-token"
    key_vault_secret_id = azurerm_key_vault_secret.owner_token.versionless_id
    identity            = azurerm_user_assigned_identity.api.id
  }

  secret {
    name                = "analyst-api-token"
    key_vault_secret_id = azurerm_key_vault_secret.analyst_token.versionless_id
    identity            = azurerm_user_assigned_identity.api.id
  }

  ingress {
    external_enabled           = true
    target_port                = 8000
    allow_insecure_connections = false
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 1
    max_replicas = 3

    container {
      name   = "api"
      image  = "${azurerm_container_registry.acr.login_server}/csv-analytics:${var.image_tag}"
      cpu    = 0.5
      memory = "1Gi"

      env {
        name  = "ENVIRONMENT"
        value = "azure"
      }
      env {
        name  = "STORAGE_BACKEND"
        value = "azure_blob"
      }
      env {
        name  = "AZURE_STORAGE_ACCOUNT_URL"
        value = azurerm_storage_account.csv.primary_blob_endpoint
      }
      env {
        name  = "AZURE_STORAGE_CONTAINER"
        value = azurerm_storage_container.csv_data.name
      }
      env {
        name  = "QUEUE_BACKEND"
        value = "azure_servicebus"
      }
      env {
        name  = "AZURE_SERVICEBUS_FQDN"
        value = "${azurerm_servicebus_namespace.sb.name}.servicebus.windows.net"
      }
      env {
        name  = "AZURE_SERVICEBUS_QUEUE_NAME"
        value = azurerm_servicebus_queue.ingestion.name
      }
      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.api.client_id
      }
      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }
      env {
        name        = "OWNER_API_TOKEN"
        secret_name = "owner-api-token"
      }
      env {
        name        = "ANALYST_API_TOKEN"
        secret_name = "analyst-api-token"
      }

      liveness_probe {
        transport = "HTTP"
        path      = "/health"
        port      = 8000
      }
    }
  }

  depends_on = [
    azurerm_role_assignment.api_acr_pull,
    azurerm_role_assignment.api_kv_user,
    azurerm_role_assignment.api_blob_contrib,
    azurerm_role_assignment.api_sb_sender,
    azurerm_key_vault_secret.database_url,
    azurerm_key_vault_secret.owner_token,
    azurerm_key_vault_secret.analyst_token,
    azurerm_postgresql_flexible_server_database.db,
  ]
}

resource "azurerm_container_app" "worker" {
  name                         = "ca-${var.project_prefix}-worker"
  container_app_environment_id = azurerm_container_app_environment.env.id
  resource_group_name          = azurerm_resource_group.main.name
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.worker.id]
  }

  registry {
    server   = azurerm_container_registry.acr.login_server
    identity = azurerm_user_assigned_identity.worker.id
  }

  secret {
    name                = "database-url"
    key_vault_secret_id = azurerm_key_vault_secret.database_url.versionless_id
    identity            = azurerm_user_assigned_identity.worker.id
  }

  # No ingress block: Worker is completely unreachable from the public Internet
  template {
    min_replicas = 1
    max_replicas = 2

    container {
      name    = "worker"
      image   = "${azurerm_container_registry.acr.login_server}/csv-analytics:${var.image_tag}"
      command = ["python", "-m", "backend.app.worker"]
      cpu     = 0.5
      memory  = "1Gi"

      env {
        name  = "ENVIRONMENT"
        value = "azure"
      }
      env {
        name  = "STORAGE_BACKEND"
        value = "azure_blob"
      }
      env {
        name  = "AZURE_STORAGE_ACCOUNT_URL"
        value = azurerm_storage_account.csv.primary_blob_endpoint
      }
      env {
        name  = "AZURE_STORAGE_CONTAINER"
        value = azurerm_storage_container.csv_data.name
      }
      env {
        name  = "QUEUE_BACKEND"
        value = "azure_servicebus"
      }
      env {
        name  = "AZURE_SERVICEBUS_FQDN"
        value = "${azurerm_servicebus_namespace.sb.name}.servicebus.windows.net"
      }
      env {
        name  = "AZURE_SERVICEBUS_QUEUE_NAME"
        value = azurerm_servicebus_queue.ingestion.name
      }
      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.worker.client_id
      }
      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }

      liveness_probe {
        transport = "HTTP"
        path      = "/health"
        port      = 8081
      }
    }
  }

  depends_on = [
    azurerm_role_assignment.worker_acr_pull,
    azurerm_role_assignment.worker_kv_user,
    azurerm_role_assignment.worker_blob_contrib,
    azurerm_role_assignment.worker_sb_receiver,
    azurerm_role_assignment.worker_sb_sender,
    azurerm_key_vault_secret.database_url,
    azurerm_postgresql_flexible_server_database.db,
  ]
}
