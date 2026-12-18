from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import socket
import struct
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

DHAN_TOKEN_URL = "https://auth.dhan.co/app/generateAccessToken"


def generate_totp(secret: str, timestamp: float | None = None, digits: int = 6, period: int = 30) -> str:
    """Generate a standard 6-digit TOTP code from a base32 secret."""
    raw = (secret or "").strip().replace(" ", "").upper()
    if not raw:
        raise ValueError("TOTP secret is empty.")
    pad = (-len(raw)) % 8
    key = base64.b32decode(raw + "=" * pad, casefold=True)
    counter = int((time.time() if timestamp is None else timestamp) // period)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10 ** digits)).zfill(digits)


AUTO_LOGIN_ENV = "ALLOW_TOTP_AUTO_LOGIN"
AUTO_LOGIN_ACK = "I_UNDERSTAND_THE_RISK"


def totp_auto_login_enabled() -> bool:
    """TOTP auto-login is DISABLED by default.

    Storing PIN + TOTP secret defeats the purpose of 2FA and conflicts with
    SEBI's expectation of a daily user login. It only runs when the owner
    explicitly sets ALLOW_TOTP_AUTO_LOGIN=I_UNDERSTAND_THE_RISK.
    """
    return os.getenv(AUTO_LOGIN_ENV, "").strip() == AUTO_LOGIN_ACK


def renew_access_token(client_id: str, pin: str, totp_secret: str, timeout: float = 10.0) -> str:
    """Ask Dhan for a fresh access token using client id, PIN and TOTP.

    Guarded: raises RuntimeError unless TOTP auto-login was explicitly
    enabled (see totp_auto_login_enabled). Prefer renewing the token
    manually each morning instead of storing PIN/TOTP secret.
    """
    if not totp_auto_login_enabled():
        raise RuntimeError(
            "TOTP auto-login is disabled. Renew the Dhan token manually, or "
            f"set {AUTO_LOGIN_ENV}={AUTO_LOGIN_ACK} if you accept the risk of "
            "storing PIN + TOTP secret (defeats 2FA)."
        )
    totp = generate_totp(totp_secret)
    query = urlencode({"dhanClientId": str(client_id).strip(), "pin": str(pin).strip(), "totp": totp})
    req = urllib.request.Request(
        f"{DHAN_TOKEN_URL}?{query}",
        data=b"",
        headers={"Accept": "application/json"},
        method="POST",
    )
    # Force IPv4: some Windows/Python builds hang on IPv6 resolution.
    _orig_getaddrinfo = socket.getaddrinfo
    def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        return [r for r in _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags) if r[0] == socket.AF_INET]
    socket.getaddrinfo = _ipv4_getaddrinfo
    try:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            raise RuntimeError(f"Dhan token renew HTTP {exc.code}: {detail}") from exc
        except Exception as exc:
            raise RuntimeError(f"Dhan token renew failed: {exc}") from exc
    finally:
        socket.getaddrinfo = _orig_getaddrinfo
    try:
        data = json.loads(body)
    except Exception as exc:
        raise RuntimeError(f"Dhan token renew returned non-JSON: {body[:200]}") from exc
    token = str(data.get("accessToken") or data.get("access_token") or "").strip()
    if not token:
        raise RuntimeError(f"Dhan token renew returned no token: {body[:200]}")
    return token


def write_env_value(env_path: Path, key: str, value: str) -> None:
    """Replace one key in .env (or append it), keeping all other lines."""
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    out: list[str] = []
    found = False
    for line in lines:
        stripped = line.strip()
        if "=" in stripped and not stripped.startswith("#") and stripped.split("=", 1)[0].strip() == key:
            out.append(f"{key}={value}")
            found = True
        else:
            out.append(line)
    if not found:
        out.append(f"{key}={value}")
    tmp = env_path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, env_path)
