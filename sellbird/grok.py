"""Grok adapter — Sellbird's brain on the xAI API.

Each turn is one ``/v1/chat/completions`` request with no tools. The operator
sets ``XAI_API_KEY`` in ``.env`` (from https://console.x.ai). Prompts may
contain untrusted prospect or web text; the adapter never enables tool calling.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field

import httpx

logger = logging.getLogger("sellbird.grok")

API_BASE = "https://api.x.ai/v1"
CHAT_URL = f"{API_BASE}/chat/completions"
MODELS_URL = f"{API_BASE}/models"
DEFAULT_MODEL = "grok-4-1-fast-non-reasoning"
# Rough $/1M tokens for dashboard cost rows when the API omits price.
_INPUT_USD_PER_M = 2.0
_OUTPUT_USD_PER_M = 6.0
REQUEST_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=10.0, pool=10.0)


class GrokError(Exception):
    """xAI call failed. ``kind`` groups errors for pause/retry behaviour."""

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


def api_key_from_env() -> str:
    return os.getenv("XAI_API_KEY", "").strip()


class GrokClient:
    """One-shot Grok chat completions for Sellbird agents."""

    def __init__(self, model: str = "", api_key: str | None = None):
        self.model = (model or "").strip() or DEFAULT_MODEL
        self._api_key = (api_key if api_key is not None else api_key_from_env()).strip()

    def fingerprint(self) -> str:
        return self._api_key[-8:] if len(self._api_key) >= 8 else self._api_key

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    async def preflight(self) -> None:
        """Confirm the API key is present and the configured model exists."""
        if not self._api_key:
            raise GrokError(
                "XAI_API_KEY is not set. Add your xAI API key to .env "
                "(https://console.x.ai → API keys).",
                kind="auth",
            )
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
                resp = await client.get(MODELS_URL, headers=self._headers())
        except httpx.HTTPError as e:
            raise GrokError(
                f"Could not reach the xAI API ({type(e).__name__}). Check network.",
                kind="setup",
                retryable=True,
            ) from e
        if resp.status_code == 401:
            raise GrokError("xAI rejected XAI_API_KEY (unauthorized).", kind="auth")
        if resp.status_code >= 400:
            raise GrokError(
                f"xAI API returned HTTP {resp.status_code} during preflight.",
                kind="setup",
                retryable=resp.status_code >= 500,
            )
        try:
            payload = resp.json()
        except ValueError as e:
            raise GrokError("xAI models response was not JSON.", kind="setup") from e
        models = {
            str(m.get("id") or "")
            for m in (payload.get("data") or [])
            if isinstance(m, dict)
        }
        if models and self.model not in models:
            sample = ", ".join(sorted(models)[:8])
            raise GrokError(
                f"Model {self.model!r} is not available on this xAI account. "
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
        if not self._api_key:
            raise GrokError(
                "XAI_API_KEY is not set. Add it to .env before running Sellbird.",
                kind="auth",
            )

        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
                resp = await asyncio.wait_for(
                    client.post(CHAT_URL, headers=self._headers(), json=body),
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
        if resp.status_code == 401:
            raise GrokError("xAI rejected XAI_API_KEY (unauthorized).", kind="auth")
        if resp.status_code == 429:
            raise GrokError(
                "xAI rate limit reached for this API key.",
                kind="usage_limit",
                retryable=True,
            )
        if resp.status_code >= 400:
            detail = resp.text[:300]
            raise GrokError(
                f"xAI API error HTTP {resp.status_code}: {detail}",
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
        in_tok = int(usage_raw.get("prompt_tokens") or 0)
        out_tok = int(usage_raw.get("completion_tokens") or 0)
        cost = (in_tok * _INPUT_USD_PER_M + out_tok * _OUTPUT_USD_PER_M) / 1_000_000
        usage = {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "cost_usd": round(cost, 6),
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
    """No subscription gauge for API keys; callers fall back to call counts."""

    async def get_utilization(self):
        return None

    def invalidate(self) -> None:
        return None