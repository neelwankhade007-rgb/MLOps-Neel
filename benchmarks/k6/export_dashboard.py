"""Export validated matched benchmark records for the browser, without raw logs or identifiers."""
import argparse
import json
from pathlib import Path

from export_evaluation import load_blocks, measurements


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--policy", required=True)
    parser.add_argument("--workload", required=True)
    args = parser.parse_args()
    blocks, _ = load_blocks(args.archive / "raw")
    runs = []
    for groups in blocks.values():
        for row in measurements(groups):
            runs.append({
                "environment": args.environment, "policy": args.policy, "workload": args.workload,
                "rate": row["offered_rps"], "repeat": int(row["block"].rsplit("/", 1)[1]),
                "scenario": "steady capacity", "strategy": row["strategy"],
                "metrics": [row.get(k) for k in (
                    "p50_ms", "p95_ms", "p99_ms", "successful_rps", "error_pct", "inference_cpu_pct",
                    "inference_memory_mb", "gateway_cpu_pct", "replica_1_pct", "replica_2_pct",
                    "replica_3_pct", "processing_ms", "cache_ms", "score_ms",
                )],
            })
    if not runs:
        parser.error("No complete qualified blocks")
    args.output.write_text(json.dumps({"version": 1, "runs": runs}, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
