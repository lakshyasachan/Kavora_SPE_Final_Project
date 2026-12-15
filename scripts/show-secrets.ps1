<#
.SYNOPSIS
  Prints the Vault root token and reads the Kavora secrets back *from Vault*
  (for the demo: proves that credentials live in Vault, not in git/manifests).
#>
$ErrorActionPreference = "Stop"
$root = docker exec kavora-jenkins cat /var/jenkins_home/kavora-secrets/vault_root_token
Write-Host "Vault UI     : http://localhost:8200  (method: Token)"
Write-Host "Vault token  : $root`n"
Write-Host "Secrets stored in Vault (read via the Vault CLI inside the cluster):" -ForegroundColor Cyan
kubectl -n vault exec deploy/vault -- vault kv get secret/kavora/api
kubectl -n vault exec deploy/vault -- vault kv get -format=table secret/kavora/database
Write-Host "`nKubernetes auth role used by the pods:" -ForegroundColor Cyan
kubectl -n vault exec deploy/vault -- vault read auth/kubernetes/role/kavora
