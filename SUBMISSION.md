# Yubi Engineering Campus Challenge · Problem 3

- Candidate name: [enter name]
- College roll ID: [enter roll ID]
- Repository: https://github.com/Sagar47864/QuantEdge
- Submitted revision: [enter the commit SHA selected for submission]

## 1. Problem definition

Build an adaptive market maker that quotes a synthetic order book under inventory, loss, liquidity, and execution constraints. Evaluate the strategy against a fixed spread baseline using reproducible market regimes.

## 2. Approach and use case

The strategy derives fair value from mid, microprice, imbalance, and momentum. An inventory-aware reservation price shifts the quote center. Volatility and observed adverse markouts widen quotes, while inventory affects size. Prices and sizes follow the instrument increments. A local simulator supplies seeded market events and models fills, simulated fees and venue faults.

## 3. User interface

Market replay runs the selected scenario and strategy, overlays fixed spread P&L, and lets users inspect the price and quote timeline. Executions & risk joins each fill to its matured markout, with inventory, drawdown and CSV export. Run report presents scenario-by-strategy comparisons, matched seed results and simulator assumptions. Local accounts use salted password hashes in SQLite, CAPTCHA verification, and single-use codes for password recovery.

## 4. Architecture and technical implementation

The pipeline separates market state, strategy, risk, execution, the portfolio ledger, and analytics. Strategy quotes pass through pre-trade validation before reaching the exchange adapter. The simulator produces trace artifacts consumed by the dashboard. Install and run commands are in the README. The Docker entry point runs the seeded sample scenario as a non-root user.

## 5. Invariants, concurrency and edge conditions

Risk checks include price increments, projected exposure including pending cancels, market freshness, order rates, daily loss, and drawdown. Deterministic order keys and execution ID deduplication protect the ledger. Tests cover partial fills, disconnects, out-of-order execution events, reconciliation, stale market data, loss limits, and kill-switch behavior. The dashboard serializes local replay requests and leaves the saved trace artifact available during replay.

## 6. Empirical benchmarks

The 208-run evaluation covered eight variants, 13 regimes, two seeds per phase, and 200 events per run. In 14 matched holdout runs, the full strategy averaged −$1.84 net P&L versus −$2.60 for fixed spread, finishing ahead in 11 pairs. The full strategy trailed by $3.76 on average in the two regime change holdouts. Two Python 3.14.7 runs produced byte-identical evaluation JSON. The seed-42 sample returned $5.1030414 net with 13 fills and zero open orders. The complete suite passed with 76 tests and four subtests. The Docker build and run passed.

## 7. Tradeoffs and scalability

The simulator uses a simplified top-of-book liquidity and fill model. Paired runs use the same generated market events; different orders can consume different random draws at the venue. The official Yubi protocol and simulator were unavailable in the workspace. Simulated transport timing and this small holdout sample do not establish live performance or tournament compatibility.

## 8. Mandatory AI assistance audit

OpenAI Codex assisted with architecture, implementation, tests, debugging, and documentation. The engineering team is responsible for checking the resulting implementation and claims. Verified defects, corrections, and the associated checks are in [AI_ASSISTANCE_LOG.md](AI_ASSISTANCE_LOG.md).
