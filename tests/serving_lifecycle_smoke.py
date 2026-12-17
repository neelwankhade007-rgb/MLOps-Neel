"""Opt-in live model activation test. Creates and removes only its own QA records."""
from concurrent.futures import ThreadPoolExecutor
import argparse
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks/k6"))
from run import read_credentials

BASE = "http://127.0.0.1:8080/api/v1"
CREDENTIALS = Path("D:/DevTools/Nexus")
OUT = Path("benchmarks/reports/model-serving-readiness")


def api(path, token=None, *, code=200, method="GET", data=None, extra=None, mime="application/json"):
    headers = {"Content-Type": mime} | (extra or {})
    if token:
        headers["Authorization"] = "Bearer " + token
    if isinstance(data, dict):
        data = (urlencode(data) if mime.endswith("urlencoded") else json.dumps(data)).encode()
    try:
        response = urlopen(Request(BASE + path, data, headers, method=method), timeout=120)
    except HTTPError as exc:
        response = exc
    with response:
        if code is not None:
            assert response.status == code, f"{method} {path}: expected {code}, got {response.status}"
        return response.status, json.load(response)


def login(username, password):
    return api("/auth/login", method="POST", data={"username": username, "password": password},
               mime="application/x-www-form-urlencoded")[1]["access_token"]


def backend_check(code):
    subprocess.run(["kubectl", "-n", "mlops", "exec", "-i", "deploy/backend", "-c", "backend",
                    "--", "python", "-"], input=code, text=True, check=True, capture_output=True)


def change_qa_run(experiment_id, expected, replacement):
    # Exercise a genuine missing-artifact rollout using only the isolated QA experiment.
    backend_check(f"""
from models import SessionLocal, Experiment
with SessionLocal() as db:
    row = db.get(Experiment, {int(experiment_id)})
    assert row and row.name.startswith("serving_qa_") and row.run_id == {expected!r}
    row.run_id = {replacement!r}
    db.commit()
""")


def delete_qa_login(username):
    backend_check(f"""
from models import Dataset, Deployment, Experiment, RegisteredModel, SessionLocal, User
with SessionLocal() as db:
    user = db.query(User).filter_by(username={username!r}).one()
    assert user.username.startswith("serving_qa_") and user.username.endswith("_other")
    assert not any(db.query(model).filter_by(user_id=user.id).first()
                   for model in (Dataset, Deployment, Experiment, RegisteredModel))
    db.delete(user)
    db.commit()
""")


