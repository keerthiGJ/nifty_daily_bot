#!/usr/bin/env python3
"""Report-only execution checks: spread gate flag + fill confirmation.

PAPER ONLY. These are pure functions (no network, no I/O, no orders).
They NEVER block, resize, or alter a paper trade decision -- callers
only log/attach the returned dict to a journal/event record. Every
report carries ``report_only=True`` and ``blocks_trade=False`` so a
reader can never mistake a flag for a gate that fired.

Idea source (reimplemented cleanly, no code copied):
https://github.com/DoRmAmMu1997/My-Algo-Trading-Code
(pre-trade spread check + post-fill confirmation concepts).

Context (Keerthi's bots, 2026-12-22): measured NIFTY ATM spread
median Rs.9.75/lot round-trip, p90 Rs.13/lot. The default WIDE
threshold below (Rs.26/lot round-trip, ~2x p90) is a *reporting*
line only; changing it changes no rule. Prior lessons honoured:
fixed-strike pinning is mandatory, expiry/strike/premium are verified
against the actual contract before any P&L is shown, and an
unresolved quote is never turned into a fake close -- here that maps
to MISSING / MISSING_QUOTE flags, never an invented price.
"""
import math

# ~2x the measured p90 ATM round-trip spread (Rs.13/lot, 2026-12-22).
DEFAULT_WIDE_THRESHOLD_RS_PER_LOT = 26.0
DEFAULT_LOT_SIZE = 65
# Premium tolerance in points for fill confirmation (report-only).
DEFAULT_SLIPPAGE_TOLERANCE_PTS = 1.0

_OPTION_TYPE_ALIASES = {
    "CE": "CALL", "CALL": "CALL", "C": "CALL",
    "PE": "PUT", "PUT": "PUT", "P": "PUT",
}


