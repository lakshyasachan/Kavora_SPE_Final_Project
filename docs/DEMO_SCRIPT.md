# Kavora — Demo Script (about 15 minutes)

## Before the evaluators arrive

The platform is already up, and pipeline build #1 or later is green.

Open these browser tabs:

| Tab | URL |
|---|---|
| 1 | Dashboard — http://localhost:8000 |
| 2 | Jenkins — http://localhost:8090 → `kavora-mlops-pipeline` |
| 3 | Kibana — http://localhost:5601 → Dashboards → *Kavora – Fraud Detection & MLOps* |
| 4 | Vault — http://localhost:8200 (token from `scripts\show-secrets.ps1`) |
| 5 | The GitHub repository → Settings → Webhooks (to show the delivery) |

Then prepare the machine:
- **Terminal A:** run `scripts\watch-cluster.ps1` for a live view of the HPA and pods.
- **Terminal B:** open the repository, ready to edit and push.
- In the dashboard, set the traffic to **Normal traffic** at **8/s**. Paste the admin token into the *Operator actions* box.

---

## 1. The product (1 min) — *Dashboard*

Say this:

> "Kavora checks every card transaction in real time. The simulator in the cluster streams synthetic card traffic. Each row in this feed was scored by the model a moment ago."

Point at the screen:
- the **Live transaction stream**, including the *Pod* column (several pods share the load) and the *Truth* column (delayed chargeback labels);
- **Fraud alerts & reasons**, where every block is explained;
- **Score a transaction**: click *Card-not-present theft* to show the JSON response with `risk_signals`.

## 2. CI/CD on a git push (4 min) — *mandatory 1 and 2*

1. In Terminal B, make a visible change. Either:
   - change the tagline in `kavora/api/static/index.html`, or
   - bump `__version__` in `kavora/__init__.py` (for example `1.0.0` → `1.1.0`).
2. Push the change:
   ```powershell
   git commit -am "Release 1.1.0: new tagline"; git push
   ```
3. **GitHub → Webhooks → Recent deliveries:** show the green delivery.
4. **Jenkins:** the build starts on its own. Walk through the stage view:
   - **Unit Tests:** open *Test Result* and show the 22 tests.
   - **Model Quality Gate:** show the console table (candidate vs. champion, PASS).
   - **Push to Docker Hub:** show the new tag on hub.docker.com.
   - **Deploy (Ansible):** point at the roles running (common, vault, postgres, elk, kavora).
5. In **Terminal A**, new pods come up while the old ones stop. That is a rolling update with `maxUnavailable: 0`.
6. **Dashboard:** keep it open during the rollout. It never goes down.
7. Press **F5**. The header shows `release v1.1.0 · build #N · <commit>` and the new tagline.
8. Show the **Smoke Test** stage. Mention the automatic `rollout undo` if it fails.

## 3. Domain: the self-healing model (4 min) — *MLOps, 5 marks*

1. Click **Inject data drift**. Say this:

   > "A card-skimming ring appears: cloned chip cards, near home, at 2 a.m. It is also holiday season."

2. Within about 30–60 s:
   - **Live recall** drops from ~80% to under 20% (*failing*);
   - missed frauds show up in the feed (`fraud · missed`).
3. The **Feature drift** PSI bars turn orange above the 0.2 threshold.
4. The **MLOps timeline** shows *drift detected* → *collecting evidence* → *retrain started*.
5. About 90–120 s after injection:
   - the timeline shows *model promoted*, for example "challenger beat v1 — PR-AUC 0.72 vs 0.52";
   - the **Model registry** shows the new champion;
   - the *Model* column of the feed switches to the new version (hot-swap, no pod restart);
   - **Live recall** recovers to ~85%, with a marker on the recall chart.
6. Click **Cloned-card skimming** in *Score a transaction*. The new model now blocks it and explains why.
7. Optionally, click **Retrain now** under normal traffic. The challenger is **rejected**, because it is not better than the champion. That shows the promotion gate.
8. Optionally, click **Rollback model** for a one-click return to the previous champion.

## 4. Scalability: the HPA (2 min) — *advanced feature*

1. Click **Traffic spike ×10** (80 tx/s).
2. In **Terminal A**, watch the HPA:
   - CPU goes over the 60% target;
   - pods go from 2 to 4 or 5 within about 30–60 s.
3. On the dashboard:
   - *Serving pods* rises;
   - the *Pods serving traffic* bars show new pod names;
   - p95 latency stays low.
4. Click **8/s**. About a minute later the HPA scales back down.

## 5. Logging: ELK (2 min) — *mandatory 3*

1. Open **Kibana → Kavora dashboard** (it refreshes every 10 s). Walk through these panels:
   - transactions approved vs. blocked;
   - fraud alerts over time;
   - requests per pod (the HPA spike is visible);
   - traffic by model version (the hot-swap is visible);
   - max PSI and live recall;
   - the *MLOps events* table.
2. In **Discover**, run `event_type : prediction and is_fraud : true` to show the structured JSON fields.

## 6. Security: Vault (1 min) — *advanced feature*

1. Run `scripts\show-secrets.ps1`, or show the Vault UI at `secret/kavora/database` and `secret/kavora/api`.
2. Explain the two paths:
   - The API pods authenticate with their **Kubernetes ServiceAccount token** (Vault auth method `kubernetes`, role `kavora`, read-only policy).
   - PostgreSQL gets its password from a Vault **init container**.
3. Run `kubectl -n kavora get deploy kavora-api -o yaml | Select-String -i password`. Nothing comes back: no secrets in manifests or git.
4. Show `ansible/group_vars/all.yml`: secrets are generated once by Ansible and streamed into Vault over stdin.

## 7. Wrap-up (30 s) — *innovation*

> "Push-to-production in one webhook. A model that detects its own drift, retrains, and is promoted only when it is better, then hot-swaps with zero downtime. Explainable fraud decisions. Autoscaling. Secrets in Vault. Everything observable in Kibana."

---

### If something goes wrong

| Symptom | Fix |
|---|---|
| Dashboard shows *reconnecting* | Run `kubectl -n kavora get pods`. The gateway needs minikube running (`minikube status`) |
| Recall never recovers | Leave drift running another minute. The monitor waits for 25 missed frauds. Raising the rate to 15/s speeds this up |
| HPA shows `<unknown>` CPU | Run `minikube addons enable metrics-server` and wait 60 s |
| Spike throughput stays flat while pods are added | The minikube container is CPU-capped. Run `docker update --cpus 4 minikube` |
| http://localhost:8080 shows a different Jenkins | That is the native Jenkins service in WSL. Kavora's Jenkins is on **8090**. To free about 350 MB of RAM for the demo, run `wsl -d Ubuntu-24.04 -u root systemctl stop jenkins` |
| Kibana dashboard is empty | Set the time picker to *Last 30 minutes*. Check `kubectl -n logging logs deploy/logstash` |
| Vault lost its data after a restart (dev mode) | Re-run the Jenkins job, or `ansible-playbook site.yml --tags vault` inside the Jenkins container |