def exercise():
    username, password = read_credentials(CREDENTIALS / "neelwa410-credentials.dpapi.json")
    _, key = read_credentials(CREDENTIALS / "serving-operator.dpapi.json")
    token = login(username, password)
    operator = {"X-Serving-Operator-Key": key}
    name = "serving_qa_" + secrets.token_hex(5)
    pool = api("/serving-pool", token)[1]
    original_run = pool["active_run"]
    assert pool["ready_replicas"] == 3 and pool["phase"] in ("ready", "rolled_back")
    choices = api("/deployments", token)[1]
    original = next(row for row in choices if row["run_id"] == original_run and row["can_activate"])
    routing = "/inference-monitoring/routing-strategy"
    original_route = api(routing, token)[1]["strategy"]
    restore = f"/deployments/{original['id']}/activate"
    previous_corpus = json.loads(Path("benchmarks/k6/corpus.json").read_text())
    evidence = {"initial_run": original_run, "initial_routing": original_route}
    cleanup = []
    changed = None
    qa_login = None

    def wait_for(run, phase="ready"):
        deadline = time.monotonic() + 245
        samples = []
        while time.monotonic() < deadline:
            status = api("/serving-pool", token)[1]
            step = [status["phase"], status["ready_replicas"]]
            if not samples or step != samples[-1]:
                samples.append(step)
            if status["phase"] == phase and status["active_run"] == run and status["ready_replicas"] == 3:
                return samples
            if status["phase"] == "unavailable":
                raise AssertionError("Pool unavailable after rollback")
            time.sleep(2)
        raise AssertionError(f"Pool did not reach {phase} for expected run")

    try:
        boundary = "servingqa"
        csv = "number,group,label\n" + "".join(f"{i},{'x' if i%2 else 'y'},{i%2}\n" for i in range(80))
        body = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{name}\r\n'
                       for field in ("name", "description"))
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="qa.csv"\r\n'
                 f'Content-Type: text/csv\r\n\r\n{csv}\r\n--{boundary}--\r\n')
        dataset = api("/datasets", token, method="POST", data=body.encode(),
                      mime=f"multipart/form-data; boundary={boundary}")[1]["dataset"]
        cleanup.append(f"/datasets/{dataset['id']}")
        exp = api("/training/jobs", token, method="POST", data={"dataset_id": dataset["id"],
                  "algorithm": "Logistic Regression", "target_column": "label"})[1]["experiment"]
        cleanup.append(f"/experiments/{exp['id']}")
        assert exp["status"] == "completed" and exp["run_id"]
        evidence["trained_run"] = exp["run_id"]
        print("Fresh model trained and serialized", flush=True)
        model = api("/models", token, method="POST", data={"experiment_id": exp["id"], "name": name})[1]["model"]
        cleanup.append(f"/models/{model['id']}")
        deployment = api(f"/models/{model['id']}/deploy", token, method="POST",
                         data={"name": name, "model_id": model["id"]})[1]["deployment"]
        cleanup.append(f"/deployments/{deployment['id']}")
        path = f"/deployments/{deployment['id']}/activate"
        predict = f"/predict/{name}"
        assert deployment["status"] == "pending"
        assert len(api("/deployments?limit=1", token)[1]) == 1
        api(predict, token, code=400, method="POST", data={"features": {"number": 3, "group": "x"}})
        api(path, token, code=403, method="POST")
        api("/deployments/2147483647/activate", token, code=404, method="POST", extra=operator)
        other, other_password = name + "_other", secrets.token_urlsafe(24)
        api("/auth/register", method="POST", data={"username": other, "password": other_password})
        qa_login = other
        api(path, login(other, other_password), code=403, method="POST", extra=operator)

        def attempt():
            return api(path, token, code=None, method="POST", extra=operator)[0]

        with ThreadPoolExecutor(max_workers=2) as worker:
            evidence["concurrent_activation_statuses"] = sorted(worker.map(lambda _: attempt(), range(2)))
        assert evidence["concurrent_activation_statuses"] == [202, 409]
        api(predict, token, code=503, method="POST", data={"features": {"number": 3, "group": "x"}})
        api("/inference-monitoring/test-traffic", token, code=503, method="POST", data={"count": 1})
        evidence["prediction_during_transition"] = 503
        evidence["activation_progress"] = wait_for(exp["run_id"])
        deploy_status = {d["id"]: d["status"] for d in api("/deployments", token)[1]}
        assert deploy_status[deployment["id"]] == "active" and deploy_status[original["id"]] == "pending"
        api(f"/experiments/{exp['id']}", token, code=409, method="DELETE")
        evidence["authorization"] = {"missing_key": 403, "unowned_deployment": 403, "unknown_deployment": 404}
        print("New run verified on all three replicas", flush=True)
        evidence["predictions"] = {}
        for policy in ("native", "round_robin", "weighted_round_robin", "adaptive"):
            api(routing, token, method="PUT", data={"strategy": policy})
            samples = [api(predict, token, method="POST", data={"features": {"number": i, "group": "x"}})[1]
                       for i in range(2, 5)]
            assert all(r["model_run_id"] == exp["run_id"] and r["replica_id"] and r["request_id"]
                       and r["prediction"] in ("0", "1") for r in samples)
            assert all((r["gateway_meta"] is None if policy == "native"
                        else r["gateway_meta"]["routing_strategy"] == policy) for r in samples)
            evidence["predictions"][policy] = [r["replica_id"] for r in samples]
        telemetry = api("/inference-monitoring/telemetry", token)[1]
        assert telemetry["summary"]["model_run_id"] == exp["run_id"]
        assert telemetry["summary"]["healthy_replicas"] == 3
        assert {replica["model_run_id"] for replica in telemetry["replicas"]} == {exp["run_id"]}
        api("/inference-monitoring/test-traffic", token, code=422, method="POST", data={"count": 1})
        evidence["dashboard_telemetry"] = {
            "model_run_id": telemetry["summary"]["model_run_id"],
            "healthy_replicas": telemetry["summary"]["healthy_replicas"],
        }

        api(restore, token, code=202, method="POST", extra=operator)
        evidence["reactivation_progress"] = wait_for(original_run)
        print("Benchmark model reactivated; exercising automatic rollback", flush=True)
        # A second activation tests actual rollback rather than an API validation rejection.
        missing = secrets.token_hex(16)
        change_qa_run(exp["id"], exp["run_id"], missing)
        changed = (exp["id"], missing, exp["run_id"])
        api(path, token, code=202, method="POST", extra=operator)
        evidence["rollback_progress"] = wait_for(original_run, "rolled_back")
        change_qa_run(*changed)
        changed = None
        result = api(f"/predict/{original['name']}", token, method="POST",
                     data={"features": previous_corpus[0]})[1]
        assert result["model_run_id"] == original_run
        evidence["restored_benchmark_prediction"] = True
        evidence["final_serving_pool"] = api("/serving-pool", token)[1]
        assert api("/health")[1]["active_deployments"] >= 1

        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=edge)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "/login")
            page.get_by_placeholder("Enter username").fill(username)
            page.locator('input[type="password"]').fill(password)
            page.locator('button[type="submit"]').click()
            page.wait_for_url(base + "/")
            page.goto(base + "/registry")
            panel = page.get_by_role("region", name="Shared serving pool")
            panel.get_by_text("3/3 replicas ready", exact=False).wait_for()
            panel.get_by_role("button", name="Activate model").wait_for()
            panel.screenshot(path=str(OUT / "serving-pool.png"))
            assert panel.get_by_text(original_run, exact=True).is_visible()
            panel.get_by_label("Owned deployment").select_option(str(original["id"]))
            panel.get_by_label("Operator key").fill("invalid-test-key")
            panel.get_by_role("button", name="Activate model").click()
            panel.get_by_role("alert").get_by_text("Serving operator authorization required").wait_for()
            assert panel.get_by_label("Operator key").input_value() == ""
            panel.get_by_label("Operator key").fill(key)
            with page.expect_response(lambda response: response.url.endswith(restore)) as submitted:
                panel.get_by_role("button", name="Activate model").click()
            assert submitted.value.status == 202
            evidence["browser_activation_progress"] = wait_for(original_run)
            panel.get_by_text("3/3 replicas ready", exact=False).wait_for()
            assert panel.get_by_label("Operator key").input_value() == ""
            assert not errors, errors
            browser.close()
        evidence["browser"] = "pass"
    finally:
        try:
            current = api("/serving-pool", token)[1]
            if current["phase"] in ("queued", "activating", "rolling_back"):
                deadline = time.monotonic() + 245
                while current["phase"] in ("queued", "activating", "rolling_back") and time.monotonic() < deadline:
                    time.sleep(2)
                    current = api("/serving-pool", token)[1]
            if current["active_run"] != original_run or current["phase"] == "unavailable":
                api(restore, token, code=202, method="POST", extra=operator)
                wait_for(original_run)
            if changed:
                change_qa_run(*changed)
            api(routing, token, method="PUT", data={"strategy": original_route})
            evidence["restored_routing"] = api(routing, token)[1]["strategy"]
            assert evidence["restored_routing"] == original_route
            for target in reversed(cleanup):
                api(target, token, method="DELETE")
            if qa_login:
                delete_qa_login(qa_login)
            evidence["cleanup"] = "passed"
        finally:
            (OUT / "validation.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--credentials-dir", type=Path, default=CREDENTIALS)
    parser.add_argument("--output", type=Path, default=OUT)
    parser.add_argument("--edge", default="C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    args = parser.parse_args()
    base, edge = args.base.rstrip("/"), args.edge
    BASE, CREDENTIALS, OUT = base + "/api/v1", args.credentials_dir, args.output
    OUT.mkdir(parents=True, exist_ok=True)
    exercise()
