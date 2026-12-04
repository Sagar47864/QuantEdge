# Stage 1 Engineering Report

## Scope delivered

- Added immutable, validated internal models for book levels and snapshots.
- Normalized integer quantities to Decimal while allowing fractional quantities,
  since no official lot-size convention was supplied.
- Added deterministic calculations for mid-price, top-of-book microprice,
  displayed-depth imbalance, normalized top-of-book order-flow imbalance, and
  snapshot-window momentum.
- Added event-time EWMA variance of log mid-price returns and a configurable
  volatility-shock flag.
- Scoped Decimal precision is explicit and configurable; updates compute all
  features before committing calculator state.
- Added checks for non-finite/nonpositive prices, malformed depth ordering,
  locked/crossed books, invalid timestamps, and non-increasing timestamps or
  supplied sequence numbers.
- Kept the module dependency-free because the workspace has no package metadata
  and the available Python environment has no NumPy, pytest, or Hypothesis.

## Formula and conventions

For best bid `(b, q_b)` and ask `(a, q_a)`, mid is `(a+b)/2`; microprice is
`(a*q_b + b*q_a)/(q_b+q_a)`; book imbalance is `(q_b-q_a)/(q_b+q_a)`.
Top-of-book OFI uses the standard price/size transition contributions on bid
and ask and is reported as the rolling sum divided by the sum of observed best
bid-plus-ask depth over the configured number of snapshots. Momentum is the
simple return from the oldest to newest mid in its configured snapshot window.
Volatility is an unannualized EWMA standard deviation of per-update log returns;
the half-life uses timestamp nanoseconds. These conventions are explicit and
configurable where a horizon applies, but must be checked against the actual
tournament's data cadence and market semantics.

## Tournament interface status

No official artifacts were present in the supplied workspace. No authoritative
Yubi simulator interface was identified during initial research. Missing
specifications include input framing, event fields and units, book depth and
update semantics, timestamp/sequence guarantees, output framing, order fields,
cancel/replace semantics, limits, fees, rate limits, runtime constraints, and
scoring. The current dataclasses are an internal normalization target only.
There is no exchange adapter, simulator, or benchmark yet; implementing those
without the official contract would risk inventing behavior.

## Validation

Environment inspected: Python 3.14.7; pytest, Hypothesis, and NumPy are not
installed. Stage 1 uses standard-library `unittest` tests. The command
`python -m unittest discover -s tests -v` passed all 18 tests after the
independent audit corrections. The command
`python -m compileall -q src tests` also completed successfully.

```powershell
python -m unittest discover -s tests -v
```

No performance or tournament-compatibility claims are made. Python 3.12 itself
was not available for execution in this environment.

See [STAGE_1_AUDIT.md](STAGE_1_AUDIT.md) for the independent audit findings and
remaining integration risks.

## Known limitations and proposed next stage

This stage has no trade-event model, aggressive-trade imbalance, toxicity or
markout logic, quote strategy, risk gate, order lifecycle, stale-data guard,
kill switch, adapter, local simulator, or empirical evaluation. Float-valued
derived features are deterministic for identical inputs and runtime, but
cross-platform bit-for-bit guarantees are not claimed. The mutable market-state
calculator requires serialized single-consumer updates.
