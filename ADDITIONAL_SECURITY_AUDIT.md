# Additional Security Audit

- GET /api/status now requires dashboard auth when token configured.
- Token query-string fallback removed; header only.
- Constant-time comparison preserved.
- Source-only export script with secret scan added.