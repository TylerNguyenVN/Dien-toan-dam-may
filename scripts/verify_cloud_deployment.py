"""
Live Cloud Acceptance & Security Verification Script for Project 09.
Runs Security RBAC checks, Test 1 (Exact Agreement), Test 2 (10 Concurrent Readers),
Test 3 (Idempotent Retry), and Failure Drill + Recovery against a deployed HTTPS URL.
"""

import argparse
import concurrent.futures
import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx


def wait_for_job(client: httpx.Client, base_url: str, job_id: str, timeout_sec: int = 120) -> dict:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        res = client.get(f"{base_url}/api/v1/jobs/{job_id}")
        res.raise_for_status()
        data = res.json()
        if data["status"] in ("COMPLETED", "FAILED"):
            return data
        time.sleep(1.0)
    raise TimeoutError(f"Job {job_id} did not finish within {timeout_sec}s")


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify live Azure deployment for Project 09")
    parser.add_argument("--base-url", required=True, help="Deployed HTTPS URL, e.g. https://ca-csvlab09-api....")
    parser.add_argument("--owner-token", default="owner-token-2026")
    parser.add_argument("--analyst-token", default="analyst-token-2026")
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--duration-sec", type=int, default=20)
    parser.add_argument("--output", default="evidence_cloud.json")
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    evidence: dict = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "base_url": base_url,
        "load_test_config": {
            "concurrency": args.concurrency,
            "duration_sec": args.duration_sec,
            "warmup_requests": 5,
            "dataset": "data/benchmark_100k.csv",
        },
    }

    csv_100k = Path("data/benchmark_100k.csv")
    metrics_100k = Path("data/benchmark_100k_metrics.json")
    ref_csv = Path("data/reference_dataset.csv")
    if not csv_100k.exists() or not metrics_100k.exists() or not ref_csv.exists():
        raise FileNotFoundError("Missing data/benchmark_100k.csv, data/benchmark_100k_metrics.json, or data/reference_dataset.csv")

    expected = json.loads(metrics_100k.read_text(encoding="utf-8"))

    with httpx.Client(timeout=60.0) as client:
        # 0. Health check
        health_res = client.get(f"{base_url}/health")
        health_res.raise_for_status()
        evidence["health"] = health_res.json()
        print("[PASS] Health check:", evidence["health"])

        # 1. Direct Security RBAC checks
        ref_bytes = ref_csv.read_bytes()
        r_no_auth = client.post(
            f"{base_url}/api/v1/datasets/upload",
            files={"file": ("reference_dataset.csv", ref_bytes, "text/csv")},
        )
        assert r_no_auth.status_code == 401, f"Expected 401, got {r_no_auth.status_code}"

        r_bad_auth = client.post(
            f"{base_url}/api/v1/datasets/upload",
            headers={"Authorization": "Bearer invalid-token-xyz"},
            files={"file": ("reference_dataset.csv", ref_bytes, "text/csv")},
        )
        assert r_bad_auth.status_code == 401, f"Expected 401, got {r_bad_auth.status_code}"

        r_analyst = client.post(
            f"{base_url}/api/v1/datasets/upload",
            headers={"Authorization": f"Bearer {args.analyst_token}"},
            files={"file": ("reference_dataset.csv", ref_bytes, "text/csv")},
        )
        assert r_analyst.status_code == 403, f"Expected 403, got {r_analyst.status_code}"

        evidence["security_rbac"] = {
            "missing_token_status": r_no_auth.status_code,
            "invalid_token_status": r_bad_auth.status_code,
            "analyst_upload_status": r_analyst.status_code,
        }
        print("[PASS] Direct API RBAC checks (401 / 401 / 403)")

        # 2. Test 1 — Exact Agreement (100,000 rows)
        csv_bytes = csv_100k.read_bytes()
        up_res = client.post(
            f"{base_url}/api/v1/datasets/upload",
            headers={"Authorization": f"Bearer {args.owner_token}"},
            files={"file": ("benchmark_100k.csv", csv_bytes, "text/csv")},
            data={"name": "Cloud Benchmark 100k"},
        )
        assert up_res.status_code == 202, f"Expected 202, got {up_res.status_code}: {up_res.text}"
        up_data = up_res.json()
        dataset_id = up_data["dataset_id"]
        job_id = up_data["job_id"]

        job_done = wait_for_job(client, base_url, job_id)
        assert job_done["status"] == "COMPLETED", f"Job failed: {job_done}"

        dash_res = client.get(f"{base_url}/api/v1/datasets/{dataset_id}/dashboard")
        dash_res.raise_for_status()
        dash = dash_res.json()

        assert dash["accepted_total"] == expected["validation_summary"]["accepted_rows"]
        assert dash["quarantined_total"] == expected["validation_summary"]["quarantined_rows"]
        assert dash["grand_total_amount_minor"] == expected["aggregate_results"]["grand_total_amount_minor"]
        for cat, exp_cat in expected["aggregate_results"]["categories"].items():
            assert dash["categories"][cat]["count"] == exp_cat["count"]
            assert dash["categories"][cat]["total_amount_minor"] == exp_cat["total_amount_minor"]

        evidence["test_1_exact_agreement"] = {
            "dataset_id": dataset_id,
            "job_id": job_id,
            "version_number": dash["version_number"],
            "accepted_total": dash["accepted_total"],
            "quarantined_total": dash["quarantined_total"],
            "grand_total_amount_minor": dash["grand_total_amount_minor"],
            "rows_per_second": job_done["rows_per_second"],
        }
        print(f"[PASS] Test 1 Exact Agreement: total={dash['grand_total_amount_minor']} ({job_done['rows_per_second']} rows/s)")

        # 3. Test 2 — 100k ingestion while 10 concurrent users read the dashboard
        for _ in range(5):
            client.get(f"{base_url}/api/v1/datasets/{dataset_id}/dashboard").raise_for_status()

        up2 = client.post(
            f"{base_url}/api/v1/datasets/upload",
            headers={"Authorization": f"Bearer {args.owner_token}"},
            files={"file": ("benchmark_100k.csv", csv_bytes, "text/csv")},
            data={"name": "Cloud Benchmark 100k"},
        )
        assert up2.status_code == 202
        job2_id = up2.json()["job_id"]

        stop_at = time.time() + args.duration_sec
        latencies: list[float] = []
        errors = 0

        def reader_loop() -> tuple[list[float], int]:
            local_lats: list[float] = []
            local_errs = 0
            with httpx.Client(timeout=15.0) as rc:
                while time.time() < stop_at:
                    t0 = time.perf_counter()
                    try:
                        r = rc.get(f"{base_url}/api/v1/datasets/{dataset_id}/dashboard")
                        if r.status_code != 200:
                            local_errs += 1
                    except Exception:
                        local_errs += 1
                    local_lats.append((time.perf_counter() - t0) * 1000.0)
                    time.sleep(0.05)
            return local_lats, local_errs

        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futs = [pool.submit(reader_loop) for _ in range(args.concurrency)]
            for f in concurrent.futures.as_completed(futs):
                ls, es = f.result()
                latencies.extend(ls)
                errors += es

        job2_done = wait_for_job(client, base_url, job2_id)
        assert job2_done["status"] == "COMPLETED"
        latencies.sort()
        p95_idx = min(int(len(latencies) * 0.95), len(latencies) - 1)
        evidence["test_2_concurrency"] = {
            "total_requests": len(latencies),
            "errors": errors,
            "error_rate": round(errors / max(len(latencies), 1), 4),
            "median_ms": round(statistics.median(latencies), 2),
            "p95_ms": round(latencies[p95_idx], 2),
        }
        print(f"[PASS] Test 2 Concurrency: reqs={len(latencies)}, p95={evidence['test_2_concurrency']['p95_ms']} ms, err_rate={evidence['test_2_concurrency']['error_rate']}")

        # 4. Test 3 — Retry completed job -> idempotent no-op
        retry_done = client.post(
            f"{base_url}/api/v1/jobs/{job2_id}/retry",
            headers={"Authorization": f"Bearer {args.owner_token}"},
        )
        assert retry_done.status_code == 200
        assert "idempotent" in retry_done.json()["message"].lower()
        dash_after_retry = client.get(f"{base_url}/api/v1/datasets/{dataset_id}/dashboard").json()
        assert dash_after_retry["grand_total_amount_minor"] == dash["grand_total_amount_minor"]
        evidence["test_3_idempotency"] = {
            "retry_status_code": retry_done.status_code,
            "retry_response": retry_done.json(),
        }
        print("[PASS] Test 3 Idempotent Retry verified")

        # 5. Failure Drill + Recovery
        drill_up = client.post(
            f"{base_url}/api/v1/datasets/upload",
            headers={"Authorization": f"Bearer {args.owner_token}"},
            files={"file": ("benchmark_100k.csv", csv_bytes, "text/csv")},
            data={"name": "Cloud Benchmark 100k", "fail_at_row": "30000"},
        )
        assert drill_up.status_code == 202
        drill_job_id = drill_up.json()["job_id"]
        drill_done = wait_for_job(client, base_url, drill_job_id, timeout_sec=180)
        assert drill_done["status"] == "FAILED", f"Expected FAILED during drill, got {drill_done}"

        # Dashboard must remain 200 OK with last complete published snapshot
        dash_during_fail = client.get(f"{base_url}/api/v1/datasets/{dataset_id}/dashboard")
        assert dash_during_fail.status_code == 200
        assert dash_during_fail.json()["grand_total_amount_minor"] == dash["grand_total_amount_minor"]

        # Recover failed job into a new version
        recover_res = client.post(
            f"{base_url}/api/v1/jobs/{drill_job_id}/retry",
            headers={"Authorization": f"Bearer {args.owner_token}"},
        )
        assert recover_res.status_code == 202
        recovered_job = wait_for_job(client, base_url, drill_job_id)
        assert recovered_job["status"] == "COMPLETED"

        dash_recovered = client.get(f"{base_url}/api/v1/datasets/{dataset_id}/dashboard").json()
        assert dash_recovered["version_number"] > dash_during_fail.json()["version_number"]
        assert dash_recovered["grand_total_amount_minor"] == dash["grand_total_amount_minor"]

        evidence["failure_drill_and_recovery"] = {
            "failed_job_id": drill_job_id,
            "failed_error": drill_done.get("error_message"),
            "dashboard_version_during_failure": dash_during_fail.json()["version_number"],
            "recovered_dashboard_version": dash_recovered["version_number"],
        }
        print("[PASS] Failure Drill + Zero-Downtime Recovery verified")

    out_path = Path(args.output)
    out_path.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(f"Saved cloud verification evidence to {out_path}")


if __name__ == "__main__":
    main()
