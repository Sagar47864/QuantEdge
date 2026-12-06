from __future__ import annotations

from http.cookiejar import CookieJar
import json
from pathlib import Path
import re
import sqlite3
import sys
from threading import Thread
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

import pytest

from market_maker.analytics.dashboard import create_dashboard_server, issue_reset_code
from market_maker.main import main


def _request(opener, url: str, *, method: str = "GET", payload: dict | None = None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with opener.open(request) as response:
            return response.status, json.loads(response.read()), response.headers
    except HTTPError as error:
        return error.code, json.loads(error.read()), error.headers


def _captcha(opener, base_url: str) -> tuple[str, str]:
    _, challenge, _ = _request(opener, f"{base_url}/api/auth/captcha")
    numbers = re.search(r"(\d+) \+ (\d+)\?", challenge["prompt"])
    assert numbers is not None
    answer = str(int(numbers.group(1)) + int(numbers.group(2)))
    return challenge["challenge_id"], answer


def test_auth_gate_captcha_and_sqlite_account_lifecycle(tmp_path: Path) -> None:
    output_path = tmp_path / "run.json"
    output_path.write_text('{"timeseries":[]}\n', encoding="utf-8")
    database_path = tmp_path / "data" / "dashboard.sqlite3"
    server = create_dashboard_server(output_path, port=0, auth_database_path=database_path)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    password = "local-dashboard-example-passphrase-\u2603"
    try:
        status, auth_status, _ = _request(opener, f"{base_url}/api/auth/status")
        assert status == 200
        assert auth_status["setup_required"] is True
        assert auth_status["database_path"] == str(database_path.resolve())
        status, _, _ = _request(opener, f"{base_url}/api/run")
        assert status == 401

        with opener.open(base_url) as response:
            html = response.read().decode("utf-8")
            headers = response.headers
        assert headers.get_content_type() == "text/html"
        assert "Executions &amp; risk" in html
        assert "Run report" in html
        assert "Local CAPTCHA" in html

        captcha_id, answer = _captcha(opener, base_url)
        wrong_status, wrong_body, _ = _request(
            opener,
            f"{base_url}/api/auth/setup",
            method="POST",
            payload={
                "username": "sagar",
                "password": password,
                "confirm_password": password,
                "captcha_id": captcha_id,
                "captcha_answer": "\u00e9",
            },
        )
        assert wrong_status == 400
        assert "CAPTCHA" in wrong_body["error"]
        replay_status, _, _ = _request(
            opener,
            f"{base_url}/api/auth/setup",
            method="POST",
            payload={
                "username": "sagar",
                "password": password,
                "confirm_password": password,
                "captcha_id": captcha_id,
                "captcha_answer": answer,
            },
        )
        assert replay_status == 400

        captcha_id, answer = _captcha(opener, base_url)
        setup_status, setup_body, headers = _request(
            opener,
            f"{base_url}/api/auth/setup",
            method="POST",
            payload={
                "username": "sagar",
                "password": password,
                "confirm_password": password,
                "captcha_id": captcha_id,
                "captcha_answer": answer,
            },
        )
        assert setup_status == 200
        assert setup_body == {"authenticated": True, "username": "sagar"}
        assert "HttpOnly" in headers.get("Set-Cookie")
        with sqlite3.connect(database_path) as connection:
            username, salt, digest = connection.execute(
                "SELECT username, password_salt, password_hash FROM dashboard_users"
            ).fetchone()
        assert username == "sagar"
        assert len(salt) == 16 and len(digest) == 32
        assert password.encode() not in digest

        status, run, _ = _request(opener, f"{base_url}/api/run")
        assert status == 200 and run == {"timeseries": []}
        logout_status, _, _ = _request(
            opener,
            f"{base_url}/api/auth/logout",
            method="POST",
            payload={},
        )
        assert logout_status == 200
        status, session, _ = _request(opener, f"{base_url}/api/auth/session")
        assert status == 200 and session["authenticated"] is False

        captcha_id, answer = _captcha(opener, base_url)
        bad_login, _, _ = _request(
            opener,
            f"{base_url}/api/auth/login",
            method="POST",
            payload={"username": "sagar", "password": "incorrect", "captcha_id": captcha_id, "captcha_answer": answer},
        )
        assert bad_login == 401
        captcha_id, answer = _captcha(opener, base_url)
        login_status, login_body, _ = _request(
            opener,
            f"{base_url}/api/auth/login",
            method="POST",
            payload={"username": "SAGAR", "password": password, "captcha_id": captcha_id, "captcha_answer": answer},
        )
        assert login_status == 200 and login_body["authenticated"] is True
        status, run, _ = _request(opener, f"{base_url}/api/run")
        assert status == 200 and run["timeseries"] == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_dashboard_authentication_requires_loopback(tmp_path: Path) -> None:
    try:
        create_dashboard_server(
            tmp_path / "run.json",
            host="0.0.0.0",
            port=0,
            auth_database_path=tmp_path / "users.sqlite3",
        )
    except ValueError as error:
        assert "loopback" in str(error)
    else:
        raise AssertionError("dashboard auth must not be exposed on a public interface")


def test_signup_and_password_recovery(tmp_path: Path, monkeypatch, capsys) -> None:
    db = tmp_path / "accounts.sqlite3"
    server = create_dashboard_server(tmp_path / "run.json", port=0, auth_database_path=db)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    alice = build_opener(HTTPCookieProcessor(CookieJar()))
    bob = build_opener(HTTPCookieProcessor(CookieJar()))
    guest = build_opener(HTTPCookieProcessor(CookieJar()))
    original = "initial-password-for-test"
    replacement = "replacement-password-for-test"

    def submit(client, route, username, password, **fields):
        challenge_id, answer = _captcha(client, base)
        return _request(client, f"{base}/api/auth/{route}", method="POST", payload={
            "username": username, "password": password, "confirm_password": password,
            "captcha_id": challenge_id, "captcha_answer": answer, **fields,
        })[0]

    def active(client):
        return _request(client, f"{base}/api/auth/session")[1]["authenticated"]

    try:
        assert submit(alice, "setup", "Alice", original) == 200
        assert submit(guest, "setup", "Bob", original) == 409
        assert submit(bob, "signup", "Bob", original) == 200
        assert submit(guest, "signup", "aLICE", replacement) == 409
        assert not active(guest)
        expired = issue_reset_code(db, "alice")
        with sqlite3.connect(db) as connection:
            connection.execute("UPDATE dashboard_password_resets SET expires_at = 0")
        assert submit(guest, "reset", "alice", replacement, reset_code=expired) == 400
        old_code = issue_reset_code(db, "alice")
        monkeypatch.setattr(sys, "argv", ["yubi-market-maker", "--reset-code=Alice", "--auth-db", str(db)])
        main()
        code = capsys.readouterr().out.strip().split()[-1]
        assert re.fullmatch("[A-Za-z0-9_-]{32}", code)
        with sqlite3.connect(db) as connection:
            digest, = connection.execute("SELECT code_digest FROM dashboard_password_resets").fetchone()
            assert digest != code.encode()
        assert submit(guest, "reset", "bob", replacement, reset_code=code) == 400
        assert submit(guest, "reset", "alice", replacement, reset_code=old_code) == 400
        assert submit(guest, "reset", "alice", replacement, reset_code=code, captcha_answer="wrong") == 400
        assert submit(guest, "reset", "alice", replacement, reset_code=code, confirm_password=original) == 400
        assert active(alice)
        assert submit(guest, "reset", "ALICE", replacement, reset_code=code) == 200
        assert not active(alice) and not active(guest) and active(bob)
        assert submit(guest, "reset", "alice", original, reset_code=code) == 400
        assert submit(guest, "login", "alice", original) == 401
        assert submit(guest, "login", "alice", replacement) == 200
        assert submit(bob, "login", "bob", original) == 200
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_reset_code_upgrades_existing_database_in_place(tmp_path: Path) -> None:
    db = tmp_path / "accounts.sqlite3"
    with pytest.raises(ValueError, match="does not exist"):
        issue_reset_code(db, "Existing")
    assert not db.exists()
    with sqlite3.connect(db) as connection:
        connection.execute("""CREATE TABLE dashboard_users (
            id INTEGER PRIMARY KEY, username TEXT NOT NULL, username_key TEXT NOT NULL UNIQUE,
            password_salt BLOB NOT NULL, password_hash BLOB NOT NULL,
            created_at TEXT NOT NULL, last_login_at TEXT NOT NULL)""")
        connection.execute("INSERT INTO dashboard_users VALUES (1,'Existing','existing',X'01',X'02','a','b')")
    with pytest.raises(ValueError, match="No local account"):
        issue_reset_code(db, "Unknown")
    assert len(issue_reset_code(db, "EXISTING")) == 32
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT * FROM dashboard_users").fetchone() == (
            1, "Existing", "existing", b"\x01", b"\x02", "a", "b"
        )
