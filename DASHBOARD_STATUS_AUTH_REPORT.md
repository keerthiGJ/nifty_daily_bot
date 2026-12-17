# Dashboard Status Auth Report

- /api/status returns 401 when DASHBOARD_TOKEN set and no/invalid token.
- Valid current and previous tokens accepted via X-Dashboard-Token.
- Query-string token no longer accepted.