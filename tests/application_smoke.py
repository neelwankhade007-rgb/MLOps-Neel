"""Live application smoke checks using a disposable account and named records."""
import argparse
import json
from pathlib import Path
import secrets
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def exercise(base, output, edge):
    from playwright.sync_api import sync_playwright

    prefix = "/api/v1"
    name = "qa_" + secrets.token_hex(5)
    password = secrets.token_urlsafe(24)
    headers = {}
    evidence = {}
    cleanup = []
    original = None

    def api(path, expect=200, method="GET", value=None, content="application/json"):
        if isinstance(value, dict):
            value = (urlencode(value) if content.endswith("urlencoded") else json.dumps(value)).encode()
        request = Request(base + prefix + path, value, headers | {"Content-Type": content}, method=method)
        try:
            with urlopen(request, timeout=150) as response:
                status, payload = response.status, json.load(response)
        except HTTPError as exc:
            status = exc.code
            assert status == expect, f"{method} {path}: expected {expect}, got {status}"
            payload = json.load(exc)
        assert status == expect, f"{method} {path}: expected {expect}, got {status}"
        return payload

    def upload(filename, body, expect=200):
        boundary = "nexusqa" + secrets.token_hex(8)
        data = bytearray()
        for field in ("name", "description"):
            data.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{name}\r\n'.encode())
        data.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: text/csv\r\n\r\n'.encode())
        data.extend(body)
        data.extend(f'\r\n--{boundary}--\r\n'.encode())
        return api("/datasets", expect, "POST", bytes(data), f"multipart/form-data; boundary={boundary}")

    try:
        deadline = time.monotonic() + 45
        while True:
            try:
                assert api("/health")["status"] == "healthy"
                break
            except (OSError, AssertionError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(2)
        api("/datasets", 401)
        api("/auth/register", method="POST", value={"username": name, "password": password})
        api("/auth/register", 400, "POST", {"username": name, "password": password})
        api("/auth/login", 400, "POST", {"username": name, "password": "incorrect"},
            "application/x-www-form-urlencoded")
        token = api("/auth/login", method="POST", value={"username": name, "password": password},
                    content="application/x-www-form-urlencoded")["access_token"]
        headers["Authorization"] = "Bearer " + token
        assert api("/auth/refresh", method="POST")["access_token"]
        evidence["authentication"] = "pass"
        upload("invalid.txt", b"not CSV", 400)
        csv = ("number,group,label\n" + "".join(f"{i},{'x' if i%2 else 'y'},{i%2}\n" for i in range(80))).encode()
        dataset = upload("sample.csv", csv)["dataset"]
        cleanup.append(f"/datasets/{dataset['id']}")
        assert any(d["id"] == dataset["id"] for d in api("/datasets"))
        evidence["dataset"] = "pass"
        experiment = api("/training/jobs", method="POST", value={"dataset_id": dataset["id"],
                         "algorithm": "Logistic Regression", "target_column": "label"})["experiment"]
        cleanup.append(f"/experiments/{experiment['id']}")
        assert experiment["status"] == "completed" and experiment["run_id"]
        assert any(e["id"] == experiment["id"] for e in api("/experiments"))
        api("/models", 404, "POST", {"experiment_id": 2147483647, "name": name + "-missing"})
        model = api("/models", method="POST", value={"experiment_id": experiment["id"], "name": name})["model"]
        cleanup.append(f"/models/{model['id']}")
        new_deploy = api(f"/models/{model['id']}/deploy", method="POST",
                         value={"name": name + "-new", "model_id": model["id"]})["deployment"]
        cleanup.append(f"/deployments/{new_deploy['id']}")
        assert api(f"/deployments/{name}-new/schema")["features"]
        api(f"/predict/{name}-new", 400, "POST", {"features": {"number": 3}})
        evidence["train_registry_deploy"] = "pass; freshly trained run is rejected by the pinned serving pool"

        models = [m for m in api("/models") if m["name"] == "titanic-survival-rf"]
        assert len(models) == 1, "Pinned serving model must be uniquely registered for smoke inference"
        pinned = api(f"/models/{models[0]['id']}/deploy", method="POST",
                     value={"name": name + "-pinned", "model_id": models[0]["id"]})["deployment"]
        cleanup.append(f"/deployments/{pinned['id']}")
        prediction = f"/predict/{name}-pinned"
        api(prediction, 422, "POST", {"features": {}})
        corpus = json.loads(Path("benchmarks/k6/corpus.json").read_text())
        route = "/inference-monitoring/routing-strategy"
        original = api(route)["strategy"]
        distribution = {}
        for policy in ("native", "round_robin", "weighted_round_robin", "adaptive"):
            assert api(route, method="PUT", value={"strategy": policy})["strategy"] == policy
            replicas = []
            for features in corpus[:3]:
                row = api(prediction, method="POST", value={"features": features})
                assert row["prediction"] and row["request_id"] and row["replica_id"]
                assert (row["gateway_meta"] is None if policy == "native" else
                        row["gateway_meta"]["routing_strategy"] == policy)
                replicas.append(row["replica_id"])
            distribution[policy] = replicas
        telemetry = api("/inference-monitoring/telemetry")
        assert "gateway_score" in json.dumps(telemetry), "Adaptive telemetry omitted score field"
        assert any(r.get("gateway_score") is not None for r in telemetry.get("replicas", []))
        evidence["predictions"] = distribution

        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=edge, headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "/login")
            page.get_by_placeholder("Enter username").fill(name)
            page.locator('input[type="password"]').fill(password)
            page.locator('button[type="submit"]').click()
            page.wait_for_url(base + "/")
            for path in ("/", "/datasets", "/training", "/registry", "/predict", "/inference-monitoring"):
                page.goto(base + path)
                page.locator("main").wait_for()
            with page.expect_response(lambda r: "/inference-monitoring/telemetry" in r.url and r.ok, timeout=20000):
                page.reload()
            with page.expect_response(lambda r: "/inference-monitoring/telemetry" in r.url and r.ok, timeout=12000):
                pass
            page.screenshot(path=str(output / "monitoring.png"))
            page.goto(base + "/experimental-results")
            page.get_by_role("button", name="Load validated Minikube results").click()
            page.get_by_role("table").wait_for()
            assert page.locator("tbody tr").count() == 12
            page.get_by_label("Adaptive policy").select_option("Observed")
            assert page.locator("tbody tr").count() == 4
            page.screenshot(path=str(output / "experimental-results.png"))
            page.get_by_label("Import results JSON").set_input_files(
                {"name": "invalid.json", "mimeType": "application/json", "buffer": b"{}"})
            page.get_by_role("alert").wait_for()
            bundle = {"version": 1, "runs": [{"environment": "AWS import fixture", "policy": "Observed",
                      "workload": "Schema verification", "scenario": "steady", "rate": 5,
                      "repeat": 1, "strategy": "adaptive", "metrics": [None] * 14}]}
            page.get_by_label("Import results JSON").set_input_files(
                {"name": "import-contract.json", "mimeType": "application/json",
                 "buffer": json.dumps(bundle).encode()})
            page.get_by_role("cell", name="AWS import fixture").wait_for()
            assert page.locator("tbody tr").count() == 1
            page.get_by_role("button", name="Logout").first.click()
            page.get_by_placeholder("Enter username").wait_for()
            page.goto(base + "/experimental-results")
            page.get_by_placeholder("Enter username").wait_for()
            assert not page.get_by_role("heading", name="Experimental results").count()
            assert not errors, errors
            browser.close()
        evidence["browser"] = "pass"
    finally:
        failures = []
        if original:
            try:
                api("/inference-monitoring/routing-strategy", method="PUT", value={"strategy": original})
            except (AssertionError, OSError) as exc:
                failures.append(str(exc))
        for target in reversed(cleanup):
            try:
                api(target, method="DELETE")
            except (AssertionError, OSError) as exc:
                failures.append(str(exc))
        evidence["cleanup_errors"] = failures
        (output / "smoke.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        assert not failures, failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--edge", default="C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    exercise(args.base, args.output, args.edge)
