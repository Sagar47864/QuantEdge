from decimal import Decimal

from market_maker.execution.portfolio import Portfolio
from market_maker.risk.models import Side


def test_partial_close_pnl_fees_and_equity_reconcile() -> None:
    portfolio = Portfolio(Decimal("1000"))
    portfolio.update_mark("TEST-USD", Decimal("10"))

    portfolio.apply_fill(
        "TEST-USD", Side.BUY, Decimal("2"), Decimal("9"), Decimal("0.1")
    )
    assert portfolio.positions["TEST-USD"] == Decimal("2")
    assert portfolio.average_cost["TEST-USD"] == Decimal("9")
    assert portfolio.equity == Decimal("1001.9")

    portfolio.apply_fill(
        "TEST-USD", Side.SELL, Decimal("1"), Decimal("11"), Decimal("0.1")
    )
    assert portfolio.positions["TEST-USD"] == Decimal("1")
    assert portfolio.average_cost["TEST-USD"] == Decimal("9")
    assert portfolio.realized_pnl == Decimal("2")
    assert portfolio.fees_paid == Decimal("0.2")
    assert portfolio.net_pnl == Decimal("2.8")
    assert portfolio.gross_pnl == Decimal("3.0")


def test_fill_that_crosses_through_zero_resets_cost_basis() -> None:
    portfolio = Portfolio(Decimal("1000"))
    portfolio.apply_fill("TEST-USD", Side.SELL, Decimal("2"), Decimal("10"))
    portfolio.apply_fill("TEST-USD", Side.BUY, Decimal("3"), Decimal("8"))
    portfolio.update_mark("TEST-USD", Decimal("8"))

    assert portfolio.positions["TEST-USD"] == Decimal("1")
    assert portfolio.average_cost["TEST-USD"] == Decimal("8")
    assert portfolio.realized_pnl == Decimal("4")
    assert portfolio.equity == Decimal("1004")
