output "resource_group_name" {
  value = azurerm_resource_group.main.name
}

output "api_https_url" {
  description = "Public HTTPS entry point for the Web Dashboard and REST API"
  value       = "https://${azurerm_container_app.api.ingress[0].fqdn}"
}

output "api_container_app_name" {
  value = azurerm_container_app.api.name
}

output "worker_container_app_name" {
  value = azurerm_container_app.worker.name
}

output "acr_name" {
  value = azurerm_container_registry.acr.name
}

output "acr_login_server" {
  value = azurerm_container_registry.acr.login_server
}

output "storage_account_name" {
  value = azurerm_storage_account.csv.name
}

output "servicebus_namespace" {
  value = azurerm_servicebus_namespace.sb.name
}

output "postgres_fqdn" {
  value = azurerm_postgresql_flexible_server.pg.fqdn
}

output "key_vault_name" {
  value = azurerm_key_vault.kv.name
}

output "log_analytics_workspace_name" {
  value = azurerm_log_analytics_workspace.logs.name
}
