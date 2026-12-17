# Security Test Results

- `tests/test_ui.py`: 54 passed (includes 6 new dashboard security tests).
- Full suite: 527 passed, 1 skipped.
- Scenarios: missing token 401, invalid token 401, valid token 200, rotation
  accepted, bad origin 403, GET cannot start.