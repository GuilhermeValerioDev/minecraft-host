"""Optional password auth for the web dashboard.

The password (PBKDF2-hashed) and a session secret live in
``.mchost/web.json``. When a password is set, every route except ``/login``
and ``/static`` requires the session cookie. Binding beyond localhost is
refused while no password is configured (see ``serve.py``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import stat
from pathlib import Path

from ..paths import Layout

WEB_FILE = "web.json"
SESSION_COOKIE = "mchost_session"
ITERATIONS = 200_000


def web_file(layout: Layout) -> Path:
    return layout.state_dir / WEB_FILE


def load_config(layout: Layout) -> dict:
    path = web_file(layout)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(layout: Layout, config: dict) -> None:
    path = web_file(layout)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    tmp.chmod(stat.S_IRUSR | stat.S_IWUSR)
    tmp.replace(path)


def set_password(layout: Layout, password: str) -> None:
    if not password:
        raise ValueError("password cannot be empty")
    config = load_config(layout)
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, ITERATIONS
    )
    config["password_hash"] = f"pbkdf2${salt.hex()}${digest.hex()}"
    config.setdefault("session_secret", secrets.token_hex(32))
    _write(layout, config)


def clear_password(layout: Layout) -> bool:
    config = load_config(layout)
    if "password_hash" not in config:
        return False
    config.pop("password_hash", None)
    _write(layout, config)
    return True


def has_password(layout: Layout) -> bool:
    return bool(load_config(layout).get("password_hash"))


def verify_password(config: dict, password: str) -> bool:
    stored = config.get("password_hash") or ""
    try:
        scheme, salt_hex, digest_hex = stored.split("$", 2)
        if scheme != "pbkdf2":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            ITERATIONS,
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def session_token(config: dict) -> str | None:
    secret = config.get("session_secret")
    if not isinstance(secret, str) or not secret:
        return None
    return hmac.new(secret.encode("utf-8"), b"mchost-session", hashlib.sha256).hexdigest()


def is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1", "[::1]")
