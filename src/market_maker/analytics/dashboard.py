"""Authenticated local dashboard and SQLite account store."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import ipaddress
import json
from pathlib import Path
import re
import secrets
import sqlite3
import socket
import threading
from urllib.parse import urlsplit
from importlib.resources import files

SESSION_TTL = timedelta(hours=8)
CAPTCHA_TTL = timedelta(minutes=5)
RESET_CODE_TTL = timedelta(minutes=15)
MAX_REQUEST_BYTES = 16_384
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
DEFAULT_AUTH_DATABASE = Path("data/dashboard_users.sqlite3")
DEFAULT_BENCHMARK_REPORT = Path("tests/results/quantitative_evaluation.json")
MAX_REPLAY_EVENTS = 1000


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _password_digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32
    )


def _initialize_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path, timeout=5) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS dashboard_users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,
                username_key TEXT NOT NULL UNIQUE,
                password_salt BLOB NOT NULL,
                password_hash BLOB NOT NULL,
                created_at TEXT NOT NULL,
                last_login_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS dashboard_password_resets (
                   username_key TEXT PRIMARY KEY,
                   code_digest BLOB NOT NULL,
                   expires_at INTEGER NOT NULL
               )"""
        )


def issue_reset_code(path: Path, username: str) -> str:
    """Issue a single-use secret to an operator with local database access."""
    if not path.is_file():
        raise ValueError(f"Account database does not exist at {path.resolve()}.")
    _initialize_database(path)
    key = username.casefold()
    code = secrets.token_urlsafe(24)
    with sqlite3.connect(path, timeout=5) as connection:
        connection.execute("BEGIN IMMEDIATE")
        if not connection.execute(
            "SELECT 1 FROM dashboard_users WHERE username_key = ?", (key,)
        ).fetchone():
            raise ValueError("No local account has that username in this database.")
        connection.execute(
            """INSERT INTO dashboard_password_resets (username_key, code_digest, expires_at)
               VALUES (?, ?, ?)
               ON CONFLICT(username_key) DO UPDATE SET
                   code_digest = excluded.code_digest, expires_at = excluded.expires_at""",
            (key, hashlib.sha256(code.encode("ascii")).digest(),
             int((_utc_now() + RESET_CODE_TTL).timestamp())),
        )
    return code


def _is_loopback(host: str) -> bool:
    try:
        addresses = {
            ipaddress.ip_address(item[4][0].split("%", 1)[0])
            for item in socket.getaddrinfo(host, None)
        }
    except (OSError, ValueError):
        return False
    return bool(addresses) and all(address.is_loopback for address in addresses)


