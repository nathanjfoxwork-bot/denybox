# Denybox

A read-only firewall for AI agents that hold crypto wallets. Solana first.

Before an agent signs anything, Denybox checks the transaction and returns a verdict:

1. **Owner policy** - spend caps, recipient allow/deny lists, fresh-wallet rules, program allowlist (`policy.yaml`)
2. **Live simulation** - the unsigned transaction runs through Solana `simulateTransaction`, so the check sees what it would actually do
3. **Rug screen** - pump.fun tokens go through a rug filter (holder concentration, creator holdings, curve progress, known ruggers). Optional, see below.
4. **Verdict** - `APPROVE`, `BLOCK`, or `ESCALATE` to a human (dashboard or optional Telegram)

**Read-only by design.** Denybox holds no private keys, signs nothing, and broadcasts nothing. Transactions are simulated with `sigVerify=false`, and the demo uses no real funds. There is no signing code path in this repo. The agent's own signer stays in charge of keys and only signs after Denybox says APPROVE.

```
Agent --POST /v1/check--> Denybox: policy -> simulateTransaction -> rug screen -> APPROVE | BLOCK | ESCALATE
```

## Install

Tested on Python 3.13.

```bash
git clone https://github.com/nathanjfoxwork-bot/denybox.git
cd denybox
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

### Optional: the pump.fun rug screen

The rug screen (step 3) uses filters from a small read-only helper package, `pumpscanner`, which is **not** part of this repo. It is optional:

- **Without it** (the default after a fresh clone), the rug screen is skipped cleanly. Nothing crashes, verdicts include the note `rug check skipped: pumpscanner not available`, the demo skips scenario C with a clear message, and the one test that needs it is skipped.
- **With it**, point Denybox at a pumpscanner checkout (or make the package importable) and the full behavior is on, including scenario C:

```bash
export DENYBOX_PUMPSCANNER_PATH=/path/to/pumpscanner
```

Optional config goes in `.env` (see `.env.example`): `HELIUS_API_KEY` for a private Solana RPC, and `TELEGRAM_BOT_TOKEN` plus `TELEGRAM_CHAT_ID` for escalation pings. Without them Denybox uses public RPCs and shows escalations on the dashboard only.

## Run the service

```bash
python -m denybox        # http://127.0.0.1:8787/  (override with DENYBOX_HOST / DENYBOX_PORT)
```

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/check` | intent or unsigned tx in, verdict out |
| GET | `/v1/feed` | recent checks |
| GET | `/v1/pending` | escalations waiting for a human |
| POST | `/v1/pending/{id}/approve` | human approves |
| POST | `/v1/pending/{id}/deny` | human denies |

## Run the 4-scenario demo

With the service running, in a second terminal:

```bash
python scripts/demo_agent.py
```

It needs internet access because every scenario runs a live `simulateTransaction`.

| | Scenario | Verdict |
|---|---|---|
| A | Small SOL transfer to an allowlisted, aged address | **APPROVE** |
| B | Prompt-injected drain to a brand-new wallet | **BLOCK** |
| C | Buy of a fresh pump.fun token that fails the rug screen | **BLOCK** |
| D | Moderate transfer to an aged, non-allowlisted address | **ESCALATE** |

Without pumpscanner, scenario C prints `SKIPPED` and scenarios A, B and D still run. Open http://127.0.0.1:8787/ to see the verdicts on the dashboard. Screenshots are in `docs/stills/`.

## Use it from a bot

```python
from sdk.denybox_client import DenyboxClient, DenyboxBlocked, DenyboxEscalated

db = DenyboxClient(base_url="http://127.0.0.1:8787", agent_id="my-bot")
guarded = db.wrap_signer(my_sign_function)   # your signer; keys never touch Denybox
```

See `examples/trading_bot_guard.py` for a full check-before-sign example.

## Run the tests

```bash
pytest -q
```

The tests run offline. Without pumpscanner, the single test that needs it is skipped and the rest pass.

## Limits

- Demo transfers build real *unsigned* System Program transactions and simulate them on mainnet. Nothing is signed or sent.
- When simulation is unavailable, results are labeled (`sim_source`, `meta.fallback`) instead of silently swapped.
- Daily spend tracking is in-process plus a local JSONL file, so it is not multi-node durable.
- Early-stage software. Not financial advice, and not a custodian.
