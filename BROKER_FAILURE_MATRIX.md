# Broker Failure Matrix

| Failure | Expected | Tested |
|---|---|---|
| API timeout on place_order | Order rejected, no duplicate | Yes |
| Invalid/empty response | Order rejected | Yes |
| Missing LTP | 0.0, entries blocked | Yes |
| Auth failure / missing quote (LIVE) | spread_ok False | Yes |
| Duplicate BUY on existing activity | Refused | Yes |
| SELL on flat book | Reconciled as sold | Yes |
| UNKNOWN status | Not claimed as fill | Yes |
| State corruption | Restore or safe fresh | Yes |