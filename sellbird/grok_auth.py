"""Grok subscription login (SuperGrok / X Premium+ / Grok Build).

Reads the same session the official ``grok`` CLI stores in ``~/.grok/auth.json``,
or credentials from ``sellbird grok login`` (OAuth device-code flow). Refreshes
rotating refresh tokens the way the CLI does. API keys are not used on this path.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger("sellbird.grok_auth")

ISSUER = "https://auth.x.ai"
DEVICE_CODE_URL = f"{ISSUER}/oauth2/device/code"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
CLIENT_ID = "b1a00492-073a-47ea-816f-4c329264a828"
SCOPE = (
    "openid profile email offline_access grok-cli:access api:access "
    "conversations:read conversations:write"
)

REFRESH_SKEW_SECONDS = 300
SHORT_TOKEN_SKEW_SECONDS = 120

_lock = threading.Lock()


class GrokAuthError(Exception):
    def __init__(self, message: str, *, kind: str = "auth", relogin: bool = False):
        super().__init__(message)
        self.kind = kind
        self.relogin = relogin


def grok_home() -> Path:
    raw = os.environ.get("GROK_HOME", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".grok"


def auth_file_path() -> Path:
    return grok_home() / "auth.json"


def _jwt_exp(access_token: str) -> float | None:
    parts = access_token.split(".")
    if len(parts) < 2:
        return None
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
        exp = claims.get("exp")
        return float(exp) if isinstance(exp, (int, float)) else None
    except Exception:
        return None


def _normalize_tokens(raw: dict[str, Any]) -> dict[str, Any]:
    if raw.get("access_token"):
        return dict(raw)
    for key in ("tokens", "session", "oauth", "credentials"):
        nested = raw.get(key)
        if isinstance(nested, dict) and nested.get("access_token"):
            return dict(nested)
    raise GrokAuthError(
        f"{auth_file_path()} does not contain an access_token.",
        kind="auth",
        relogin=True,
    )


def load_stored_tokens() -> dict[str, Any] | None:
    path = auth_file_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise GrokAuthError(f"Could not read {path}: {e}", kind="auth") from e
    if not isinstance(raw, dict):
        return None
    try:
        tokens = _normalize_tokens(raw)
    except GrokAuthError:
        return None
    if not str(tokens.get("access_token", "")).strip():
        return None
    tokens.setdefault("token_endpoint", f"{ISSUER}/oauth2/token")
    tokens.setdefault("obtained_at", time.time())
    return tokens


def save_tokens(tokens: dict[str, Any]) -> None:
    path = auth_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token", ""),
        "id_token": tokens.get("id_token", ""),
        "token_type": tokens.get("token_type", "Bearer"),
        "expires_in": tokens.get("expires_in"),
        "obtained_at": tokens.get("obtained_at", time.time()),
        "token_endpoint": tokens.get("token_endpoint", f"{ISSUER}/oauth2/token"),
        "last_refresh": datetime.now(timezone.utc).isoformat(),
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


def _needs_refresh(tokens: dict[str, Any]) -> bool:
    access = str(tokens.get("access_token", ""))
    exp = _jwt_exp(access)
    if exp is None:
        obtained = tokens.get("obtained_at")
        expires_in = tokens.get("expires_in")
        if isinstance(obtained, (int, float)) and isinstance(expires_in, (int, float)):
            exp = float(obtained) + float(expires_in)
        else:
            return False
    remaining = exp - time.time()
    skew = SHORT_TOKEN_SKEW_SECONDS if remaining <= 45 * 60 else REFRESH_SKEW_SECONDS
    return remaining <= skew


def _discover_token_endpoint(timeout: float = 15.0) -> str:
    try:
        resp = httpx.get(DISCOVERY_URL, timeout=timeout, headers={"Accept": "application/json"})
        resp.raise_for_status()
        endpoint = str(resp.json().get("token_endpoint", "") or "").strip()
    except Exception as e:
        raise GrokAuthError(f"xAI OIDC discovery failed: {e}", kind="setup") from e
    if not endpoint.startswith("https://") or ".x.ai" not in endpoint:
        raise GrokAuthError(f"Unexpected xAI token endpoint: {endpoint!r}", kind="setup")
    return endpoint


def refresh_tokens(tokens: dict[str, Any]) -> dict[str, Any]:
    refresh = str(tokens.get("refresh_token", "") or "").strip()
    if not refresh:
        raise GrokAuthError(
            "No refresh token in ~/.grok/auth.json. Run `sellbird grok login` or "
            "`grok login --device-auth`.",
            kind="auth",
            relogin=True,
        )
    endpoint = str(tokens.get("token_endpoint", "") or "").strip() or _discover_token_endpoint()
    resp = httpx.post(
        endpoint,
        data={
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": refresh,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        timeout=20.0,
    )
    if resp.status_code == 403:
        raise GrokAuthError(
            "Your Grok subscription is not authorized for API access on this account "
            "(xAI returned HTTP 403). Check SuperGrok / X Premium+ / Grok Build "
            "entitlement at https://grok.com.",
            kind="auth",
        )
    if resp.status_code in {400, 401}:
        raise GrokAuthError(
            "Grok session expired. Run `sellbird grok login` or `grok login --device-auth`.",
            kind="auth",
            relogin=True,
        )
    if resp.status_code != 200:
        raise GrokAuthError(
            f"Grok token refresh failed (HTTP {resp.status_code}).",
            kind="setup",
            relogin=resp.status_code >= 500,
        )
    payload = resp.json()
    if not payload.get("access_token"):
        raise GrokAuthError("Grok refresh response missing access_token.", kind="auth", relogin=True)
    payload.setdefault("refresh_token", refresh)
    updated = dict(tokens)
    updated.update({
        "access_token": str(payload["access_token"]).strip(),
        "refresh_token": str(payload.get("refresh_token") or refresh).strip(),
        "id_token": str(payload.get("id_token") or tokens.get("id_token") or ""),
        "expires_in": payload.get("expires_in"),
        "obtained_at": time.time(),
        "token_endpoint": endpoint,
    })
    save_tokens(updated)
    return updated


def get_access_token() -> str:
    with _lock:
        tokens = load_stored_tokens()
        if tokens is None:
            raise GrokAuthError(
                "Not signed in to Grok. Run `grok login --device-auth` (Grok Build CLI) "
                "or `sellbird grok login` with a SuperGrok / X Premium+ / Grok Build "
                "subscription.",
                kind="auth",
                relogin=True,
            )
        if _needs_refresh(tokens):
            tokens = refresh_tokens(tokens)
        return str(tokens["access_token"])


def device_login(*, open_browser: bool = True, echo=print) -> None:
    """OAuth device-code login; writes ~/.grok/auth.json."""
    token_endpoint = _discover_token_endpoint()
    with httpx.Client(timeout=30.0, headers={"Accept": "application/json"}) as client:
        resp = client.post(
            DEVICE_CODE_URL,
            data={"client_id": CLIENT_ID, "scope": SCOPE},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if resp.status_code != 200:
            raise GrokAuthError(
                f"Device login failed (HTTP {resp.status_code}): {resp.text[:200]}"
            )
        device = resp.json()
        url = str(device.get("verification_uri_complete") or device["verification_uri"])
        echo("")
        echo("Sign in with the account that has your Grok subscription:")
        echo(f"  Open: {url}")
        if device.get("user_code"):
            echo(f"  Code: {device['user_code']}")
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        interval = max(1, int(device.get("interval", 5)))
        deadline = time.monotonic() + max(1, int(device.get("expires_in", 900)))
        while time.monotonic() < deadline:
            poll = client.post(
                token_endpoint,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": CLIENT_ID,
                    "device_code": device["device_code"],
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if poll.status_code == 200:
                payload = poll.json()
                if not payload.get("access_token") or not payload.get("refresh_token"):
                    raise GrokAuthError("xAI login response missing tokens.")
                save_tokens({
                    "access_token": payload["access_token"],
                    "refresh_token": payload["refresh_token"],
                    "id_token": payload.get("id_token", ""),
                    "expires_in": payload.get("expires_in"),
                    "obtained_at": time.time(),
                    "token_endpoint": token_endpoint,
                })
                echo("Grok subscription login saved to ~/.grok/auth.json")
                return
            try:
                err = str(poll.json().get("error") or "")
            except Exception:
                err = ""
            if err == "authorization_pending":
                time.sleep(interval)
                continue
            if err == "slow_down":
                interval = min(interval + 1, 30)
                time.sleep(interval)
                continue
            raise GrokAuthError(f"Grok device login failed: {err or poll.text[:200]}")
    raise GrokAuthError("Timed out waiting for Grok device login.")


def fingerprint() -> str:
    tokens = load_stored_tokens()
    if not tokens:
        return "logged-out"
    return str(tokens.get("refresh_token", ""))[-12:] or "session"