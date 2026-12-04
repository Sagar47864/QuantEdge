# Yubi QuantEdge

This repository currently contains Stage 1 of a staged market-making agent build.
The workspace arrived empty, with no Yubi starter kit, simulator package, event
schema, order contract, scoring rules, or execution instructions. The models in
`src/quant_edge` are internal, exchange-neutral inputs; they do not claim to
match an official Yubi interface.

Stage 1 implements validated order-book snapshots and deterministic market
features: mid-price, top-of-book microprice, displayed-depth imbalance,
normalized top-of-book order-flow imbalance, snapshot-window momentum, and
event-time EWMA volatility with a configurable shock threshold. Strategy,
toxicity, risk, order execution, simulation, and performance benchmarking are
not implemented in this stage.

## Run Stage 1 checks

Requires Python 3.12 or later and uses only the standard library:

```powershell
python -m unittest discover -s tests -v
```

See [docs/STAGE_1_REPORT.md](docs/STAGE_1_REPORT.md) for formulas, interface
gaps, limitations, and validation results. See
[docs/STAGE_1_AUDIT.md](docs/STAGE_1_AUDIT.md) for the independent engineering
audit and its corrections.
