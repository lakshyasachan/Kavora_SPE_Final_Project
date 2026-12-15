<#
.SYNOPSIS
  Live view of pods + HPA for the demo (run in a second terminal).
#>
while ($true) {
  Clear-Host
  Write-Host "Kavora on Kubernetes  $(Get-Date -Format HH:mm:ss)" -ForegroundColor Cyan
  kubectl -n kavora get hpa kavora-api
  Write-Host ""
  kubectl -n kavora top pods 2>$null
  Write-Host ""
  kubectl -n kavora get pods -o wide
  Start-Sleep 3
}
