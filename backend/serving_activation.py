"""Single-pool activation coordinator. The database is the transition journal."""
import json
import logging
import os
from pathlib import Path
import ssl
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from models import Base, ServingPool, SessionLocal, engine

logger = logging.getLogger(__name__)
LOCK = 1385492184
TRANSITION = ("queued", "activating", "rolling_back")
AVAILABLE = ("ready", "rolled_back")
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
DEFAULT_RUN = os.getenv("INFERENCE_RUN_ID", "b0ca6d39e884422fa6fdb3471a2c1349")


def state(db):
    return db.get(ServingPool, 1)


def try_transaction_lock(db, shared=False):
    function = "pg_try_advisory_xact_lock_shared" if shared else "pg_try_advisory_xact_lock"
    return db.execute(text(f"select {function}(:key)"), {"key": LOCK}).scalar()


class PoolCluster:
    def __init__(self):
        self.namespace = (SA / "namespace").read_text().strip()
        self.context = ssl.create_default_context(cafile=str(SA / "ca.crt"))
        self.deployment = f"/apis/apps/v1/namespaces/{self.namespace}/deployments/inference-service"

    def kube(self, path, patch=None):
        headers = {"Authorization": "Bearer " + (SA / "token").read_text().strip()}
        if patch is not None:
            headers["Content-Type"] = "application/strategic-merge-patch+json"
        request = Request("https://kubernetes.default.svc" + path,
                          json.dumps(patch).encode() if patch is not None else None, headers,
                          method="PATCH" if patch is not None else "GET")
        with urlopen(request, context=self.context, timeout=5) as response:
            return json.load(response)

    def start_rollout(self, run_id):
        result = self.kube(self.deployment, {
            "spec": {"strategy": {"type": "Recreate", "rollingUpdate": None},
                     "template": {"spec": {"containers": [{
                         "name": "inference-service", "env": [{"name": "MODEL_RUN_ID", "value": run_id}]
                     }]}}},
        })
        return result["metadata"]["generation"]

    def ready_count(self, run_id):
        path = f"/api/v1/namespaces/{self.namespace}/pods?" + urlencode({"labelSelector": "app=inference-service"})
        items = self.kube(path)["items"]
        if len(items) != 3 or any(p["metadata"].get("deletionTimestamp") for p in items):
            return 0
        ready = 0
        for pod in items:
            ip = pod["status"].get("podIP")
            if not ip:
                continue
            try:
                with urlopen(f"http://{ip}:8000/ready", timeout=2) as response:
                    data = json.load(response)
                ready += (data.get("status") == "ready" and data.get("run_id") == run_id
                          and data.get("replica_id") == pod["metadata"]["name"])
            except (OSError, ValueError):
                continue
        return ready

    def wait(self, run_id, generation, progress, timeout=110):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                deployment = self.kube(self.deployment)
                status = deployment.get("status", {})
                count = self.ready_count(run_id)
                progress(count)
                if (deployment["metadata"]["generation"] == generation
                        and status.get("observedGeneration", 0) >= generation
                        and status.get("updatedReplicas") == status.get("readyReplicas") == 3 and count == 3):
                    with urlopen(os.getenv("GATEWAY_URL", "http://inference-gateway:8080") + "/ready",
                                 timeout=2) as response:
                        gateway = json.load(response)
                    if gateway.get("model_run_id") == run_id and gateway.get("available_replicas") == 3:
                        return
            except (OSError, KeyError, ValueError):
                pass
            time.sleep(2)
        raise RuntimeError("Serving pool did not converge on the requested run")


def reconcile(db, cluster, pool):
    def progress(ready):
        if ready != pool.ready_replicas:
            pool.ready_replicas = ready
            db.commit()

    def apply(run_id, phase):
        pool.phase = phase
        pool.ready_replicas = 0
        db.commit()
        cluster.wait(run_id, cluster.start_rollout(run_id), progress)

    if pool.phase == "queued":
        try:
            apply(pool.target_run, "activating")
        except Exception:
            logger.exception("Model activation failed; restoring previous run")
        else:
            pool.active_run = pool.target_run
            pool.target_run = None
            pool.phase = "ready"
            pool.message = None
            db.commit()
            return
    # An interrupted activation may have patched Kubernetes before its database commit.
    try:
        apply(pool.active_run, "rolling_back")
    except Exception:
        logger.exception("Automatic model rollback failed")
        pool.phase = "unavailable"
        pool.message = "Rollback could not be verified. Operator intervention required."
    else:
        pool.phase = "rolled_back"
        pool.message = "Activation did not complete. The previous run was restored."
    pool.target_run = None
    db.commit()


def worker():
    while True:
        try:
            with SessionLocal() as reader:
                pending = state(reader)
                needs_work = bool(pending and pending.phase in TRANSITION)
            if not needs_work:
                time.sleep(2)
                continue
            # Bind the Session to this exact connection across commits.
            with engine.connect() as connection:
                acquired = connection.execute(text("select pg_try_advisory_lock(:key)"), {"key": LOCK}).scalar()
                connection.commit()
                if acquired:
                    try:
                        with SessionLocal(bind=connection) as db:
                            pool = state(db)
                            if pool and pool.phase in TRANSITION:
                                reconcile(db, PoolCluster(), pool)
                    finally:
                        connection.rollback()
                        connection.execute(text("select pg_advisory_unlock(:key)"), {"key": LOCK})
                        connection.commit()
        except Exception:
            logger.exception("Serving activation reconciliation failed")
        time.sleep(2)


def initialize():
    Base.metadata.create_all(engine, tables=[ServingPool.__table__])
    with SessionLocal() as db:
        db.execute(insert(ServingPool).values(id=1, phase="ready", active_run=DEFAULT_RUN, ready_replicas=0)
                   .on_conflict_do_nothing(index_elements=["id"]))
        db.commit()
    if (SA / "token").exists():
        threading.Thread(target=worker, name="serving-activation", daemon=True).start()
