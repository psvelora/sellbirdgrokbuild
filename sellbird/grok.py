"""Grok adapter — Sellbird's brain on your Grok subscription.

Uses the OAuth session from the Grok Build CLI (``~/.grok/auth.json``) and
calls xAI's subscription chat proxy (``cli-chat-proxy.grok.com``). That draws
from your SuperGrok / X Premium+ / Grok Build weekly pool — not API token
billing. Run ``grok login --device-auth`` or ``sellbird grok login`` once.

``XAI_API_KEY`` is intentionally not used here; it bills separately from your
subscription (same rule as the official ``grok`` CLI).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

import httpx

from sellbird import grok_auth

logger = logging.getLogger("sellbird.grok")

SUBSCRIPTION_API_BASE = "https://cli-chat-proxy.grok.com/v1"
CHAT_URL = f"{SUBSCRIPTION_API_BASE}/chat/completions"
MODELS_URL = f"{SUBSCRIPTION_API_BASE}/models"
DEFAULT_MODEL = "grok-4-1-fast-non-reasoning"
# CLI proxy gates on a recent Grok CLI client identity (see shunt m6-xai-provider).
GROK_CLIENT_VERSION = "1.0.46"
REQUEST_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=10.0, pool=10.0)


class GrokError(Exception):
    """Grok call failed. ``kind`` groups errors for pause/retry behaviour."""

    def __init__(self, message: str, *, kind: str = "setup", retryable: bool = False):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable


@dataclass
class GrokResult:
    text: str
    model: str
    duration_ms: int
    usage: dict = field(default_factory=dict)
    request_id: str = ""


def _subscription_headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "x-xai-token-auth": "xai-grok-cli",
        "x-grok-client-identifier": "grok-shell",
        "x-grok-client-version": GROK_CLIENT_VERSION,
    }


class GrokClient:
    """Subscription-backed Grok chat completions for Sellbird agents."""

    def __init__(self, model: str = ""):
        self.model = (model or "").strip() or DEFAULT_MODEL

    def fingerprint(self) -> str:
        return grok_auth.fingerprint()

    async def preflight(self) -> None:
        token = await asyncio.to_thread(grok_auth.get_access_token)
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
                resp = await client.get(
                    MODELS_URL,
                    headers=_subscription_headers(token),
                )
        except httpx.HTTPError as e:
            raise GrokError(
                f"Could not reach the Grok subscription API ({type(e).__name__}).",
                kind="setup",
                retryable=True,
            ) from e
        if resp.status_code in {401, 403}:
            raise GrokError(
                "Grok subscription session was rejected. Run "
                "`sellbird grok login` or `grok login --device-auth`.",
                kind="auth",
            )
        if resp.status_code == 426:
            raise GrokError(
                "Grok CLI client version is too old for the subscription proxy. "
                "Upgrade the Grok Build CLI, then try again.",
                kind="setup",
            )
        if resp.status_code >= 400:
            raise GrokError(
                f"Grok subscription preflight failed (HTTP {resp.status_code}).",
                kind="setup",
                retryable=resp.status_code >= 500,
            )
        try:
            payload = resp.json()
        except ValueError as e:
            raise GrokError("Grok models response was not JSON.", kind="setup") from e
        models = {
            str(m.get("id") or "")
            for m in (payload.get("data") or [])
            if isinstance(m, dict)
        }
        if models and self.model not in models:
            sample = ", ".join(sorted(models)[:8])
            raise GrokError(
                f"Model {self.model!r} is not on your Grok subscription. "
                f"Set brain.model to one of: {sample}{'…' if len(models) > 8 else ''}.",
                kind="setup",
            )

    async def run(
        self,
        prompt: str,
        *,
        timeout: float,
        skip_if=None,
    ) -> GrokResult:
        if skip_if:
            reason = skip_if()
            if reason:
                raise GrokError(reason, kind="paused")

        try:
            access_token = await asyncio.to_thread(grok_auth.get_access_token)
        except grok_auth.GrokAuthError as e:
            raise GrokError(str(e), kind=e.kind) from e

        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
                resp = await asyncio.wait_for(
                    client.post(
                        CHAT_URL,
                        headers=_subscription_headers(access_token),
                        json=body,
                    ),
                    timeout=timeout,
                )
        except asyncio.TimeoutError as e:
            raise GrokError(
                f"Grok call timed out after {int(timeout)}s.",
                kind="timeout",
                retryable=True,
            ) from e
        except httpx.HTTPError as e:
            raise GrokError(
                f"Grok HTTP error ({type(e).__name__}).",
                kind="network",
                retryable=True,
            ) from e

        duration_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code in {401, 403}:
            raise GrokError(
                "Grok subscription session expired or is not entitled. "
                "Run `sellbird grok login`.",
                kind="auth",
            )
        if resp.status_code == 429:
            raise GrokError(
                "Grok subscription rate limit reached; try again later.",
                kind="usage_limit",
                retryable=True,
            )
        if resp.status_code >= 400:
            detail = resp.text[:300]
            raise GrokError(
                f"Grok subscription API error HTTP {resp.status_code}: {detail}",
                kind="api",
                retryable=resp.status_code >= 500,
            )

        try:
            payload = resp.json()
        except ValueError as e:
            raise GrokError("Grok response was not JSON.", kind="api", retryable=True) from e

        choices = payload.get("choices") or []
        message = choices[0].get("message") if choices else {}
        text = str((message or {}).get("content") or "")
        usage_raw = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        usage = {
            "input_tokens": int(usage_raw.get("prompt_tokens") or 0),
            "output_tokens": int(usage_raw.get("completion_tokens") or 0),
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "cost_usd": 0.0,
        }
        model = str(payload.get("model") or self.model)
        request_id = str(payload.get("id") or "")
        return GrokResult(
            text=text,
            model=model,
            duration_ms=duration_ms,
            usage=usage,
            request_id=request_id,
        )


class GrokQuotaClient:
    """Subscription pool has no OAuth gauge here; callers use call counts."""

    async def get_utilization(self):
        return None

    def invalidate(self) -> None:
        return None