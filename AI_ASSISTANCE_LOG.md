# AI Assistance Log

## Stage 1

- **AI tool:** OpenAI Codex (GPT-6), used in this workspace session.
- **AI-generated implementation suggestions:** Stage boundary proposal;
  exchange-neutral snapshot models; deterministic microstructure and EWMA
  calculations; validation cases; and documentation structure.
- **Actual defects discovered:** No defect in the market-state implementation
  was demonstrated. The initial test run exposed two incorrect test oracles:
  one expected same-direction OFI from simultaneous bid and ask improvements,
  whose contributions cancel under the implemented convention; another
  expected a volatility shock from a move smaller than the configured z-score
  threshold.
- **Technical diagnosis and corrections:** Replaced the ambiguous OFI case
  with separate best-bid and best-ask improvement tests, with normalized
  expected values of `+0.25` and `-0.25`; increased the shock test's third move
  so it exceeds the configured threshold. These corrections are covered by
  `test_order_flow_imbalance_for_best_bid_improvement`,
  `test_order_flow_imbalance_for_best_ask_improvement`, and
  `test_momentum_and_volatility_are_updated_from_past_snapshots`.
