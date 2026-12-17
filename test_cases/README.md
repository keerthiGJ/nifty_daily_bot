# NIFTY Daily Bot — Test Strategy & Test Cases

Maintained by: QA (senior tester perspective)
Scope: `bot/`, `backtest_bot/`, `scripts/`, `ui`
Baseline: 173 automated tests pass (`python -m unittest discover -s tests`).

## Test levels
- **Unit**: single function/class, no I/O or mocked I/O.
- **Integration**: module + module or module + filesystem/network mock.
- **Functional (E2E-ish)**: bot loop decisions, UI endpoints, journal round-trip.
- **Regression**: bugs already fixed (LTP fallback, PnL sign, duplicate instance, ORB false halt).
- **Boundary/Edge**: zero qty, stale data, empty journal, market closed, expiry.
- **Security**: secrets not logged, .env not committed, path traversal, input validation.
- **Performance**: LTP cache, option chain fetch, UI response, log rotation.
- **Concurrency**: file locks, instance lock, journal writes under load.
- **Data integrity**: journal columns, state backup, migration of old headers.
- **Usability/UI**: running indicator, today vs history, mobile layout.

## Entry criteria
- Code compiles (`python -m compileall -q bot backtest_bot tests scripts`).
- Unit tests for changed module pass.

## Exit criteria
- All P1 test cases pass.
- No open Sev-1/Sev-2 defects.
- Regression suite green.

## How to run automated tests
```
python -m compileall -q bot backtest_bot tests scripts
python -m unittest discover -s tests
```

## Files in this folder
| File | Coverage |
|---|---|
| 01_unit_tests.md | Unit tests per module |
| 02_integration_tests.md | Module integration |
| 03_functional_tests.md | End-to-end behavior |
| 04_regression_tests.md | Fixed bugs |
| 05_boundary_edge_tests.md | Edge cases |
| 06_security_tests.md | Security |
| 07_performance_tests.md | Performance |
| 08_concurrency_tests.md | Concurrency/locking |
| 09_data_integrity_tests.md | Data/state/journal |
| 10_ui_tests.md | UI |
| test_matrix.csv | Traceability (req -> test id) |

## Severity
- S1: trading loss / wrong order / data corruption.
- S2: bot cannot run / wrong PnL display.
- S3: minor UI/cosmetic.
- S4: docs.

## Status legend
- PASS / FAIL / NOT_RUN / BLOCKED / N/A