def _num(value):
    """Finite float or None. Bools/strings/NaN/inf are not numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _lot(lot_size):
    lot = _num(lot_size)
    return lot if lot is not None and lot > 0 else None


def spread_gate_report(bid, ask, lot_size=DEFAULT_LOT_SIZE,
                       threshold_rs=DEFAULT_WIDE_THRESHOLD_RS_PER_LOT):
    """Classify a bid/ask quote. Report-only; never blocks a trade.

    Flags: OK | WIDE | INVALID_CROSSED | MISSING.
    ``roundtrip_rs_per_lot`` = spread_pts * lot_size (buy at ask,
    sell at bid costs roughly one full spread per lot).
    """
    lot = _lot(lot_size)
    threshold = _num(threshold_rs)
    if threshold is None or threshold < 0:
        threshold = DEFAULT_WIDE_THRESHOLD_RS_PER_LOT
    b, a = _num(bid), _num(ask)
    report = {
        "check": "spread_gate", "report_only": True,
        "blocks_trade": False, "bid": b, "ask": a,
        "lot_size": lot, "threshold_rs_per_lot": threshold,
        "spread_pts": None, "mid": None, "spread_pct_mid": None,
        "half_spread_rs_per_lot": None,
        "roundtrip_rs_per_lot": None,
    }
    if b is None or a is None:
        report.update(flag="MISSING",
                      reason="bid and/or ask missing or non-numeric; "
                             "spread is NOT assumed zero")
        return report
    if b <= 0 or a <= 0 or b >= a:
        report.update(flag="INVALID_CROSSED",
                      reason="crossed/locked or non-positive quote; "
                             "never usable as a fill price")
        return report
    spread = a - b
    mid = (a + b) / 2.0
    roundtrip = spread * lot if lot is not None else None
    report.update(
        spread_pts=round(spread, 4), mid=round(mid, 4),
        spread_pct_mid=round(100.0 * spread / mid, 4),
        half_spread_rs_per_lot=(round(spread / 2.0 * lot, 2)
                                if lot is not None else None),
        roundtrip_rs_per_lot=(round(roundtrip, 2)
                              if roundtrip is not None else None))
    # Compare in rounded Rs (money), so 0.4pts*65 is exactly Rs.26,
    # not 26.000000000000004 from float subtraction.
    if roundtrip is not None and round(roundtrip, 2) > threshold:
        report.update(flag="WIDE",
                      reason="round-trip spread above reporting "
                             "threshold (flag only, trade not blocked)")
    else:
        report.update(flag="OK",
                      reason="round-trip spread within reporting "
                             "threshold" if roundtrip is not None else
                             "quote valid; lot size invalid so Rs/lot "
                             "not computed")
    return report


def _contract_field(contract, *names):
    if not isinstance(contract, dict):
        return None
    for name in names:
        if contract.get(name) is not None:
            return contract[name]
    return None


def _norm_option_type(value):
    if not isinstance(value, str):
        return None
    return _OPTION_TYPE_ALIASES.get(value.strip().upper())


def fill_confirmation_report(expected_contract, quoted_contract,
                             expected_premium, fill_premium,
                             tolerance=DEFAULT_SLIPPAGE_TOLERANCE_PTS,
                             lot_size=DEFAULT_LOT_SIZE):
    """Confirm a (paper) fill matches the intended contract/premium.

    Contracts are dicts like live_premium.contract_identity():
    {strike, expiry, option_type (CALL/PUT or CE/PE), security_id?}.
    ``tolerance`` is premium points; |fill-expected| above it flags
    SLIPPAGE_HIGH. Flags: CONFIRMED | MISMATCH_STRIKE |
    MISMATCH_EXPIRY | MISMATCH_OPTION_TYPE | SLIPPAGE_HIGH |
    MISSING_QUOTE. Report-only; never blocks or reprices a trade.
    A missing quote is reported, never replaced by a neighbour.
    """
    tol = _num(tolerance)
    if tol is None or tol < 0:
        tol = DEFAULT_SLIPPAGE_TOLERANCE_PTS
    lot = _lot(lot_size)
    exp_prem, fill_prem = _num(expected_premium), _num(fill_premium)
    report = {
        "check": "fill_confirmation", "report_only": True,
        "blocks_trade": False,
        "expected_contract": (dict(expected_contract)
                              if isinstance(expected_contract, dict)
                              else None),
        "quoted_contract": (dict(quoted_contract)
                            if isinstance(quoted_contract, dict)
                            else None),
        "expected_premium": exp_prem, "fill_premium": fill_prem,
        "tolerance_pts": tol, "slippage_pts": None,
        "slippage_rs_per_lot": None,
    }
    if not isinstance(quoted_contract, dict) or fill_prem is None \
            or fill_prem <= 0:
        report.update(flag="MISSING_QUOTE",
                      reason="no quoted contract and/or no valid fill "
                             "premium; unresolved, never a fake fill")
        return report
    if not isinstance(expected_contract, dict) or exp_prem is None \
            or exp_prem <= 0:
        report.update(flag="MISSING_QUOTE",
                      reason="expected contract/premium incomplete; "
                             "confirmation impossible, not assumed")
        return report

    exp_strike = _num(_contract_field(expected_contract, "strike"))
    got_strike = _num(_contract_field(quoted_contract, "strike"))
    if exp_strike is None or got_strike is None:
        report.update(flag="MISSING_QUOTE",
                      reason="strike missing on expected or quoted "
                             "contract; identity unverifiable")
        return report
    if exp_strike != got_strike:
        report.update(flag="MISMATCH_STRIKE",
                      reason=f"expected strike {exp_strike:g}, "
                             f"quoted {got_strike:g}")
        return report

    exp_type = _norm_option_type(_contract_field(
        expected_contract, "option_type", "type", "side"))
    got_type = _norm_option_type(_contract_field(
        quoted_contract, "option_type", "type", "side"))
    if exp_type is not None and got_type is not None \
            and exp_type != got_type:
        report.update(flag="MISMATCH_OPTION_TYPE",
                      reason=f"expected {exp_type}, quoted {got_type}")
        return report

    exp_expiry = _contract_field(expected_contract, "expiry")
    got_expiry = _contract_field(quoted_contract, "expiry")
    if exp_expiry is not None and got_expiry is not None \
            and str(exp_expiry) != str(got_expiry):
        report.update(flag="MISMATCH_EXPIRY",
                      reason=f"expected expiry {exp_expiry}, "
                             f"quoted {got_expiry}")
        return report
    if exp_expiry is None or got_expiry is None:
        # Strike/type/premium can still be checked, but say plainly
        # that expiry was not part of the confirmation.
        report["expiry_checked"] = False
    else:
        report["expiry_checked"] = True

    slippage = fill_prem - exp_prem
    report.update(
        slippage_pts=round(slippage, 4),
        slippage_rs_per_lot=(round(slippage * lot, 2)
                             if lot is not None else None))
    if abs(slippage) > tol:
        report.update(flag="SLIPPAGE_HIGH",
                      reason="|fill-expected| premium above reporting "
                             "tolerance (flag only)")
    else:
        report.update(flag="CONFIRMED",
                      reason="strike/type/expiry match and premium "
                             "within tolerance")
    return report


def execution_checks_report(bid=None, ask=None, expected_contract=None,
                            quoted_contract=None, expected_premium=None,
                            fill_premium=None,
                            lot_size=DEFAULT_LOT_SIZE,
                            threshold_rs=DEFAULT_WIDE_THRESHOLD_RS_PER_LOT,
                            tolerance=DEFAULT_SLIPPAGE_TOLERANCE_PTS,
                            basis=None):
    """Both checks in one attach-to-journal dict. Never raises on
    bad market data -- bad data is exactly what the flags report."""
    return {
        "report_only": True, "blocks_trade": False,
        "basis": basis,
        "spread": spread_gate_report(bid, ask, lot_size, threshold_rs),
        "fill_confirmation": fill_confirmation_report(
            expected_contract, quoted_contract, expected_premium,
            fill_premium, tolerance, lot_size),
    }


def depth_gate_report(side, bid_depth_qty=None, ask_depth_qty=None,
                      required_qty=None):
    """Apex idea, reimplemented: depth-vs-required flag. Report-only.
    Flags: OK | THIN_DEPTH | MISSING_DEPTH. Never blocks."""
    s = str(side).upper() if side else ""
    avail = _num(ask_depth_qty if s in ("BUY", "B") else bid_depth_qty)
    req = _num(required_qty)
    report = {"check": "depth_gate", "report_only": True,
              "blocks_trade": False, "side": s or None,
              "available_qty": avail, "required_qty": req}
    if avail is None or req is None or req <= 0 or s not in ("BUY", "B", "SELL", "S"):
        report.update(flag="MISSING_DEPTH",
                      reason="depth/required/side missing; depth NOT assumed sufficient")
    elif avail < req:
        report.update(flag="THIN_DEPTH",
                      reason="visible depth below required qty (flag only)")
    else:
        report.update(flag="OK", reason="visible depth covers required qty")
    return report


def fill_tca_report(side, reference_price=None, fill_price=None, quantity=None):
    """Apex idea, reimplemented: fill slippage TCA. Report-only.
    Positive slippage = worse than reference. Flags:
    OK | SLIPPAGE_HIGH | MISSING. Never blocks."""
    s = str(side).upper() if side else ""
    ref, fill, qty = _num(reference_price), _num(fill_price), _num(quantity)
    report = {"check": "fill_tca", "report_only": True,
              "blocks_trade": False, "side": s or None,
              "reference_price": ref, "fill_price": fill, "quantity": qty,
              "slippage_pts": None, "slippage_bps": None, "slippage_rs": None}
    if ref is None or fill is None or ref <= 0 or fill <= 0 or s not in ("BUY", "B", "SELL", "S"):
        report.update(flag="MISSING",
                      reason="reference/fill/side missing; slippage NOT assumed zero")
        return report
    slip = (fill - ref) if s in ("BUY", "B") else (ref - fill)
    report.update(slippage_pts=round(slip, 4),
                  slippage_bps=round(slip / ref * 10000, 2),
                  slippage_rs=(round(slip * qty, 2) if qty and qty > 0 else None),
                  flag="SLIPPAGE_HIGH" if slip > DEFAULT_SLIPPAGE_TOLERANCE_PTS else "OK",
                  reason="adverse slippage above tolerance (flag only)"
                  if slip > DEFAULT_SLIPPAGE_TOLERANCE_PTS else "within tolerance")
    return report


def vix_rank_report(closes, window=252):
    """Apex idea, reimplemented: VIX rank252 fail-closed. Report-only.
    Fewer than window+1 closes -> UNAVAILABLE, rank None (never guessed).
    Caller decides; this function blocks nothing."""
    vals = [_num(c) for c in closes] if isinstance(closes, (list, tuple)) else []
    vals = [v for v in vals if v is not None and v > 0]
    report = {"check": "vix_rank252", "report_only": True,
              "blocks_trade": False, "window": window,
              "closes_available": len(vals), "vix_rank": None}
    if len(vals) < window + 1:
        report.update(flag="UNAVAILABLE",
                      reason="insufficient VIX history; fail-closed, rank not guessed")
        return report
    hist, last = vals[-(window + 1):-1], vals[-1]
    report.update(flag="OK", vix_rank=round(100 * sum(1 for v in hist if v < last) / window, 2),
                  reason="rank of latest close within prior window")
    return report

# --- Journal integrity (2026-12-22 gaps, all bots) ---
import hashlib as _hashlib, pathlib as _pathlib
def journal_integrity_report(paths):
    """sha256 + size per journal file; missing labelled, never fake."""
    out = {}
    for p in paths:
        fp = _pathlib.Path(p)
        if not fp.is_file():
            out[str(p)] = {"status": "MISSING"}
        else:
            out[str(p)] = {"status": "OK", "bytes": fp.stat().st_size,
                           "sha256": _hashlib.sha256(fp.read_bytes()).hexdigest()}
    return {"report_only": True, "blocks_trade": False, "files": out}
