# Authentication Implementation Report

## Architecture
- Env-based token (DASHBOARD_TOKEN). If unset, auth disabled (backward compat).
- Optional DASHBOARD_TOKEN_PREVIOUS for rotation window.
- Every protected POST checks _auth_ok() (constant-time) and _origin_allowed().
- Token supplied via X-Dashboard-Token header or token query param.
- Browser stores token in sessionStorage; prompts on 401.

## Protected endpoints
- POST /api/start
- POST /api/stop
- (all other POST paths -> 404)

## Token generation
- scripts/generate_dashboard_token.py uses secrets.token_urlsafe(32).