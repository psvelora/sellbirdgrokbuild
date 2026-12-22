# Grok brain (this fork)

Sellbird's default brain runs on your **Claude** or **ChatGPT (Codex)** subscription.
This fork adds **`brain.provider: grok`**, which uses your **Grok subscription**
(SuperGrok, X Premium+, or **Grok Build** / The X Subscription)—the same weekly
usage pool as the Grok apps and `grok` CLI—not pay-per-token API billing.

## Setup

1. **Sign in once** (pick one):

   ```bash
   grok login --device-auth    # official Grok Build CLI
   ```

   or

   ```bash
   sellbird grok login         # same OAuth device flow; writes ~/.grok/auth.json
   ```

   Use the account that actually has Grok Build / SuperGrok / X Premium+.

2. In `sellbird.yaml` (or `sellbird.local.yaml`):

   ```yaml
   brain:
     provider: grok
     model: grok-4-1-fast-non-reasoning   # optional; this is the default
   ```

3. Check readiness (lists models; no prompt sent):

   ```bash
   sellbird status --check
   ```

## Behaviour

- Calls go to xAI's **subscription chat proxy** with your OAuth session. No tools,
  MCP, or shell—only the text Sellbird sends, like Claude/Codex isolation for
  untrusted prospect content.
- **`XAI_API_KEY` is not used** on this path. API keys bill on a separate meter;
  mixing them up is how a “included with my plan” workflow becomes API charges
  (same as the official `grok` CLI: session token wins over API key).
- There is **no** fallback to Claude or Codex if Grok fails.
- Usage counters and the Usage tab track calls; token rows are recorded for
  visibility but **cost is $0** on the subscription path (you pay via your plan).

## If login fails

- **HTTP 403 after login:** xAI sometimes gates OAuth API access by tier. Confirm
  your plan includes Grok Build API access; see [xAI docs](https://docs.x.ai) and
  your account at [grok.com](https://grok.com).
- **No `~/.grok/auth.json`:** run `sellbird grok login` again.
- **Cloud / SSH:** always use the device-code flow (`--device-auth`), not browser
  login on the server.

## Optional: API key path

This fork does **not** wire `brain.provider: grok` to `XAI_API_KEY`. For CI-only
API-key use you would need a separate provider or run headless `grok` with an
API key outside Sellbird's brain. Subscription is the intended path for Grok
Build users.