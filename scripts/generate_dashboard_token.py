"""Generate a cryptographically secure dashboard token.

Usage:
    python scripts/generate_dashboard_token.py
Prints a token. Set it as DASHBOARD_TOKEN in .env (do not commit .env).
"""
import secrets


def main() -> None:
    token = secrets.token_urlsafe(32)
    print(token)


if __name__ == "__main__":
    main()