# Kavora — Automated Fraud Detection with MLOps

Kavora scores card transactions in real time and blocks fraud. It also keeps its own model healthy:

- It watches live traffic for **data drift** and **performance decay**.
- When either appears, it **retrains automatically**.
- A new model is **promoted only if it beats the current champion**.
- Serving pods **hot-swap the model with no downtime**.

Every `git push` runs the whole delivery chain: Jenkins → tests → model quality gate → Docker Hub → Ansible → Kubernetes. Credentials live in **HashiCorp Vault**. Kubernetes **scales the API out with an HPA** when traffic rises. All logs flow into **ELK**.

> CSE 816 Software Production Engineering — final project (domain: **MLOps + FinTech**).

---

## 1. How the project maps to the evaluation criteria

| Criterion | Where it is implemented |
|---|---|
| **Git + GitHub** | This repository; webhook to Jenkins |
| **Jenkins pipeline, GitHub hook trigger (GITScm polling)** | [`Jenkinsfile`](Jenkinsfile); job created as code with `githubPush()` trigger in [`jenkins/casc.yaml`](jenkins/casc.yaml) |
| **Automated tests** | 22 pytest tests ([`tests/`](tests)), run inside the Docker `test` stage, JUnit report in Jenkins |
| **Docker + Docker Compose** | Multi-stage [`Dockerfile`](Dockerfile) (test / runtime); [`docker-compose.yml`](docker-compose.yml) (local stack incl. ELK); [`jenkins/docker-compose.yml`](jenkins/docker-compose.yml) (Jenkins + gateway) |
| **Push to Docker Hub** | Jenkins stage *Push to Docker Hub* (`<user>/kavora:<build>-<sha>` and `latest`) |
| **Ansible playbooks** | [`ansible/site.yml`](ansible/site.yml) deploys the whole platform to Kubernetes |
| **Kubernetes orchestration** | Deployments, StatefulSet, Services, PDB, Jobs, HPA — rendered by Ansible ([`ansible/roles/*/templates`](ansible/roles)) |
| **Changes visible on refresh** | Rolling update with `maxUnavailable: 0` and readiness probes. The dashboard header shows `release vX · build #N · commit` |
| **ELK logging + Kibana dashboard** | JSON logs go over TCP to Logstash, then Elasticsearch. The dashboard *"Kavora – Fraud Detection & MLOps"* is imported automatically |
| **Advanced: Vault** | Vault with the **Kubernetes auth method**. Pods log in with their ServiceAccount token. Postgres gets its password from a Vault init container. Nothing secret is in git or manifests |
| **Advanced: Ansible roles** | `common`, `vault`, `postgres`, `elk`, `kavora` |
| **Advanced: Kubernetes HPA** | `autoscaling/v2` on CPU (2→5 pods), with tuned scale-up and scale-down behaviour |
| **Live patching** | Zero-downtime rolling updates, plus **model hot-swap inside running pods** (no restart) |
| **Domain-specific (5 marks)** | MLOps for finance: drift detection (PSI), automatic retraining, champion/challenger gate, model registry, live precision/recall |
| **Innovation (2 marks)** | See §6 |

---

## 2. Architecture

```mermaid
flowchart LR
  dev([Developer]) -- git push --> gh[(GitHub)]
  gh -- webhook --> jk[Jenkins<br/>Docker container]
  jk -- test / build / gate --> dk[(Docker Hub)]
  jk -- ansible-playbook site.yml --> k8s

  subgraph k8s [Kubernetes - minikube]
    direction TB
    subgraph ns1 [namespace kavora]
      api[kavora-api<br/>FastAPI x2..5<br/>HPA]
      mon[kavora-monitor<br/>drift + retrain + gate]
      sim[kavora-simulator<br/>card-network traffic]
      pg[(PostgreSQL<br/>transactions, model registry)]
    end
    subgraph ns2 [namespace vault]
      vault[HashiCorp Vault<br/>k8s auth]
    end
    subgraph ns3 [namespace logging]
      ls[Logstash] --> es[(Elasticsearch)] --> kb[Kibana]
    end
    sim -- POST /predict --> api
    api -- batch insert --> pg
    mon -- read traffic / write models --> pg
    api -. poll champion, hot-swap .-> pg
    api & mon & pg -. ServiceAccount login .-> vault
    api & mon & sim -. JSON logs / TCP .-> ls
  end

  user([Browser]) -- :8000 / :5601 / :8200 --> gw[nginx gateway] --> k8s
```

**The self-healing loop.** It runs inside `kavora-monitor` every 15 s:

