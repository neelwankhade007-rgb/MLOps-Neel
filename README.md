# Nexus MLOps setup guide

Nexus MLOps is a web app for uploading datasets, training and registering models, and sending predictions. The repository includes a React frontend, a FastAPI backend, PostgreSQL, MinIO, MLflow, and a separate inference service with a gateway that supports native Kubernetes routing, round robin, weighted round robin, and adaptive routing.

## Prediction routing

Choose a routing strategy from **Inference → Adaptive Load Balancing**. The backend applies that selection to prediction requests; native routing uses the Kubernetes inference Service, while the other strategies send requests through `GATEWAY_URL` (default `http://inference-gateway:8080`). Gateway strategies select only ready replicas discovered through the inference headless Service. On a connection failure, the gateway makes one bounded attempt to fail over to another ready replica.

- **Native Kubernetes Service:** sends traffic to the inference ClusterIP and leaves replica selection to Kubernetes.
- **Round Robin:** the gateway rotates requests evenly across ready replicas.
- **Weighted Round Robin:** the gateway uses smooth weighted rotation. Configure positive integer weights with `WRR_WEIGHTS`, as comma-separated values. The default is `5,3,2`.
- **Adaptive Dynamic Routing:** the gateway selects the healthy replica with the lowest composite penalty, using observed latency (40%), in-flight requests (30%), CPU utilization (20%), and recent errors (10%). CPU readings come from Metrics Server and refresh every five seconds by default. When a signal is unavailable, Adaptive omits it and renormalizes the remaining weights. The gateway needs the namespace-scoped read-only permissions in `kubernetes/config/04-gateway-rbac.yaml` to read pod and pod-metrics data.

The monitoring page shows replica health, routing activity, latency, errors, and resource metrics. Its **Objective Weight Tuning** panel is a simulation preview; changing those sliders does not change the fixed weights used by live Adaptive routing. Strategy selection is held in backend process memory and returns to `DEFAULT_ROUTING_STRATEGY` after a backend restart; the default is `round_robin`.

## Tech stack

- **React, TypeScript, Vite** — browser interface and local frontend development server.
- **FastAPI, Python** — application API, gateway, and inference services.
- **PostgreSQL** — application records and MLflow tracking metadata.
- **MinIO** — S3-compatible storage for datasets and model artifacts.
- **MLflow** — experiment tracking and model artifact access.
- **scikit-learn, XGBoost, pandas** — model training and inference dependencies.
- **Docker Compose** — runs the web app and supporting services in containers.
- **Kubernetes, Minikube** — runs the full app, including inference replicas and gateway, on a local cluster.

## Prerequisites

Choose one setup path below.

- **Kubernetes:** Git, Docker Desktop (or another working Docker Engine), Minikube, and `kubectl`.
- **Docker Compose:** Git and Docker Desktop with Docker Compose v2 (`docker compose`).
- **Local frontend/backend:** Git, Python 3.11, Node.js/npm, and Docker Compose for PostgreSQL, MinIO, and MLflow.

Run commands from the repository root unless a command says otherwise. Examples use PowerShell on Windows; adjust activation commands for your shell.

On Windows, install the Kubernetes prerequisites with WinGet and then open a new terminal. Start Docker Desktop and wait for the engine to become ready before starting Minikube.

```powershell
winget install --id Git.Git --exact
winget install --id Docker.DockerDesktop --exact
winget install --id Kubernetes.minikube --exact
winget install --id Kubernetes.kubectl --exact
git clone https://github.com/Rutwik2005/MLOps.git
cd MLOps
git switch neel-contribution
docker version
minikube version
kubectl version --client
```

For local application development, also install Python 3.11 and Node.js, then follow setup path 3. The container images install their own application dependencies.

## Setup path 1: Kubernetes with Minikube

This path applies the manifests in `kubernetes/`. It includes three inference replicas and the inference gateway. The app's frontend is exposed locally with `kubectl port-forward`.

### 1. Start Minikube

```powershell
minikube start --driver=docker
minikube addons enable metrics-server
kubectl get nodes
```

**Expected shape (example, not exact output):** `kubectl get nodes` shows a node with `STATUS` `Ready`.

