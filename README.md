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

The command writes a fresh trace to `data/dashboard_run.json` and serves it as the saved run. **Load saved run** rereads that file. Use `--output path/to/run.json` to select a different trace path, `--benchmark-report path/to/evaluation.json` to select a comparison report, or `--port` to select a port. Stop the loopback server with Ctrl+C.

On first launch, create a local username and password and answer the arithmetic CAPTCHA. On later launches, select **Create account** on the sign-in page to register another username. Accounts share the simulation workspace and have individual passwords stored as salted scrypt hashes. The default SQLite database is `data/dashboard_users.sqlite3` relative to the launch directory. The server prints its absolute path at startup, and Run report displays it. Use `--auth-db path/to/accounts.sqlite3` to choose another file.

**Forgot your password?** Select **Forgot password?** on the sign-in page and enter your username. Expand **Get a reset code** and run the displayed command in a second PowerShell window from the project folder. For example, replace `YOUR_USERNAME` here:

```powershell
.\.venv\Scripts\python.exe -m market_maker.main --reset-code=YOUR_USERNAME
```

If the server uses a custom `--auth-db`, use the same database path with this command. Paste the code into the reset page, enter and confirm a new password, and answer the CAPTCHA. The latest code works once for that username and expires after 15 minutes. After a successful reset, sign in again. Accounts created by earlier versions can use this flow immediately after restarting the updated dashboard.

1. **Market replay** runs any of the 13 seeded scenarios with any of the 8 strategy variants. Run a replay to overlay the fixed spread baseline, use the range controls to focus on a part of the trace, or change the quote view to inspect fair value, microprice, and reservation price. Replays stay in memory and the active run can be downloaded as JSON.
2. **Executions & risk** plots spread capture versus signed markout for fills whose markouts matured. Filter the blotter by side, export the selection as CSV, and inspect inventory, imbalance, toxicity, capture and drawdown. Markouts are joined to fills by execution ID.
3. **Run report** compares each strategy to fixed spread in development and holdout regimes. The matrix matches results by phase, scenario, seed and event count. Select a cell to see both P&L values for each matched seed. The page also shows active run metrics, cash and equity, model assumptions, and the SQLite account database address.

![Market replay with a fixed spread overlay for seed 42](tests/results/market-replay.png)

<details>
<summary>Executions and benchmark screenshots</summary>

![Execution quality scatter plot, inventory and fill blotter for the seeded run](tests/results/execution-analysis.png)

![Holdout matrix showing paired net P&amp;L differences from the fixed spread baseline](tests/results/benchmark-analysis.png)

</details>

If PowerShell reports that `uv` is not recognized, run the local launcher in this checkout, when present:

```powershell
.\.venv\Scripts\uv.exe run --locked yubi-market-maker --dashboard --events 200 --seed 42 --scenario regime_change
```

The dashboard uses Python's standard library and browser-native SVG. Missing metrics display as unavailable. Positive fill markout indicates favorable movement from the fill price to the mid at the configured maturity. Quote uptime counts market events with at least one executable resting order at the simulated venue after event processing.

## Tests and evaluation

```powershell
uv run --locked pytest -q
uv run --locked yubi-market-maker --benchmark --events 200
```

The benchmark compares fixed, inventory-aware, microprice-aware, and full strategy variants with ablations over seeded development and out-of-sample synthetic scenarios. It reports net and gross PnL, fees, drawdown and daily loss, fills/rejections, spread capture, inventory use, holding time, adverse markout, quote uptime, cancels, duplicate/out-of-order reports, and simulated latency. Results are written to `tests/results/quantitative_evaluation.json`.

The 208-run benchmark uses 200 events per run, six development regimes and seven holdout regimes, two fixed seeds per phase, and eight variants. Across 14 matched holdout runs, the full strategy averaged **−$1.84** after fees and the fixed spread baseline averaged **−$2.60**. The full strategy finished ahead in 11 of 14 pairs, with a mean paired advantage of **$0.77**. It trailed the baseline by **$3.76** on average in the two regime change holdouts. Repeating the benchmark with Python 3.14.7 produced the same SHA-256, `18914D340BD83810508CDE42A8FDDC02CE91E3BF5934721913E86718AB086D53`.

Paired runs use the same market event stream and venue configuration. Strategy actions affect which random draws the venue consumes. Acknowledgement and fill report percentiles describe simulated transport time. Decision latency and throughput require separate profiling. Queue position, market impact and fill probabilities are simplified, and the holdout sample is too small to establish statistical significance or tournament profitability.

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