1. Compare the last 3 minutes of traffic with the champion's training distribution, using the **Population Stability Index** per feature.
2. Measure **live recall and precision** from delayed fraud labels (the simulated chargeback feed).
3. On data drift, performance decay or an operator request, collect enough evidence (fraud the champion *missed*), then **train a challenger**. Recent traffic is weighted higher.
4. **Gate:** score the challenger and the champion on the same hold-out of current traffic. Promote only if PR-AUC improves by at least 0.005 and the challenger clears the quality floor on the fixed benchmark.
5. Every API pod polls the registry and **swaps the model in memory**. In-flight requests finish on the old model.

Each release is also checked. The model baked into a new image must pass the CI gate in Jenkins. After deployment, the same in-cluster gate runs against the live champion, so **a code release can never downgrade the production model**.

---

## 3. Repository layout

```
kavora/                 Python package (one image, three roles)
  api/main.py           FastAPI scoring API + dashboard endpoints
  api/static/           "Fraud Control Room" web dashboard (vanilla JS, no CDN)
  ml/data.py            synthetic transaction generator (normal + drift scenarios)
  ml/model.py           gradient-boosted model, threshold tuning, risk signals
  ml/drift.py           PSI drift detection
  ml/gate.py            champion/challenger promotion rules
  ml/train.py           trains the model bundled into the image
  ml/ci_gate.py         CI model quality gate (run by Jenkins)
  monitor.py            MLOps controller (drift -> retrain -> gate -> promote)
  simulator.py          traffic + label generator, controllable from the dashboard
  registry.py           model registry in PostgreSQL
  vault.py              Vault client (Kubernetes auth / token)
  logging_setup.py      JSON logs to stdout + Logstash
tests/                  pytest suite (unit + API + end-to-end drift loop)
Dockerfile              multi-stage: test | runtime
docker-compose.yml      local stack (+ ELK profile)
Jenkinsfile             CI/CD pipeline
jenkins/                Jenkins image, plugins, Configuration-as-Code, gateway
ansible/                site.yml + roles: common, vault, postgres, elk, kavora
scripts/                setup-platform.ps1, show-secrets.ps1, watch-cluster.ps1,
                        gen_kibana_objects.py
docs/DEMO_SCRIPT.md     step-by-step demo for the evaluation
```

---

## 4. Setup (Windows + Docker Desktop + minikube)

