from __future__ import annotations

from decimal import Decimal
from http.cookiejar import CookieJar
import json
from pathlib import Path
import re
import sys
from threading import Thread
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

from market_maker.analytics.dashboard import create_dashboard_server
from market_maker.backtesting.evaluator import write_evaluation
from market_maker.main import main


def _request(opener, url: str, *, method: str = "GET", payload: dict | None = None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with opener.open(request) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        return error.code, json.loads(error.read())


def _captcha(opener, base_url: str) -> tuple[str, str]:
    _, challenge = _request(opener, f"{base_url}/api/auth/captcha")
    values = re.search(r"(\d+) \+ (\d+)\?", challenge["prompt"])
    assert values is not None
    return challenge["challenge_id"], str(int(values.group(1)) + int(values.group(2)))


def test_simulation_auth_and_three_page_dashboard_workflow(tmp_path: Path, monkeypatch) -> None:
    output_path = tmp_path / "sample_run.json"
    auth_database = tmp_path / "dashboard_users.sqlite3"
    benchmark_path = tmp_path / "evaluation.json"
    benchmark = write_evaluation(benchmark_path, event_count=10)
    monkeypatch.setattr(
        sys,
        "argv",
        ["yubi-market-maker", "--events", "30", "--seed", "42", "--scenario", "regime_change", "--output", str(output_path)],
    )
    main()
    run = json.loads(output_path.read_text(encoding="utf-8"))
    rows = run["timeseries"]
    assert run["trace_schema_version"] == 2
    assert run["trace"]["kind"] == "synthetic_simulation"
    assert len(rows) == run["events"] + 1
    assert rows[0]["mid_price"] is not None and rows[0]["microprice"] is not None
    assert rows[0]["fair_value"] is not None
    assert "target_bid_price" in rows[0] and "target_ask_price" in rows[0]
    assert "inventory" in rows[0] and "cash" in rows[0] and "drawdown_fraction" in rows[0]
    assert len(run["executions"]) == run["fills"]
    assert len(run["markouts"]) == run["matured_markout_count"]
    assert Decimal(rows[-1]["net_pnl"]) == Decimal(run["net_pnl_after_fees"])
    assert rows[0]["active_bid_price"] is None and rows[0]["active_ask_price"] is None
    venue_quote_events = sum(
        row["active_bid_price"] is not None or row["active_ask_price"] is not None
        for row in rows[:-1]
    )
    assert run["quote_uptime_fraction"] == round(venue_quote_events / run["events"], 8)
    assert run["p99_ack_latency_ms"] >= run["p95_ack_latency_ms"]

    server = create_dashboard_server(
        output_path, port=0, auth_database_path=auth_database, benchmark_path=benchmark_path
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    try:
        status, auth = _request(opener, f"{base_url}/api/auth/status")
        assert status == 200 and auth == {"setup_required": True}
        database_route = f"{base_url}/data/{auth_database.name}"
        assert _request(opener, database_route) == (404, {"error": "Not found"})
        status, _ = _request(opener, f"{base_url}/api/run")
        assert status == 401
        for endpoint in ("/api/replay/options", "/api/benchmark"):
            assert _request(opener, base_url + endpoint)[0] == 401
        replay = {"scenario": "regime_change", "variant": "complete_toxicity_aware", "seed": 42, "events": 30}
        assert _request(opener, f"{base_url}/api/replay", method="POST", payload=replay)[0] == 401

        with opener.open(base_url) as response:
            html = response.read().decode("utf-8")
        for marker in ("Market replay", "Executions &amp; risk", "Run report", "Local CAPTCHA", "benchmark-matrix"):
            assert marker in html
        assert html.count('class="page"') == 3
        for asset, content_type in (("dashboard.css", "text/css"), ("dashboard.js", "text/javascript"),
                                    ("charts.js", "text/javascript")):
            with opener.open(f"{base_url}/{asset}") as response:
                assert response.headers.get_content_type() == content_type
                content = response.read()
                assert content and str(auth_database).encode() not in content
                assert b"Account database (SQLite)" not in content

        captcha_id, answer = _captcha(opener, base_url)
        status, account = _request(
            opener,
            f"{base_url}/api/auth/setup",
            method="POST",
            payload={"username": "sagar", "password": "local-dashboard-example-passphrase", "confirm_password": "local-dashboard-example-passphrase", "captcha_id": captcha_id, "captcha_answer": answer},
        )
        assert status == 200 and account["authenticated"] is True
        assert _request(opener, f"{base_url}/api/auth/status") == (200, {"setup_required": False})
        assert _request(opener, database_route) == (404, {"error": "Not found"})
        status, served = _request(opener, f"{base_url}/api/run")
        assert status == 200
        assert served["timeseries"] == rows
        assert len(served["executions"]) == run["fills"]
        assert _request(opener, f"{base_url}/api/benchmark") == (200, benchmark)
        status, options = _request(opener, f"{base_url}/api/replay/options")
        assert status == 200 and "transport_faults" in options["scenarios"]
        assert "fixed_spread_baseline" in options["variants"]
        for invalid in ({"events": 1001}, {"events": True}, {"seed": 2**53}, {"scenario": "invalid"}, {"variant": []}):
            status, _ = _request(
                opener, f"{base_url}/api/replay", method="POST", payload={**replay, **invalid}
            )
            assert status == 400
        status, comparison = _request(opener, f"{base_url}/api/replay", method="POST", payload=replay)
        assert status == 200 and comparison["baseline"]["variant"] == "fixed_spread_baseline"
        assert comparison["run"]["timeseries"] == rows
        assert [row["mid_price"] for row in comparison["baseline"]["timeseries"]] == [
            row["mid_price"] for row in rows
        ]
        status, fixed = _request(opener, f"{base_url}/api/replay", method="POST",
                                 payload={**replay, "variant": "fixed_spread_baseline"})
        assert status == 200 and fixed["baseline"] is None
        assert fixed["run"] == comparison["baseline"]
        assert json.loads(output_path.read_text(encoding="utf-8")) == run
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
