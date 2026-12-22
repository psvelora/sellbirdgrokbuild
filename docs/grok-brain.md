# Grok brain (this fork)

Sellbird's default brain runs on your **Claude** or **ChatGPT (Codex)** subscription.
This fork adds **`brain.provider: grok`**, which calls the [xAI API](https://docs.x.ai)
with a normal API key.

## Setup

1. Create an API key at [console.x.ai](https://console.x.ai).
2. Add to `.env`:

   ```bash
   XAI_API_KEY=your-key-here
   ```

3. In `sellbird.yaml` (or `sellbird.local.yaml`):

   ```yaml
   brain:
     provider: grok
     model: grok-4-1-fast-non-reasoning   # optional; this is the default
   ```

4. Check readiness (no model call):

   ```bash
   sellbird status --check
   ```

## Behaviour

- Each agent step is one **chat completion** with **no tools** (same idea as Sellbird's
  isolated Codex runtime: untrusted prospect/web text must not get shell or MCP).
- There is **no** automatic fallback to Claude or Codex if Grok fails.
- Usage appears in the dashboard Usage tab and in `sellbird usage`; daily call counts
  are tracked per provider like Claude and Codex.
- Subscription quota gauges are not available for API keys; Sellbird falls back to
  `usage.max_daily_calls` / `max_daily_claude_percent` style limits for the active provider.

## Costs

xAI bills per token. Sellbird records token usage from API responses and estimates
cost on the Usage tab using published list rates when the API does not return price.