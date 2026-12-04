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
    monkeypatch.setattr(
        sys,
        "argv",
        ["yubi-market-maker", "--events", "30", "--seed", "42", "--scenario", "regime_change", "--output", str(output_path)],
    )
    main()
    run = json.loads(output_path.read_text(encoding="utf-8"))
    rows = run["timeseries"]
    assert run["trace_schema_version"] == 1
    assert run["trace"]["kind"] == "synthetic_simulation"
    assert len(rows) == run["events"] + 1
    assert rows[0]["mid_price"] is not None and rows[0]["microprice"] is not None
    assert rows[0]["fair_value"] is not None
    assert "target_bid_price" in rows[0] and "target_ask_price" in rows[0]
    assert "inventory" in rows[0] and "cash" in rows[0] and "drawdown_fraction" in rows[0]
    assert len(run["executions"]) == run["fills"]
    assert len(run["markouts"]) == run["matured_markout_count"]
    assert Decimal(rows[-1]["net_pnl"]) == Decimal(run["net_pnl_after_fees"])

    server = create_dashboard_server(output_path, port=0, auth_database_path=auth_database)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    try:
        status, auth = _request(opener, f"{base_url}/api/auth/status")
        assert status == 200 and auth["setup_required"] is True
        assert auth["database_path"] == str(auth_database.resolve())
        status, _ = _request(opener, f"{base_url}/api/run")
        assert status == 401

        with opener.open(base_url) as response:
            html = response.read().decode("utf-8")
        for marker in ("Overview", "Executions &amp; risk", "Run report", "Local CAPTCHA", "database-address"):
            assert marker in html
        assert html.count('class="page"') == 3
        assert "fetch(path" in html and "renderChart(\"price-card\"" in html

        captcha_id, answer = _captcha(opener, base_url)
        status, account = _request(
            opener,
            f"{base_url}/api/auth/setup",
            method="POST",
            payload={"username": "sagar", "password": "local-dashboard-example-passphrase", "confirm_password": "local-dashboard-example-passphrase", "captcha_id": captcha_id, "captcha_answer": answer},
        )
        assert status == 200 and account["authenticated"] is True
        status, served = _request(opener, f"{base_url}/api/run")
        assert status == 200
        assert served["timeseries"] == rows
        assert len(served["executions"]) == run["fills"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)