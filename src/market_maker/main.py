"""Command-line entry point for the local sample and benchmark workflows."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from market_maker.backtesting.evaluator import run_one, strategy_variants, write_evaluation
from market_maker.backtesting.scenarios import ScenarioKind
from market_maker.analytics.dashboard import (
    DEFAULT_AUTH_DATABASE,
    DEFAULT_BENCHMARK_REPORT,
    issue_reset_code,
    serve_dashboard,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261204)
    parser.add_argument("--events", type=int, default=200)
    parser.add_argument(
        "--scenario",
        choices=[item.value for item in ScenarioKind],
        default=ScenarioKind.REGIME_CHANGE.value,
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--benchmark", action="store_true")
    mode.add_argument("--reset-code", metavar="USERNAME",
                      help="issue a one-time dashboard password reset code for this account")
    mode.add_argument(
        "--dashboard",
        action="store_true",
        help="run a fresh simulation, save its trace, then serve the local dashboard",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="dashboard loopback address (public interfaces are rejected)",
    )
    parser.add_argument("--port", type=int, default=8765, help="dashboard port")
    parser.add_argument("--benchmark-report", type=Path, default=DEFAULT_BENCHMARK_REPORT,
                        help="evaluation JSON shown in the dashboard")
    parser.add_argument(
        "--auth-db",
        type=Path,
        default=DEFAULT_AUTH_DATABASE,
        help="SQLite file for local dashboard accounts",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
    )
    args = parser.parse_args()
    if args.reset_code is not None:
        try:
            code = issue_reset_code(args.auth_db, args.reset_code)
        except ValueError as exc:
            parser.error(str(exc))
        print(f"One-time reset code (valid for 15 minutes): {code}")
        return
    if args.events < 10:
        parser.error("--events must be at least 10")
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")

    if args.benchmark:
        output_path = args.output or DEFAULT_BENCHMARK_REPORT
        report = write_evaluation(output_path, event_count=args.events)
        print(
            json.dumps(
                {
                    "report_path": str(output_path),
                    "run_count": report["run_count"],
                    "environment_python": report["environment_python"],
                    "summary": report["summary"],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return

    strategy, toxicity = strategy_variants()["complete_toxicity_aware"]
    result = run_one(
        phase="sample",
        seed=args.seed,
        kind=ScenarioKind(args.scenario),
        event_count=args.events,
        variant_name="complete_toxicity_aware",
        strategy_config=strategy,
        toxicity_config=toxicity,
        include_timeseries=True,
    )
    output_path = args.output or (
        Path("data/dashboard_run.json") if args.dashboard else Path("tests/results/sample_run.json")
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    summary = {key: value for key, value in result.items() if key not in {"timeseries", "executions", "markouts"}}
    print(json.dumps(summary, indent=2, sort_keys=True))
    print(f"Simulation output: {output_path}")
    if args.dashboard:
        serve_dashboard(
            output_path,
            host=args.host,
            port=args.port,
            auth_database_path=args.auth_db,
            benchmark_path=args.benchmark_report,
        )


if __name__ == "__main__":
    main()
