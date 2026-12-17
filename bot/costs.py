"""Estimated options charges and paper slippage helpers."""
from __future__ import annotations

# NSE NIFTY options intraday statutory/regulatory rates (estimates).
STT_SELL_RATE = 0.001          # 0.1% on premium (sell side)
EXCHANGE_TXN_RATE = 0.0003503  # 0.03503% of premium turnover
SEBI_RATE = 0.000001           # Rs. 10 per crore of turnover
STAMP_BUY_RATE = 0.00003       # 0.003% on premium (buy side)
GST_RATE = 0.18                # 18% on brokerage + txn + SEBI


def estimate_option_charges(
    buy_value: float,
    sell_value: float,
    brokerage_per_order: float = 20.0,
) -> dict[str, float]:
    """Estimate round-trip charges for one options trade (buy + sell)."""
    buy_val = max(0.0, float(buy_value or 0.0))
    sell_val = max(0.0, float(sell_value or 0.0))
    turnover = buy_val + sell_val
    brokerage = max(0.0, float(brokerage_per_order or 0.0)) * 2.0
    stt = sell_val * STT_SELL_RATE
    exchange = turnover * EXCHANGE_TXN_RATE
    sebi = turnover * SEBI_RATE
    stamp = buy_val * STAMP_BUY_RATE
    gst = (brokerage + exchange + sebi) * GST_RATE
    total = brokerage + stt + exchange + sebi + stamp + gst
    return {
        "brokerage": round(brokerage, 2),
        "stt": round(stt, 2),
        "exchange": round(exchange, 2),
        "sebi": round(sebi, 2),
        "stamp": round(stamp, 2),
        "gst": round(gst, 2),
        "total": round(total, 2),
    }


def paper_fill_price(
    ltp: float,
    side: str,
    slippage_points: float = 0.0,
    spread_points: float = 0.0,
    volatility_multiplier: float = 1.0,
) -> float:
    """Apply adverse slippage to a PAPER fill. BUY pays more, SELL gets less.

    Total adverse points = slippage_points + spread_points * volatility_multiplier.
    """
    points = max(0.0, float(slippage_points or 0.0)) + max(0.0, float(spread_points or 0.0)) * max(0.0, float(volatility_multiplier or 1.0))
    if side.upper() == "BUY":
        return round(float(ltp) + points, 2)
    return round(max(0.05, float(ltp) - points), 2)


def net_trade_pnl(
    entry_px: float,
    exit_px: float,
    quantity: int,
    *,
    charges_enabled: bool = True,
    brokerage_per_order: float = 20.0,
) -> tuple[float, float, float]:
    """Return (gross_pnl, charges_total, net_pnl) for one round-trip options trade.

    The bot always BUYs the option (CE for LONG, PE for SHORT), so gross PnL
    is (exit - entry) * qty for both directions.
    """
    qty = max(0, int(quantity))
    gross = round((float(exit_px) - float(entry_px)) * qty, 2)
    if not charges_enabled:
        return gross, 0.0, gross
    charges = estimate_option_charges(float(entry_px) * qty, float(exit_px) * qty, brokerage_per_order)
    total = charges["total"]
    return gross, total, round(gross - total, 2)