### 2. Build and load the project images

Kubernetes uses locally built images with `imagePullPolicy: Never`, so build and load all five project images into Minikube:

```powershell
docker build -t mlops-backend:latest ./backend
docker build -t mlops-frontend:latest ./frontend
docker build -t mlops-mlflow:latest ./mlflow
docker build -t mlops-inference:latest ./inference
docker build -t mlops-gateway:latest ./gateway

minikube image load mlops-backend:latest
minikube image load mlops-frontend:latest
minikube image load mlops-mlflow:latest
minikube image load mlops-inference:latest
minikube image load mlops-gateway:latest
```

**Expected shape (example, not exact output):** each `docker build` ends with a successful image export/tag step; each `minikube image load` reports that the image was loaded.

### 3. Apply the manifests in dependency order

```powershell
kubectl apply -f kubernetes/config/
kubectl apply -f kubernetes/volumes/
kubectl apply -f kubernetes/workloads/01-db.yaml
kubectl apply -f kubernetes/workloads/02-minio.yaml
kubectl apply -f kubernetes/workloads/03-mlflow.yaml
kubectl apply -f kubernetes/workloads/04-backend.yaml
kubectl apply -f kubernetes/workloads/06-inference.yaml
kubectl apply -f kubernetes/networking/02-inference-headless.yaml
kubectl apply -f kubernetes/workloads/07-gateway.yaml
kubectl apply -f kubernetes/workloads/05-frontend.yaml
kubectl apply -f kubernetes/networking/01-ingress.yaml
```

The ingress manifest is applied as a cluster resource; the access steps below use port forwarding and do not require an ingress address. Database and MinIO manifests request persistent volumes. `kubectl apply` may report `created` the first time or `unchanged` when resources already exist.

### 4. Wait for the workloads and check storage

```powershell
kubectl get pods -n mlops
kubectl get pvc -n mlops
```

**Expected shape (example, not exact output):** workload pods eventually show `Running` and `READY` as `1/1`; the inference deployment has three ready pods. Both `db-pvc` and `minio-pvc` should show `Bound`. It can take a few minutes for model artifacts to load. If pods are still starting, check them again and use the troubleshooting commands below.

### 5. Open the app

Keep this command running in a terminal:

```powershell
kubectl port-forward -n mlops service/frontend 8080:80
```

**Expected shape (example):** a line says `Forwarding from 127.0.0.1:8080 -> 80` (and often a similar IPv6 line). Open <http://localhost:8080> in a browser. `Ctrl+C` stops the port forward only.

Optional monitoring manifests are separate from the app workloads. Apply them if you need Prometheus and Grafana:

```powershell
kubectl apply -f kubernetes/monitoring/
```

### 6. Prepare a model on a fresh cluster

The manifests reference an existing MLflow run. On a fresh cluster, open the frontend, create an account, upload a dataset, train a model, register the completed run and create a deployment in **Registry & Deployments**. Training must produce both the model artifact and `explicit_schema.json`.

Provision the operator key before starting the backend. For a backend that is already running, restart it after provisioning so it reads the new Secret. Use an operator-only password manager to store a unique, high-entropy key. This PowerShell command prompts for it without echoing it or storing it in command history.

```powershell
$protectedKey = Read-Host 'Shared serving pool operator key' -AsSecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($protectedKey)
try {
    $value = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    if ($value.Length -lt 32) { throw 'Use a generated key of at least 32 characters.' }
    @{
        apiVersion = 'v1'
        kind = 'Secret'
        metadata = @{ name = 'mlops-serving-operator'; namespace = 'mlops' }
        type = 'Opaque'
        data = @{ key = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($value)) }
    } | ConvertTo-Json -Depth 4 -Compress | kubectl apply --server-side -f -
    if ($LASTEXITCODE -ne 0) { throw 'Operator key setup failed.' }
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    Remove-Variable value, protectedKey -ErrorAction SilentlyContinue
}
kubectl -n mlops rollout restart deployment/backend
kubectl -n mlops rollout status deployment/backend --timeout=180s
```

