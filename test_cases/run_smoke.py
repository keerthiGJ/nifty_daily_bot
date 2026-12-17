"""Smoke runner: compile + unit tests + security checks."""
import subprocess, sys, pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent

def run(cmd):
    print(">>", " ".join(cmd))
    r = subprocess.run(cmd, cwd=ROOT)
    return r.returncode

rc = 0
rc |= run([sys.executable, "-m", "compileall", "-q", "bot", "backtest_bot", "tests", "scripts"])
rc |= run([sys.executable, "-m", "unittest", "discover", "-s", "tests"])

# Security: .env must be gitignored
gi = (ROOT / ".gitignore").read_text()
for pat in (".env", "bot_state*.json", "trades_journal.csv*"):
    if pat not in gi:
        print("SEC FAIL: missing gitignore pattern", pat); rc = 1

# Security: UI binds localhost only
ui = (ROOT / "bot" / "ui.py").read_text()
if "0.0.0.0" in ui:
    print("SEC FAIL: ui binds 0.0.0.0"); rc = 1

print("SMOKE RESULT:", "PASS" if rc == 0 else "FAIL")
sys.exit(rc)
