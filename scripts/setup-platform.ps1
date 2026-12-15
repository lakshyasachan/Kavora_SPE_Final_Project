<#
.SYNOPSIS
  One-time setup of the Kavora delivery platform on Windows (Docker Desktop + minikube).

.DESCRIPTION
  1. starts minikube (docker driver) and enables metrics-server (needed by the HPA)
  2. writes jenkins/kubeconfig so Jenkins/Ansible can reach the cluster from Docker
  3. builds and starts Jenkins + the localhost gateway (jenkins/docker-compose.yml)

  Then open http://localhost:8090 (JENKINS_PORT) and run the 'kavora-mlops-pipeline' job once
  (or push to GitHub) - the pipeline deploys everything else.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\setup-platform.ps1
#>
param(
  [int]$Cpus = 4,
  [int]$MemoryMB = 4600
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

Step "Checking Docker"
docker info --format "{{.ServerVersion}}" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not running" }

if (-not (Test-Path "jenkins/.env")) {
  Copy-Item "jenkins/.env.example" "jenkins/.env"
  Write-Host "Created jenkins/.env - fill in DOCKERHUB_USER, DOCKERHUB_TOKEN, GITHUB_REPO_URL and JENKINS_ADMIN_PASSWORD, then re-run." -ForegroundColor Yellow
  exit 1
}

Step "Starting minikube ($Cpus CPUs, $MemoryMB MB)"
$status = minikube status --format "{{.Host}}" 2>$null
if ($status -ne "Running") {
  minikube start --driver=docker --cpus=$Cpus --memory=$MemoryMB --disk-size=20g
  if ($LASTEXITCODE -ne 0) { throw "minikube failed to start" }
}
# An existing profile keeps the CPU count it was created with. Kubernetes sees every
# host core but Docker throttles the node container, so HPA scale-out would add pods
# without adding capacity. Lift the container's CPU cap live (no restart needed).
docker update --cpus $Cpus minikube | Out-Null
minikube addons enable metrics-server | Out-Null
$ip = (minikube ip).Trim()
Write-Host "minikube node IP: $ip"

Step "Writing jenkins/kubeconfig (API server reachable from the minikube Docker network)"
$kc = kubectl config view --raw --minify --flatten --context minikube
$kc = ($kc -join "`n") -replace "server: https://127\.0\.0\.1:\d+", "server: https://${ip}:8443"
[System.IO.File]::WriteAllText((Join-Path $root "jenkins/kubeconfig"), $kc + "`n")

$envFile = Get-Content "jenkins/.env"
if ($envFile -match "^MINIKUBE_IP=") { $envFile = $envFile -replace "^MINIKUBE_IP=.*", "MINIKUBE_IP=$ip" }
else { $envFile += "MINIKUBE_IP=$ip" }
[System.IO.File]::WriteAllText((Join-Path $root "jenkins/.env"), ($envFile -join "`n") + "`n")

$jenkinsPort = 8090
$portLine = $envFile | Where-Object { $_ -match "^JENKINS_PORT=(\d+)" } | Select-Object -First 1
if ($portLine) { $jenkinsPort = [int]($portLine -replace "^JENKINS_PORT=", "") }
$running = docker ps --filter "name=^kavora-jenkins$" --format "{{.Names}}"
if (-not $running) {
  # wslrelay / another Jenkins on the port would silently swallow localhost traffic
  $busy = Get-NetTCPConnection -LocalPort $jenkinsPort -State Listen -ErrorAction SilentlyContinue
  if ($busy) {
    $owner = (Get-Process -Id $busy[0].OwningProcess).ProcessName
    throw "Port $jenkinsPort is already used by '$owner'. Set JENKINS_PORT (and JENKINS_URL) in jenkins/.env to a free port."
  }
}

Step "Building and starting Jenkins + gateway"
docker compose -f jenkins/docker-compose.yml --env-file jenkins/.env up -d --build
if ($LASTEXITCODE -ne 0) { throw "docker compose failed" }

Step "Checking that Jenkins can reach the cluster"
Start-Sleep 5
docker exec kavora-jenkins kubectl get nodes

Write-Host @"

Platform ready.
  Jenkins          http://localhost:$jenkinsPort   (job: kavora-mlops-pipeline)
  Kavora dashboard http://localhost:8000   (after the first pipeline run)
  Kibana           http://localhost:5601
  Vault UI         http://localhost:8200   (token: scripts\show-secrets.ps1)

Next: push the repository to GitHub, expose Jenkins with 'ngrok http $jenkinsPort' and add
the webhook https://<ngrok-host>/github-webhook/ to the GitHub repository.
"@ -ForegroundColor Green
