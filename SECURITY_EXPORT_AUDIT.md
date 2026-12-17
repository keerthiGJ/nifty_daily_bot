# Security Export Audit

- .env is not tracked by git.
- No hardcoded Dhan or dashboard secrets in tracked source.
- Secrets read from environment only.
- Dashboard token optional and compared with hmac.compare_digest.
- No real broker orders placed; LIVE_TRADING remains false.