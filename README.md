# Yubi QuantEdge Market Maker

Deterministic, offline market-making implementation for the Yubi Engineering Campus Challenge. It joins the earlier market-data and quantitative-strategy stages with a risk gate, order lifecycle, local simulated venue, adverse-selection analytics, and scenario evaluation.

## Scope

This repository does not contain an official Yubi simulator, exchange contract, or credentials. Its `SimulatedExchange` is a local test/evaluation adapter and makes no claim of wire-protocol compatibility. Scenario prices and fills are synthetic. Evaluation results are engineering evidence for this implementation, not a prediction of tournament performance.

## Architecture

```text
market events
     │
     ▼
market book ──► strategy (fair value, reservation price, spread, quotes)
     │                                      │
     └──────────── toxicity / marks          ▼
                                   pre-trade risk gate
                                             │
                                             ▼
                            execution lifecycle + portfolio ledger
                                             │
                                             ▼
                                   simulated exchange
                                             │
                           fills / acks / reconciliation
                                             └────► analytics
```

Production code is under `src/market_maker/`; tests are grouped into `unit`, `integration`, `adversarial`, and `invariants`. The strategy combines the Stage 1 order-book signals with the Stage 2 inventory-aware quoting engine. The execution and risk layers consume the strategy output without bypassing pre-trade controls.

## Strategy and controls

The quote center starts from a microprice-adjusted fair value and shifts with inventory. The reservation-price shift is proportional to inventory and the configured risk aversion. Quote width adds the base spread, volatility and adverse-selection adjustments, plus a bounded toxicity multiplier. Prices and quantities are rounded to configured tick and lot increments using decimal arithmetic.

For best bid/ask `(b, a)` and displayed sizes `(q_b, q_a)`, Stage 1 uses `mid = (b + a) / 2`, `microprice = (a*q_b + b*q_a) / (q_b + q_a)`, and imbalance `(q_b - q_a) / (q_b + q_a)`. It also tracks rolling top-of-book OFI, windowed momentum, and event-time EWMA volatility. The strategy adjusts fair value with weighted microprice, imbalance-volatility, and momentum signals. Its Avellaneda–Stoikov-inspired reservation component is `reservation = fair_value - inventory * gamma * sigma_price² * tau`; `tau` is measured in book updates and `sigma_price` is volatility scaled into price units. Defaults are development assumptions, not fitted tournament parameters.

Before submission, the risk manager checks quote age and market freshness, order size and notional, projected position including same-side open orders, gross exposure, concentration, outstanding-order and cancel-rate limits, daily loss, drawdown, and the kill switch. The execution engine assigns deterministic idempotency keys, tracks acknowledgements/cancels/fills, deduplicates execution IDs, and reconciles the local portfolio and order history against the adapter snapshot. Venue actions advance independently of report delivery, so disconnects delay reports but do not pause exchange-side cancels or fills.

The local venue supports configurable latency, partial fills, duplicate reports, rejects, cancel rejects, disconnects, and seeded deterministic randomness. It is intentionally not a live trading connector.

## Install and run

Requires Python 3.11 or newer and `uv` 0.13.12. The lockfile pins project and test dependencies.

```powershell
uv sync --locked --all-groups
uv run --locked yubi-market-maker --events 200 --seed 42 --scenario regime_change --output tests/results/run.json
```

List scenarios and options with `uv run --locked yubi-market-maker --help`. The command prints a JSON summary and writes the detailed run to the selected output path.

### Visual dashboard

Run a fresh seeded simulation and open the local dashboard at <http://127.0.0.1:8765>:

```powershell
uv run --locked yubi-market-maker --dashboard --events 200 --seed 42 --scenario regime_change
```

The command rewrites `tests/results/sample_run.json` with the simulation summary and event trace, then serves it to the dashboard. Use **Refresh data** to reload that JSON after replacing it with another run. `--output path/to/run.json` selects a different output file; `--port` selects a port. `--host` accepts loopback addresses only. Stop the server with Ctrl+C.

On first launch, create a local username and password and answer the on-page arithmetic CAPTCHA. Later launches show the sign-in form. Passwords are stored as salted scrypt hashes in SQLite; plain-text passwords are not stored. There is no email service, so the CAPTCHA is a local verification step and does not verify an email address or external identity. The default account database is `data/dashboard_users.sqlite3` relative to the launch directory. The server prints its absolute path at startup, and the Run report page displays it. Use `--auth-db path/to/accounts.sqlite3` to choose another file.

The dashboard has three pages: **Overview** for price, quote and P&amp;L movement; **Executions &amp; risk** for the actual simulated fill blotter, inventory, imbalance, spread capture and adverse-selection measures; and **Run report** for evaluator metrics, assumptions and account database location. The authenticated server is restricted to a loopback address.

![QuantEdge dashboard preview](docs/dashboard-preview.png)

If PowerShell reports that `uv` is not recognized, run the local launcher in this checkout, when present:

```powershell
.\.venv\Scripts\uv.exe run --locked yubi-market-maker --dashboard --events 200 --seed 42 --scenario regime_change
```

The dashboard uses Python's standard library and browser-native SVG. Missing metrics are left blank with an explanation. All chart values come from the selected seeded simulation output; they are synthetic simulator results, not live trading results.

## Tests and evaluation

```powershell
uv run --locked pytest -q
uv run --locked yubi-market-maker --benchmark
```

The benchmark compares fixed, inventory-aware, microprice-aware, and full strategy variants with ablations over seeded development and out-of-sample synthetic scenarios. It reports net and gross PnL, fees, drawdown and daily loss, fills/rejections, spread capture, inventory use, holding time, adverse markout, quote uptime, cancels, duplicate/out-of-order reports, and simulated latency. Results are written to `tests/results/quantitative_evaluation.json`.

The 208-run benchmark uses 200 events per run, six development regimes and seven holdout regimes, two fixed seeds per phase, and eight variants. The complete strategy's mean holdout net PnL was `-1.83520246` (14 runs); its fixed-spread baseline mean was `-2.60233963`. The complete strategy's result range included losses through `-14.687441`; the evaluation is not a profitability claim. Repeating the benchmark produced an identical SHA-256 artifact: `0711427B5CFD5F7B2E5B15E4BA68EA0DB8130723281216CE3D3FD0B895944088`.

These metrics are evaluated on the simulator's explicit assumptions. In particular, queue position, market impact, latency distributions, and fill probabilities are simplified; no claim of statistical significance or tournament profitability follows from a local run.

## Container

Build and run with Docker Desktop or another running Docker Engine:

```powershell
docker build -t yubi-market-maker .
docker run --rm yubi-market-maker
```

The image runs the same deterministic sample scenario and writes its result under `/tmp`.

Docker build and run both passed on the finalized workspace. The container processed 200 synthetic events and exited successfully with no open orders. Docker Desktop initially failed because WSL was absent; installing WSL without a separate Linux distribution restored its Linux engine.

## Reproducibility

`uv.lock` locks direct and transitive Python dependencies. Simulation randomness is seeded; benchmark development and holdout seed pools are fixed in the evaluator. Use `--locked` for install and execution so a stale lockfile fails instead of silently changing dependency resolution.
