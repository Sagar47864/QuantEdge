# Independent Stage 1 Engineering Audit

## Audit conclusion

Stage 1 now passes its complete test suite after the verified corrections below.
The implemented code is a deterministic market-state library, not a tournament
agent. Tournament integration and project-wide risk invariants remain
unverified because no official Yubi simulator materials were supplied.

## Test and integration results

- Before audit changes, the existing suite passed **10/10 tests** on Python
  3.14.7.
- After corrections, `python -m unittest discover -s tests -v` passed **18/18
  tests**.
- `python -m compileall -q src tests` completed successfully.
- Tests import `quant_edge` through its package initializer, which re-exports
  `BookLevel`, `BookSnapshot`, `MarketState`, `MarketStateConfig`, and
  `MarketStateCalculator`; the data and state modules integrate successfully.
- No third-party imports are used. `numpy`, `pytest`, and `hypothesis` are not
  installed. Python 3.12 was unavailable; validation ran on Python 3.14.7.

## Mathematical and state review

For best bid `(b, q_b)` and ask `(a, q_a)`, the implementation uses mid
`(a+b)/2`, microprice `(a*q_b+b*q_a)/(q_b+q_a)`, and displayed-depth imbalance
`(q_b-q_a)/(q_b+q_a)`. The top-of-book OFI transition signs match the standard
bid/ask price-size contributions. Its reported value is a project-specific
rolling normalization: sum of OFI divided by sum of best bid-plus-ask depth in
the configured snapshot window. Momentum is a simple return from the oldest to
newest mid in its configured window.

Volatility uses log mid-price returns and the event-time EWMA recursion
`v_t = decay * v_(t-1) + (1-decay) * r_t^2`, with `decay` set by elapsed
timestamp and the configured half-life. It is an unannualized per-book-update
estimate. The shock test compares the latest return with the previous EWMA
standard deviation times the configured z-score. The initial variance is the
first observed squared return.

## Verified defects corrected

1. **Log-return underflow:** A valid positive Decimal price ratio could become
   `0.0` when converted to float before taking its logarithm. This raised a
   domain error. The code now subtracts Decimal logarithms before conversion.
2. **Partial state mutation:** Rolling histories were mutated before volatility
   calculation completed. A failure could contaminate later decisions. Feature
   calculations now use temporary histories and commit only on success.
3. **Ambient Decimal context:** Mid-price and microprice depended on the
   caller's process-wide Decimal precision. Calculations now use a configured
   local precision, defaulting to 28 significant digits.
4. **OFI float contamination and integer-only quantities:** The initial `0.0`
   OFI entry caused float arithmetic in an otherwise integer flow accumulator.
   Quantities now normalize to Decimal, supporting fractional values and large
   integer inputs without converting raw depth to float.
5. **Extreme arithmetic and time gaps:** Decimal overflow now fails as
   `MarketDataError` without advancing state. EWMA decay becomes zero after
   1075 half-lives, avoiding overflow for very large integer timestamp gaps.
6. **Configuration overflow:** Shock thresholds, lookbacks, and Decimal
   precision now reject values outside supported numeric/container limits.

## Concurrency and determinism

`MarketStateCalculator` mutates rolling histories and is not thread-safe. Its
class contract now requires a single consumer to serialize calls in exchange
sequence order. Same-runtime replay tests pass, but exact cross-platform float
results are not guaranteed because log and exponential calculations use the
platform math library.

## Tournament specification and invariants

The supplied brief describes desired components but gives no official input
framing, event schema, quantity units, timestamp epoch, snapshot/delta rules,
order format, cancellation behavior, fees, limits, runtime contract, or scoring
specification. The internal model assumes a complete, price-prioritized book
snapshot per update, with timestamps normalized to nanoseconds and optional
increasing sequence numbers. The exchange adapter must verify or translate
these assumptions. No authoritative simulator contract was found during
research, so this implementation cannot be certified as tournament-compatible.

| Brief requirement | Stage 1 audit |
|---|---|
| Mid, microprice, book imbalance, OFI, momentum | Implemented at top of book; OFI uses a documented local normalization. |
| EWMA volatility and shock detection | Implemented with configurable half-life, precision, and z-score; not empirically calibrated. |
| Avellaneda–Stoikov pricing and quote generation | Not implemented in this stage. |
| Toxicity, aggressive-trade imbalance, post-fill markout | Not implemented in this stage. |
| Risk gates, order lifecycle, stale-data handling, kill switch | Not implemented in this stage. |
| Official exchange adapter and runnable Yubi entry point | Cannot be verified or implemented against the missing contract. |
| Local simulator and empirical tournament-style benchmarks | Not implemented or tested in this stage. |

Only Stage 1 data and calculation checks are demonstrated. Inventory limits,
duplicate-fill handling, invalid order-price rejection, quote crossing, stale
data, pending cancellation behavior, rejection accounting, kill switch,
capital/drawdown constraints, and exchange failure handling are not
implemented or tested in this stage. The full project invariants therefore do
not yet hold by evidence.

The shock detector has no volatility floor. After a flat run with estimated
variance zero, any nonzero return can flag a shock once the configured minimum
observation count is met. Its threshold and warm-up behavior need validation on
official cadence and out-of-sample scenarios.

## Dependency and reproducibility audit

Stage 1 imports only the Python standard library, so there are no third-party
dependency versions to lock at this stage. The repository has no `pyproject.toml`,
dependency lockfile, or exact Python patch-version pin. The README says Python
3.12 or later, but only Python 3.14.7 was tested. Thus the current stage is
dependency-free, while the final submission's strict runtime and lockfile
reproducibility requirements remain incomplete.

## Remaining Stage 1 risks

- OFI relies on consecutive snapshots preserving the relevant best-level
  transitions; snapshots that omit intermediate book events can lose flow.
- The 28-digit default may be insufficient for an eventual exchange's price or
  quantity precision; set `decimal_precision` from verified feed units.
- The official Yubi adapter, local development simulator, and benchmark have
  not been implemented or exercised.