### Prerequisites
- Docker Desktop, minikube, kubectl, Git; a Docker Hub account and access token; a GitHub repository; [ngrok](https://ngrok.com) for the webhook.
- **Memory.** The full platform (Kubernetes + ELK + Jenkins) needs about 5 GB for Docker. Raise the WSL limit in `%UserProfile%\.wslconfig`:
  ```ini
  [wsl2]
  memory=5GB
  swap=8GB
  ```
  Then run `wsl --shutdown` and restart Docker Desktop. Close other heavy apps during the demo.

### Steps
1. **Push the code to GitHub**
   ```powershell
   git init; git add .; git commit -m "Kavora initial commit"
   git branch -M main
   git remote add origin https://github.com/<you>/kavora.git
   git push -u origin main
   ```
2. **Configure Jenkins secrets.** Copy `jenkins/.env.example` to `jenkins/.env` and fill in `DOCKERHUB_USER`, `DOCKERHUB_TOKEN`, `GITHUB_REPO_URL` and `JENKINS_ADMIN_PASSWORD`. The file is git-ignored.
3. **Start the platform**
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\setup-platform.ps1
   ```
   This starts minikube with metrics-server, writes the kubeconfig Jenkins uses, and starts Jenkins and the gateway.
4. **Connect the GitHub webhook**
   - Run `ngrok http 8090`. Jenkins uses host port 8090 because a native WSL Jenkins often already holds 8080. Change `JENKINS_PORT` in `jenkins/.env` if needed.
   - In GitHub, open *Settings → Webhooks → Add webhook*.
   - Set the URL to `https://<ngrok-host>/github-webhook/` and the content type to `application/json`.
5. **Run the first build.** In Jenkins (http://localhost:8090), run **kavora-mlops-pipeline** once with `DEPLOY_SCOPE=full`. This deploys Vault, Postgres, ELK and the app. From then on, every push triggers the pipeline.
6. **Open the services**

   | Service | URL | Notes |
   |---|---|---|
   | Dashboard | http://localhost:8000 | |
   | Kibana | http://localhost:5601 | Dashboards → *Kavora – Fraud Detection & MLOps* |
   | Vault | http://localhost:8200 | Token from `scripts\show-secrets.ps1` |

### Local development without Kubernetes
```powershell
docker compose up -d --build                 # API + monitor + simulator + Postgres + Vault
docker compose --profile elk up -d --build   # ... plus Elasticsearch / Logstash / Kibana
```
Dashboard: http://localhost:8000. To run the tests: `pip install -r requirements-dev.txt; pytest`.

---

## 5. Pipeline stages

| # | Stage | What happens |
|---|---|---|
| 1 | Checkout | Triggered by the GitHub webhook. Computes the tag `<build>-<sha>` |
| 2 | Unit Tests | `docker build --target test`, runs pytest in a container, publishes the JUnit report |
| 3 | Build Image | Runtime image. **Trains and bundles the baseline model** at build time |
| 4 | Model Quality Gate | Runs `kavora.ml.ci_gate` in the new image. Fails the build below the quality floor and compares with the live champion |
| 5 | Security Scan | Optional Trivy scan (parameter `SECURITY_SCAN`) |
| 6 | Push to Docker Hub | Pushes `:<build>-<sha>` and `:latest` |
| 7 | Deploy (Ansible) | `ansible-playbook site.yml`: Vault, Postgres, ELK, then a rolling update of the app |
| 8 | Smoke Test | Waits until every request is served by the new build and scores a test transaction. **Runs `kubectl rollout undo` automatically on failure** |

---

## 6. Innovation highlights
- **Self-healing model.** Drift and performance-decay detection feed automatic retraining, a champion/challenger gate and promotion, with no human in the loop.
- **Zero-downtime model hot-swap.** Pods pick up a new champion in memory within about 5 s, with no restart and no dropped requests.
- **Dynamic micro-batching.** Concurrent scoring requests are coalesced into one model call, an inference-server technique used by Triton and TF Serving.
  - On a 2-CPU node, p95 latency fell from about 800 ms to 16 ms.
  - Peak throughput rose from about 19 to 57 tx/s.
  - With 4 CPUs the cluster sustains about 75 tx/s at a p95 of roughly 100 ms.
- **Load-proof health checks.** Liveness and readiness endpoints are async and do no I/O. A pod busy scoring a spike is never mistaken for a dead one, which would otherwise cascade into restarts.
- **Explainable decisions.** Every flagged transaction carries human-readable *risk signals*, for example "transactions in the last hour 8 exceeds 99% of genuine customers".
- **Live control room.** Operators can inject a *card-skimming ring* (data drift) or an 18× traffic spike from the dashboard. They watch recall collapse and recover, and see HPA pods appear in the live feed.
- **Release-safe ML.** The CI gate runs before push. The in-cluster gate runs after deploy, so a code release cannot replace a better production model.
- **Automatic rollback.** A failed smoke test triggers `kubectl rollout undo`. A one-click model rollback is also available, protected by a token stored in Vault.
- **Secrets never touch git.** They are generated once on the controller, written to Vault through stdin, and read by pods through Kubernetes auth.

---

## 7. Design notes and simplifications
- **Synthetic data.** Real card data cannot be shared, so [`kavora/ml/data.py`](kavora/ml/data.py) simulates two behavioural regimes: everyday spending with card-not-present theft, and a holiday season with a cloned-card skimming ring. This makes drift reproducible for the demo.
- **Vault dev mode.** Vault runs in dev mode, which keeps data in memory. Re-running the pipeline (or `ansible-playbook site.yml --tags vault`) re-seeds it. A production setup would use integrated storage and auto-unseal.
- **No Elasticsearch security.** Security is disabled on the single-node cluster to fit the memory budget of a laptop demo.
- **Model registry in PostgreSQL.** The registry is built on PostgreSQL rather than MLflow. That saves about 400 MB of RAM and lets one transaction promote one model atomically.
- **Database password follows Vault.** Every Ansible run streams the current password into PostgreSQL, so Vault stays the single source of truth and passwords can be rotated.
- **Give minikube at least 4 CPUs.** With the docker driver, Kubernetes sees every host core but Docker caps the node container. With only 2 CPUs, HPA scale-out adds pods without adding capacity. `setup-platform.ps1` raises the cap with `docker update --cpus`.

### Verified on the target laptop (Windows 11, 7.2 GB RAM, minikube with the docker driver)

| Check | Result |
|---|---|
| Ansible `site.yml` from the Jenkins image | 26 tasks ok, 0 failed; Vault Kubernetes auth used by the API pods and the Postgres init container |
| Rolling update 102 → 103 under continuous polling | 754 requests, **0 errors** |
| In-cluster release gate | Two new releases were *rejected* because they were not better than the champion |
| HPA at 80 tx/s | Scaled 2 → 4 pods; about 75 tx/s served at a p95 of roughly 100 ms |
| Drift injection | Recall fell to 11%, then challenger v6 was promoted (PR-AUC 0.858 vs 0.580) and pods hot-swapped. Recall recovered |
| ELK | 7,074 log documents indexed from all three services; Kibana dashboard (16 objects) imported automatically |
