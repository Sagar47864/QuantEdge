# AI Assistance Log

## Stage 1

- **AI tool:** OpenAI Codex (GPT-6), used in this workspace session.
- **AI-generated implementation suggestions:** Stage boundary proposal;
  exchange-neutral snapshot models; deterministic microstructure and EWMA
  calculations; validation cases; and documentation structure.
- **Initial test-oracle corrections:** The first test run exposed an OFI test
  that treated simultaneous bid and ask improvements as same-direction flow,
  and a shock test whose move did not exceed its configured threshold. Later,
  an audit test initially expected `0.25` for fractional-depth OFI; the
  documented normalization gives `1.5 / (2 + 2) = 0.375`. The test expectations
  were corrected and are covered by the OFI and volatility tests.

## Independent Stage 1 audit

- **Actual defects discovered:** The original calculator took `math.log` of a
  float-converted Decimal price ratio, which underflowed to zero for valid
  positive Decimal prices. An exception at that point could leave rolling
  histories partially advanced. The initial OFI seed was `0.0`, mixing floats
  into integer depth sums and risking precision loss or overflow. Quantities
  were unnecessarily restricted to integers despite no exchange lot-size
  specification. Decimal calculations also depended on ambient process
  precision, extreme Decimal operations were not normalized to a safe domain
  error, and enormous timestamp gaps could overflow during integer-to-float
  division.
- **Technical diagnosis and corrections:** Compute log returns as a difference
  of Decimal logarithms; stage all feature updates and commit only after
  successful calculation; use Decimal OFI quantities and normalize integer or
  fractional inputs; run calculations in a configured local Decimal context;
  convert Decimal arithmetic exceptions and non-finite results to
  `MarketDataError`; and set EWMA decay to zero once it is below the float
  subnormal range. Configuration now validates platform and Decimal limits.
- **Regression evidence:** Added tests for extreme positive price ratios,
  transactional update failure, ambient Decimal context changes, Decimal
  overflow, integer depths beyond float range, fractional quantities, very
  large timestamp gaps, and oversized configuration values.
