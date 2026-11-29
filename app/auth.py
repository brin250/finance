"""Optional passcode protection.

Set FINANCE_PASSCODE to require a passcode before the API will answer. When it
is unset the app behaves exactly as before (no auth), which is fine while it
only listens on localhost. Any setup where the phone can reach it — LAN, a
tunnel, a deployed host — should set it.

The scheme is deliberately small: one shared passcode, an HMAC-signed cookie,
and a lockout that makes brute force impractical. There are no user accounts
because there is exactly one user.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass, field

COOKIE_NAME = "finance_session"
SESSION_DAYS = int(os.environ.get("FINANCE_SESSION_DAYS", "30"))

# Paths reachable without a session: the shell, its assets, and login itself.
PUBLIC_PATHS = {"/", "/api/login", "/api/auth/status", "/api/health",
                "/favicon.ico", "/manifest.webmanifest", "/sw.js"}
PUBLIC_PREFIXES = ("/static/",)


def passcode() -> str | None:
    code = os.environ.get("FINANCE_PASSCODE", "").strip()
    return code or None


def enabled() -> bool:
    return passcode() is not None


def _secret() -> bytes:
    """Signing key: explicit if given, else derived so restarts keep sessions."""
    explicit = os.environ.get("FINANCE_SECRET", "").strip()
    if explicit:
        return explicit.encode()
    return hashlib.sha256(f"finance-tracker:{passcode()}".encode()).digest()


def issue_token() -> str:
    expiry = str(int(time.time()) + SESSION_DAYS * 86400)
    sig = hmac.new(_secret(), expiry.encode(), hashlib.sha256).digest()
    raw = f"{expiry}.{base64.urlsafe_b64encode(sig).decode().rstrip('=')}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def valid_token(token: str | None) -> bool:
    if not token:
        return False
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
        expiry, sig = raw.split(".", 1)
        expected = hmac.new(_secret(), expiry.encode(), hashlib.sha256).digest()
        expected_b64 = base64.urlsafe_b64encode(expected).decode().rstrip("=")
        if not hmac.compare_digest(sig, expected_b64):
            return False
        return int(expiry) > time.time()
    except Exception:
        return False


def check_passcode(candidate: str) -> bool:
    expected = passcode()
    if expected is None:
        return True
    return hmac.compare_digest(candidate.strip().encode(), expected.encode())


@dataclass
class Throttle:
    """Slows repeated wrong guesses so a short passcode is still safe."""
    max_attempts: int = 5
    window: int = 300          # count failures within 5 minutes
    lockout: int = 300         # then refuse for 5 minutes
    failures: dict = field(default_factory=dict)

    def locked_for(self, key: str) -> int:
        entry = self.failures.get(key)
        if not entry:
            return 0
        count, last = entry
        if count < self.max_attempts:
            return 0
        remaining = int(self.lockout - (time.time() - last))
        return max(remaining, 0)

    def record_failure(self, key: str) -> None:
        count, last = self.failures.get(key, (0, 0.0))
        if time.time() - last > self.window:
            count = 0
        self.failures[key] = (count + 1, time.time())

    def reset(self, key: str) -> None:
        self.failures.pop(key, None)


throttle = Throttle()


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def new_secret_suggestion() -> str:
    return secrets.token_urlsafe(24)
