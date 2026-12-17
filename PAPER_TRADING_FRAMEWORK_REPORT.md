# Paper-Trading Framework Report

## Design
- Live market data, simulated orders only (LIVE_TRADING=false).
- Every closed trade appended to trades_journal.csv (immutable append).
- Every completed paper session appended to paper_sessions.csv.
- EOD summary includes trades, gross, charges, net, halted reason.
- scripts/paper_session_summary.py reports session count, cumulative PnL,
  win rate, max drawdown.

## Safeguards
- LIVE_TRADING defaults false; ui refuses live if .env has false.
- Paper session summary written only when not live.
- Existing safety: emergency flatten, reconciliation, partial fills, risk limits.

## Not done
- No 20 sessions fabricated; framework awaits real market days.