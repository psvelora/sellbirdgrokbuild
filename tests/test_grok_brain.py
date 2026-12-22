"""Grok brain provider: config, preflight, and think path."""

import os
import tempfile

import pytest
import pytest_asyncio
from pydantic import ValidationError

from sellbird.brain import Brain
from sellbird.config import BrainConfig
from sellbird.grok import GrokError, GrokResult
from sellbird.grok_auth import GrokAuthError
from sellbird.state import StateManager


@pytest_asyncio.fixture
async def state():
    with tempfile.TemporaryDirectory() as tmpdir:
        sm = StateManager(os.path.join(tmpdir, "test.db"))
        await sm.init_db()
        yield sm


def test_grok_is_a_valid_brain_provider():
    cfg = BrainConfig(provider="grok", model="grok-4-1-fast-non-reasoning")
    assert cfg.provider == "grok"
    with pytest.raises(ValidationError):
        BrainConfig(provider="openai")


@pytest.mark.asyncio
async def test_grok_think_records_usage(state, monkeypatch):
    calls = []

    async def fake_run(self, prompt, *, timeout, skip_if):
        assert "hello" in prompt
        return GrokResult(
            text='{"ok": true}',
            model="grok-4-1-fast-non-reasoning",
            duration_ms=12,
            usage={
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "cache_creation_tokens": 0,
                "cost_usd": 0.0001,
            },
            request_id="req-1",
        )

    class FakeGrok:
        model = "grok-4-1-fast-non-reasoning"

        def fingerprint(self):
            return "test"

        async def preflight(self):
            return None

        run = fake_run

    brain = Brain(state, BrainConfig(provider="grok"))
    brain.grok = FakeGrok()

    text = await brain.think("say hello")
    assert text == '{"ok": true}'
    assert await state.get_usage_today("grok") == 1
    rows = await state.usage_by_provider(days=1)
    assert rows and rows[0]["provider"] == "grok"


@pytest.mark.asyncio
async def test_grok_preflight_pauses_on_auth(state, monkeypatch):
    class BrokenGrok:
        def fingerprint(self):
            return "x"

        async def preflight(self):
            raise GrokError("bad session", kind="auth")

    brain = Brain(state, BrainConfig(provider="grok"))
    brain.grok = BrokenGrok()
    reason = await brain.preflight()
    assert "bad session" in reason


def test_grok_auth_missing_file(monkeypatch):
    import sellbird.grok_auth as ga

    monkeypatch.setattr(ga, "load_stored_tokens", lambda: None)
    with pytest.raises(GrokAuthError):
        ga.get_access_token()