# Yubi Engineering Campus Challenge — Problem 3

## 1. Candidate details

- Name: [candidate name]
- Email / registration ID: [candidate details]
- Repository: [repository URL]
- Submitted revision: [final commit SHA]

## 2. Problem and approach

This submission implements an offline market-making system. The strategy combines order-book imbalance and microprice signals with inventory-aware reservation pricing. It widens quotes for volatility and adverse-selection risk and rounds all prices and sizes to venue increments.

## 3. System design

The system is split into market state, strategy, risk, execution, backtesting, and analytics modules under `src/market_maker/`. Strategy output is passed through a pre-trade risk gate before the execution lifecycle can submit it. A portfolio ledger tracks cash, positions, fees, realized PnL, equity, and marks. Deterministic idempotency keys and execution-ID deduplication protect order and fill processing.

## 4. Risk and execution safeguards

Checks cover stale data and quotes, order quantity and notional, projected position including open orders, gross exposure, concentration, order and cancellation rates, daily loss, drawdown, and the kill switch. The local adapter models acknowledgements, cancels, partial fills, duplicate reports, rejects, latency, disconnections, and reconciliation. It is a synthetic adapter and is not presented as Yubi protocol integration.

## 5. Evaluation method

The evaluator compares fixed, inventory-aware, microprice-aware, and full strategies, including ablations, over seeded synthetic development and holdout regimes. It records net/gross PnL, fees, drawdown, daily loss, fill/reject rates, spread capture, inventory, holding time, adverse markout, quote uptime, cancels, event ordering, and simulated latency. Seeds and scenario definitions are versioned in the repository.

## 6. Results

Final suite: `.venv\Scripts\uv.exe run --locked pytest -q` — **71 passed, 4 subtests passed**. Compilation, `pip check`, `uv lock --check`, and `uv sync --locked --all-groups` also passed. The 208-run, 200-event evaluation was byte-for-byte reproducible (SHA-256 `0711427B5CFD5F7B2E5B15E4BA68EA0DB8130723281216CE3D3FD0B895944088`). On its 14 synthetic out-of-sample complete-strategy runs, mean net PnL was `-1.83520246` (range `-14.687441` to `1.749469`); the fixed-spread baseline mean was `-2.60233963`. These results are simulator-specific and do not establish profitability. The sample CLI completed in 0.286 seconds. Docker image build and container run passed after installing the missing WSL prerequisite; the container processed 200 events, returned net PnL `5.1030414`, and finished with zero open orders.

## 7. Limits and next steps

No official tournament simulator, exchange contract, or historical dataset was available in this workspace. Fill/queue behavior, market impact, and latency are simplified. Therefore, the evaluation validates software behavior under stated assumptions only. Before live or tournament integration, the adapter and all scoring assumptions must be checked against the official specification and simulator.

## 8. AI assistance disclosure

OpenAI Codex (GPT-6) assisted with implementation suggestions, tests, documentation, and audit. Stage 1 review corrected Decimal log-return underflow, partial state mutation, ambient Decimal precision dependence, float contamination in OFI, extreme arithmetic handling, and missing configuration bounds. Stage 2 review replaced division-based tick/lot flooring with exact integer-ratio rounding. Stage 3/4 review separated venue actions from client report delivery, prevented fills before venue acceptance and on stale data, applied elapsed time during reconnect, monitored reconciled exposure, counted reconciled fills, and included final fills in backtest metrics. Test-oracle corrections and assumptions are documented in code/tests and this submission. The authors remain responsible for verifying all mathematics, assumptions, results, and tournament compliance.
