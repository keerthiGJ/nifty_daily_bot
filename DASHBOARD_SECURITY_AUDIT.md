# Dashboard Security Audit

## Existing implementation
- Token via DASHBOARD_TOKEN env var (optional; if unset, no auth for localhost compat).
- Origin validation on POST.
- Constant-time compare via hmac.compare_digest.
- Token in sessionStorage (not localStorage).

## Gaps found and fixed
- Origin validation now applied to all POST endpoints (not only start/stop).
- Token rotation support via DASHBOARD_TOKEN_PREVIOUS.
- Secure token generator script added (scripts/generate_dashboard_token.py).
- Token never logged or returned in error messages.

## Remaining limitations
- No HTTPS/TLS termination in app (localhost deployment assumed).
- No automatic token expiry; rotation is manual via env vars.
- No brute-force rate limiting.