def create_dashboard_server(
    data_path: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    auth_database_path: Path = DEFAULT_AUTH_DATABASE,
    benchmark_path: Path = DEFAULT_BENCHMARK_REPORT,
) -> ThreadingHTTPServer:
    """Serve simulator output behind a local CAPTCHA and password login."""
    if not _is_loopback(host):
        raise ValueError("Dashboard authentication is only served on a loopback address.")
    result_path = Path(data_path).resolve()
    evaluation_path = Path(benchmark_path).resolve()
    database_path = Path(auth_database_path).resolve()
    _initialize_database(database_path)
    from market_maker.backtesting.evaluator import run_one, strategy_variants
    from market_maker.backtesting.scenarios import ScenarioKind

    resources = files("market_maker.analytics")
    assets = {
        route: (kind, resources.joinpath(name).read_bytes())
        for route, kind, name in (
            ("/", "text/html", "dashboard.html"),
            ("/dashboard.css", "text/css", "dashboard.css"),
            ("/dashboard.js", "text/javascript", "dashboard.js"),
            ("/charts.js", "text/javascript", "charts.js"),
        )
    }
    variants = strategy_variants()
    scenarios = tuple(item.value for item in ScenarioKind)
    replay_slot = threading.BoundedSemaphore(1)
    auth_lock = threading.RLock()
    captchas: dict[str, tuple[int, str, datetime]] = {}
    # The salt changes on reset. Checking it also revokes sessions in other server processes.
    sessions: dict[str, tuple[str, bytes, datetime]] = {}

    def account_exists() -> bool:
        with sqlite3.connect(database_path, timeout=5) as connection:
            return connection.execute(
                "SELECT 1 FROM dashboard_users LIMIT 1"
            ).fetchone() is not None

    def create_captcha(client_ip: str) -> dict[str, str]:
        left = secrets.randbelow(8) + 2
        right = secrets.randbelow(8) + 2
        token = secrets.token_urlsafe(24)
        now = _utc_now()
        with auth_lock:
            for challenge_id, (_, _, expiry) in tuple(captchas.items()):
                if expiry <= now:
                    captchas.pop(challenge_id, None)
            captchas[token] = (left + right, client_ip, now + CAPTCHA_TTL)
        return {"challenge_id": token, "prompt": f"What is {left} + {right}?"}

    def consume_captcha(challenge_id: object, answer: object, client_ip: str) -> bool:
        if not isinstance(challenge_id, str) or not isinstance(answer, str):
            return False
        with auth_lock:
            challenge = captchas.pop(challenge_id, None)
        if challenge is None:
            return False
        expected, allowed_ip, expiry = challenge
        return (
            allowed_ip == client_ip
            and expiry > _utc_now()
            and str(expected) == answer.strip()
        )

    def create_session(username: str, password_salt: bytes) -> str:
        token = secrets.token_urlsafe(32)
        with auth_lock:
            sessions[token] = (username, password_salt, _utc_now() + SESSION_TTL)
        return token

    def session_user(cookie_header: str | None) -> tuple[str, str] | None:
        token = None
        if cookie_header:
            for cookie in cookie_header.split(";"):
                name, separator, value = cookie.strip().partition("=")
                if separator and name == "yubi_session":
                    token = value
                    break
        if token is None:
            return None
        now = _utc_now()
        with auth_lock:
            session = sessions.get(token)
            if session is None:
                return None
            if session[2] <= now:
                sessions.pop(token, None)
                return None
        username, salt, _ = session
        with sqlite3.connect(database_path, timeout=5) as connection:
            valid = connection.execute(
                "SELECT 1 FROM dashboard_users WHERE username_key = ? AND password_salt = ?",
                (username.casefold(), salt),
            ).fetchone()
        if not valid:
            with auth_lock:
                sessions.pop(token, None)
            return None
        return token, username

    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "YubiAnalytics/2.0"

        def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
            route = urlsplit(self.path).path
            if route == "/index.html":
                route = "/"
            if route in assets:
                kind, data = assets[route]
                self._send(200, f"{kind}; charset=utf-8", data)
                return
            if route == "/health":
                self._send_json(200, {"status": "ok"})
                return
            if route == "/api/auth/status":
                self._send_json(
                    200,
                    {
                        "setup_required": not account_exists(),
                        "database_path": str(database_path),
                    },
                )
                return
            if route == "/api/auth/captcha":
                self._send_json(200, create_captcha(self.client_address[0]))
                return
            if route == "/api/auth/session":
                session = session_user(self.headers.get("Cookie"))
                self._send_json(
                    200,
                    {"authenticated": session is not None, "username": session[1] if session else None},
                )
                return
            if route in {"/api/run", "/api/benchmark", "/api/replay/options"}:
                if not self._signed_in():
                    self._send_json(401, {"error": "Sign in to view simulation output."})
                    return
                if route == "/api/replay/options":
                    self._send_json(200, {
                        "scenarios": scenarios,
                        "variants": list(variants),
                        "maximum_events": MAX_REPLAY_EVENTS,
                    })
                    return
                path = result_path if route == "/api/run" else evaluation_path
                try:
                    payload = path.read_bytes()
                    if not isinstance(json.loads(payload), dict):
                        raise ValueError("Expected a JSON object.")
                except FileNotFoundError:
                    self._send_json(404, {"error": f"Output not found: {path}"})
                    return
                except (OSError, ValueError) as exc:
                    self._send_json(500, {"error": f"Unable to read output: {exc}"})
                    return
                self._send(200, "application/json; charset=utf-8", payload)
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
            route = urlsplit(self.path).path
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                self._send_json(403, {"error": "Cross-origin requests are not allowed."})
                return
            try:
                payload = self._read_json()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": str(exc) or "Invalid JSON request."})
                return

            if route in {"/api/auth/setup", "/api/auth/signup", "/api/auth/login", "/api/auth/reset"}:
                if not consume_captcha(
                    payload.get("captcha_id"),
                    payload.get("captcha_answer"),
                    self.client_address[0],
                ):
                    self._send_json(400, {"error": "CAPTCHA answer is incorrect or expired."})
                    return
                if route in {"/api/auth/setup", "/api/auth/signup"}:
                    self._register(payload, first_account_only=route == "/api/auth/setup")
                elif route == "/api/auth/reset":
                    self._reset_password(payload)
                else:
                    self._login(payload)
                return
            if route == "/api/auth/logout":
                session = session_user(self.headers.get("Cookie"))
                if session:
                    with auth_lock:
                        sessions.pop(session[0], None)
                self._send_json(
                    200,
                    {"authenticated": False},
                    extra_headers=("Set-Cookie", "yubi_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"),
                )
                return
            if route == "/api/replay":
                if not self._signed_in():
                    self._send_json(401, {"error": "Sign in to replay a scenario."})
                    return
                self._replay(payload)
                return
            self._send_json(404, {"error": "Not found"})

        def _signed_in(self) -> bool:
            return session_user(self.headers.get("Cookie")) is not None

        def _replay(self, payload: dict[str, object]) -> None:
            scenario = payload.get("scenario")
            variant = payload.get("variant")
            seed = payload.get("seed")
            events = payload.get("events")
            if not (
                isinstance(scenario, str) and scenario in scenarios
                and isinstance(variant, str) and variant in variants
                and type(seed) is int and -(2**53 - 1) <= seed <= 2**53 - 1
                and type(events) is int and 10 <= events <= MAX_REPLAY_EVENTS
            ):
                self._send_json(400, {"error": "Choose a known scenario and strategy, a safe integer seed, and 10–1000 events."})
                return
            if not replay_slot.acquire(blocking=False):
                self._send_json(429, {"error": "A replay is already running. Try again when it finishes."})
                return
            try:
                reports = {}
                for name in dict.fromkeys((variant, "fixed_spread_baseline")):
                    strategy, toxicity = variants[name]
                    reports[name] = run_one(
                        phase="replay", kind=ScenarioKind(scenario), seed=seed, event_count=events,
                        variant_name=name, strategy_config=strategy, toxicity_config=toxicity,
                        include_timeseries=True,
                    )
                self._send_json(200, {
                    "run": reports[variant],
                    "baseline": reports["fixed_spread_baseline"] if variant != "fixed_spread_baseline" else None,
                })
            finally:
                replay_slot.release()

        def _read_json(self) -> dict[str, object]:
            if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
                raise ValueError("Content-Type must be application/json.")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise ValueError("Invalid Content-Length.") from exc
            if length < 1 or length > MAX_REQUEST_BYTES:
                raise ValueError("Request body is empty or too large.")
            decoded = json.loads(self.rfile.read(length))
            if not isinstance(decoded, dict):
                raise ValueError("Request body must be a JSON object.")
            return decoded

        def _new_credentials(self, payload: dict[str, object]) -> tuple[str, str] | None:
            username = payload.get("username")
            password = payload.get("password")
            confirm = payload.get("confirm_password")
            if not isinstance(username, str) or not USERNAME_RE.fullmatch(username):
                self._send_json(400, {"error": "Username must be 3–32 letters, digits, dots, dashes, or underscores."})
                return None
            if not isinstance(password, str) or not 12 <= len(password) <= 1024:
                self._send_json(400, {"error": "Use a password between 12 and 1024 characters."})
                return None
            if password != confirm:
                self._send_json(400, {"error": "The passwords do not match."})
                return None
            try:
                password.encode("utf-8")
            except UnicodeEncodeError:
                self._send_json(400, {"error": "Use valid Unicode characters in the password."})
                return None
            return username, password

        def _register(self, payload: dict[str, object], *, first_account_only: bool) -> None:
            credentials = self._new_credentials(payload)
            if credentials is None:
                return
            username, password = credentials
            with auth_lock:
                try:
                    with sqlite3.connect(database_path, timeout=5) as connection:
                        connection.execute("BEGIN IMMEDIATE")
                        if first_account_only and connection.execute("SELECT 1 FROM dashboard_users LIMIT 1").fetchone():
                            self._send_json(409, {"error": "An account is already set up. Sign in instead."})
                            return
                        salt = secrets.token_bytes(16)
                        connection.execute(
                            """INSERT INTO dashboard_users
                               (username, username_key, password_salt, password_hash, created_at, last_login_at)
                               VALUES (?, ?, ?, ?, ?, ?)""",
                            (
                                username,
                                username.casefold(),
                                salt,
                                _password_digest(password, salt),
                                _utc_now().isoformat(),
                                _utc_now().isoformat(),
                            ),
                        )
                except sqlite3.IntegrityError:
                    self._send_json(409, {"error": "That username is already in use."})
                    return
            self._complete_login(username, salt)

        def _reset_password(self, payload: dict[str, object]) -> None:
            credentials = self._new_credentials(payload)
            if credentials is None:
                return
            username, password = credentials
            code = payload.get("reset_code")
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}", code):
                self._send_json(400, {"error": "The reset code is invalid or expired."})
                return
            key = username.casefold()
            with sqlite3.connect(database_path, timeout=5) as connection:
                connection.execute("BEGIN IMMEDIATE")
                consumed = connection.execute(
                    """DELETE FROM dashboard_password_resets
                       WHERE username_key = ? AND code_digest = ? AND expires_at > ?""",
                    (key, hashlib.sha256(code.encode("ascii")).digest(), int(_utc_now().timestamp())),
                )
                if consumed.rowcount != 1:
                    self._send_json(400, {"error": "The reset code is invalid or expired."})
                    return
                salt = secrets.token_bytes(16)
                connection.execute(
                    "UPDATE dashboard_users SET password_salt = ?, password_hash = ? WHERE username_key = ?",
                    (salt, _password_digest(password, salt), key),
                )
            self._send_json(200, {"password_reset": True})

        def _login(self, payload: dict[str, object]) -> None:
            username = payload.get("username")
            password = payload.get("password")
            if not isinstance(username, str) or not isinstance(password, str) or len(password) > 1024:
                self._send_json(401, {"error": "Username or password is incorrect."})
                return
            with sqlite3.connect(database_path, timeout=5) as connection:
                row = connection.execute(
                    "SELECT username, password_salt, password_hash FROM dashboard_users WHERE username_key = ?",
                    (username.casefold(),),
                ).fetchone()
                if row is None:
                    # Keep the missing-user path close to the password-verification cost.
                    _password_digest(password, bytes(16))
                    self._send_json(401, {"error": "Username or password is incorrect."})
                    return
                stored_username, salt, stored_digest = row
                if not hmac.compare_digest(_password_digest(password, salt), stored_digest):
                    self._send_json(401, {"error": "Username or password is incorrect."})
                    return
                connection.execute(
                    "UPDATE dashboard_users SET last_login_at = ? WHERE username_key = ?",
                    (_utc_now().isoformat(), username.casefold()),
                )
            self._complete_login(stored_username, salt)

        def _complete_login(self, username: str, salt: bytes) -> None:
            token = create_session(username, salt)
            self._send_json(
                200,
                {"authenticated": True, "username": username},
                extra_headers=(
                    "Set-Cookie",
                    f"yubi_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={int(SESSION_TTL.total_seconds())}",
                ),
            )

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def _send_json(
            self,
            status: int,
            value: object,
            *,
            extra_headers: tuple[str, str] | None = None,
        ) -> None:
            body = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self._send(status, "application/json; charset=utf-8", body, extra_headers)

        def _send(
            self,
            status: int,
            content_type: str,
            body: bytes,
            extra_headers: tuple[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            if extra_headers:
                self.send_header(*extra_headers)
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer((host, port), DashboardHandler)
    server.daemon_threads = True
    server.database_path = database_path  # type: ignore[attr-defined]
    server.result_path = result_path  # type: ignore[attr-defined]
    return server


def serve_dashboard(
    data_path: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    auth_database_path: Path = DEFAULT_AUTH_DATABASE,
    benchmark_path: Path = DEFAULT_BENCHMARK_REPORT,
) -> None:
    """Serve the dashboard until interrupted by the user."""
    server = create_dashboard_server(
        data_path, host=host, port=port, auth_database_path=auth_database_path,
        benchmark_path=benchmark_path,
    )
    address, actual_port = server.server_address[:2]
    print(f"Dashboard: http://{address}:{actual_port}/  (Ctrl+C to stop)", flush=True)
    print(f"Account database: {server.database_path}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