In **Registry & Deployments → Shared serving pool**, select an owned deployment, enter the operator key and activate it. Predictions pause during the transition and resume after all three replicas and the gateway report the selected run. A failed rollout attempts to restore the previous run. For an unavailable pool, check inference and backend logs before retrying an owned known-good deployment. Preserve the database journal and avoid applying the static inference manifest over an activated deployment because it contains the bootstrap run ID. Image-only upgrades preserve the active run.

### Optional benchmarking

Install Python 3.10 or later and k6. On Windows, use `winget install --id GrafanaLabs.k6 --exact` and verify it with `k6 version`. Apply the monitoring manifests before benchmarking. Follow the [k6 setup and execution guide](benchmarks/k6/README.md) for the backend and Prometheus port-forwards, authenticated deployment selection, offline validation and analysis. The checked-in benchmark corpus is designed for the documented Titanic feature schema. For another model, prepare a compatible synthetic corpus and validate it against that deployment's schema. Install Matplotlib in your benchmark environment if exporting the PNG and SVG evaluation figures.

## Setup path 2: Docker Compose

Compose runs the frontend, backend, PostgreSQL, MinIO, and MLflow. The Compose file does not start the separate inference service or gateway; use the Kubernetes path for the full inference replica/gateway stack.

From the repository root:

```powershell
docker compose up -d --build
docker compose ps
```

**Expected shape (example, not exact output):** `docker compose ps` lists `db`, `minio`, `mlflow`, `backend`, and `frontend`; their state becomes `Up`/`running` after startup.

Open:

- App: <http://localhost:5173>
- Backend API docs: <http://localhost:8000/docs>
- MLflow: <http://localhost:5000>
- MinIO console: <http://localhost:9001>

To stop the services and keep their named data volumes:

```powershell
docker compose down
```

## Setup path 3: Local frontend and backend

Use this path for direct source editing with the supporting database, object storage, and tracking server in Compose. Predictions that require the separate inference gateway need that gateway reachable too; Compose alone does not start it.

### 1. Create and install the root Python environment

Run from the repository root:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt -r requirements-ml.txt
```

The root `.venv` is a local, ignored Python environment; it is not committed project code. Create it once per checkout, activate it when working in Python, and install packages into it. `requirements.txt` contains shared API, database, test, and benchmark dependencies. `requirements-ml.txt` adds the larger MLflow, pandas, scikit-learn, XGBoost, and Boto3 dependencies used by backend training and inference. Installing both is needed for the full local backend.

Other requirement files serve narrower purposes:

- `backend/requirements.txt` — full set needed to build the backend image, including its ML dependencies.
- `gateway/requirements.txt` — FastAPI, Uvicorn, HTTPX, and Pydantic for the gateway image and gateway tests.
- `inference/requirements.txt` — FastAPI, Uvicorn, Pydantic, and the ML dependencies for the inference image.

Dockerfiles install the requirements file in their own component directory. They keep each image's dependencies scoped to that service; the root files support a shared local development/test environment.

### 2. Start the supporting services

```powershell
docker compose up -d db minio mlflow
docker compose ps
```

**Expected shape (example, not exact output):** `db`, `minio`, and `mlflow` report `Up`/`running`.

### 3. Run the backend

In the activated Python environment, start a backend terminal from the repository root:

```powershell
$env:DATABASE_URL = "postgresql://mlops:mlops_password@localhost:5432/mlops_db"
$env:MINIO_ENDPOINT = "localhost:9000"
$env:MINIO_ACCESS_KEY = "admin"
$env:MINIO_SECRET_KEY = "password"
$env:MLFLOW_TRACKING_URI = "http://localhost:5000"
$env:MLFLOW_S3_ENDPOINT_URL = "http://localhost:9000"
$env:AWS_ACCESS_KEY_ID = "admin"
$env:AWS_SECRET_ACCESS_KEY = "password"
python -m uvicorn main:app --app-dir backend --reload --port 8000
```

**Expected shape (example):** Uvicorn reports that the server is running at `http://127.0.0.1:8000`. The API docs are at <http://localhost:8000/docs>.

### 4. Run the frontend

In a second terminal, from the repository root:

```powershell
cd frontend
npm ci
$env:VITE_API_URL = "http://localhost:8000/api/v1"
npm run dev
```

**Expected shape (example):** Vite prints a `Local` URL, usually `http://localhost:5173/`. Open that URL in a browser. `npm ci` installs the versions locked in `package-lock.json`.

## Run and test

### Gateway tests

From the repository root with the root `.venv` active and both root requirements files installed:

```powershell
$env:PYTHONPATH = "gateway;backend"
python -m pytest gateway/test_gateway.py -v
```

**Expected shape (example, not exact output):** pytest prints test names/progress and finishes with a summary such as `passed`; a failure summary identifies the failed test.

### Frontend checks

From `frontend/` after `npm ci`:

```powershell
npm run lint
npm run build
```

The build command runs TypeScript project checks and creates the production frontend bundle. **Expected shape (example):** both commands exit without an error; the build reports generated assets under `dist/`.

## After code changes

- **Compose:** rebuild the changed service. For example, `docker compose up -d --build backend frontend`. If you changed only the MLflow Dockerfile, use `docker compose up -d --build mlflow`.
- **Kubernetes:** rebuild and load the changed project's image, then restart that deployment. Example for the backend:

  ```powershell
  docker build -t mlops-backend:latest ./backend
  minikube image load mlops-backend:latest
  kubectl rollout restart deployment/backend -n mlops
  kubectl rollout status deployment/backend -n mlops
  ```

  Replace the image, build directory, and deployment name for the component you changed. This applies to the five locally built images: backend, frontend, MLflow, inference, and gateway.
- **Local development:** Uvicorn reloads backend source changes. Vite refreshes frontend changes. Re-run `npm run lint` and `npm run build` for frontend checks.

## Stop safely

- **Local Python processes:** press `Ctrl+C` in each Uvicorn/Vite terminal.
- **Compose:** run `docker compose down`. This stops/removes the containers and network while keeping the named PostgreSQL and MinIO volumes.
- **Kubernetes app access:** press `Ctrl+C` in the port-forward terminal. The cluster keeps running.
- **Minikube:** run `minikube stop` to stop the cluster while retaining its Kubernetes resources and persistent data. Start it later with `minikube start --driver=docker`.

## Troubleshooting

- **A pod is `Pending`, `ImagePullBackOff`, or not ready:** run `kubectl get pods -n mlops` and `kubectl describe pod -n mlops <pod-name>`. Confirm all five `mlops-*` images were built and loaded, then inspect logs with `kubectl logs -n mlops <pod-name>`.
- **Inference pods are not ready:** the inference container loads a model and schema from MLflow on startup. Check `kubectl logs -n mlops deployment/inference-service` and confirm MLflow and MinIO are ready.
- **PVC remains `Pending`:** run `kubectl get pvc -n mlops` and `kubectl describe pvc -n mlops <pvc-name>`; Minikube needs a working storage provisioner.
- **Browser cannot reach the Kubernetes app:** leave the `kubectl port-forward` command running and open <http://localhost:8080>.
- **Compose services are not running:** inspect `docker compose ps` and `docker compose logs <service-name>` (for example, `docker compose logs backend`).
- **Local frontend requests fail:** check that the backend is running on port 8000 and that `VITE_API_URL` was set before starting Vite.

## Quick restart after stopping Minikube

Use these steps to reopen the existing Nexus dashboard after `minikube stop`.

1. Open Docker Desktop and wait for Docker to start. Then run this in PowerShell.

   ```powershell
   minikube -p minikube start
   ```

2. **Optional readiness check.** This command waits for the existing inference deployment to become ready. It is read-only.

   ```powershell
   kubectl --context minikube -n mlops rollout status deployment/inference-service --timeout=180s
   ```

   For a quick snapshot, run `kubectl --context minikube -n mlops get pods`. Expect all three inference Pods to report ready.

3. Start the dashboard tunnel and leave that PowerShell window open.

   ```powershell
   kubectl --context minikube -n mlops port-forward --address 127.0.0.1 service/frontend 8080:80
   ```

4. Open <http://127.0.0.1:8080> and sign in. Your existing model and data are preserved when you restart the same Minikube profile.

