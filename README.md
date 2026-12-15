# Denybox

A read-only firewall for AI agents that hold crypto wallets. Solana first.

Before an agent signs anything, Denybox checks the transaction and returns a verdict:

1. **Owner policy** - spend caps, recipient allow/deny lists, fresh-wallet rules, program allowlist (`policy.yaml`)
2. **Live simulation** - the unsigned transaction runs through Solana `simulateTransaction`, so the check sees what it would actually do
3. **Rug screen** - pump.fun tokens go through a rug filter (holder concentration, creator holdings, curve progress, known ruggers). Optional, see below. Every buy or swap also gets an SPL Token / Token-2022 mint check (permanent delegate, transfer hook, transfer fee, frozen default state, non-transferable, confidential transfer, mint close authority, and live mint or freeze authority). That mint check does not use pumpscanner.
4. **Verdict** - `APPROVE`, `BLOCK`, or `ESCALATE` to a human (dashboard or optional Telegram)

**Read-only by design.** Denybox holds no private keys, signs nothing, and broadcasts nothing. Transactions are simulated with `sigVerify=false`, and the demo uses no real funds. There is no signing code path in this repo. The agent's own signer stays in charge of keys and only signs after Denybox says APPROVE.

```
Agent --POST /v1/check--> Denybox: policy -> simulateTransaction -> rug + token mint screen -> APPROVE | BLOCK | ESCALATE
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

The pump.fun holder filters (part of step 3) use a small read-only helper package, `pumpscanner`, which is **not** part of this repo. It is optional:

- **Without it** (the default after a fresh clone), those holder filters are skipped cleanly. Nothing crashes, verdicts include the note `rug check skipped: pumpscanner not available`, the demo skips scenario C with a clear message, and the one test that needs it is skipped. SPL Token and Token-2022 mint checks still run.
- **With it**, point Denybox at a pumpscanner checkout (or make the package importable) and the holder filters are on, including scenario C:

```bash
export DENYBOX_PUMPSCANNER_PATH=/path/to/pumpscanner
```

Optional config goes in `.env` (see `.env.example`): `HELIUS_API_KEY` for a private Solana RPC, and `TELEGRAM_BOT_TOKEN` plus `TELEGRAM_CHAT_ID` for escalation pings. Without them Denybox uses public RPCs and shows escalations on the dashboard only.

## Token-2022 and SPL mint checks

Every buy or swap that names a mint is screened before the verdict, including when pumpscanner is not installed. Denybox reads the mint with a read-only `getAccountInfo` (`encoding: base64`, `commitment: confirmed`) and decodes the account locally. It does not sign and it does not broadcast.

Classic SPL Token mints are 82 bytes. Token-2022 mints (owner `TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb`) keep that prefix, pad to byte 165, then a 1-byte account type and TLV extensions (`u16` type, `u16` length, value). A recorded `jsonParsed` account is accepted as well.

If the mint cannot be read or decoded, the buy is escalated instead of approved. Set `on_unreadable: block` to block those instead. `on_unreadable` cannot be turned off.

| Check | Policy knob | Default | Verdict reason |
|---|---|---|---|
| Permanent delegate can move or burn holders' tokens | `permanent_delegate` | `block` | names the delegate address |
| Transfer hook | `transfer_hook` | `escalate` | names the hook program; skipped when that program is on `transfer_hook_allowlist` |
| Transfer fee above the cap | `transfer_fee`, `transfer_fee_max_bps` | `escalate`, `100` | states the fee in bps (100 bps = 1%). The higher of the two scheduled fees is used |
| Default account state is frozen | `default_account_state_frozen` | `block` | new token accounts are created frozen |
| Non-transferable | `non_transferable` | `block` | tokens cannot be transferred or sold |
| Confidential transfer | `confidential_transfer` | `escalate` | balances can be hidden |
| Mint close authority | `mint_close_authority` | `escalate` | names the close authority |
| Live freeze authority (SPL Token and Token-2022) | `freeze_authority` | `escalate` | holder accounts can be frozen |
| Live mint authority (SPL Token and Token-2022) | `mint_authority` | `escalate` | supply can be increased |

Each knob is `off`, `warn`, `escalate`, or `block`. `warn` adds a reason and a small risk bump and can still approve. The knobs live under `token_extensions` in `policy.yaml`. The check response includes the same sentences in `reasons` and the decoded fields on `token_screen`.

A live mint or freeze authority is normal for some custodial stablecoins and a bad sign on a mint that is supposed to be renounced. Set those two knobs to `warn` or `off` if this agent should buy those tokens without a human.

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

The tests run offline. Without pumpscanner, the single test that needs it is skipped and the rest pass. Token-2022 cases use fixture mint accounts, so they need neither a network nor pumpscanner.

## Limits

- Demo transfers build real *unsigned* System Program transactions and simulate them on mainnet. Nothing is signed or sent.
- When simulation is unavailable, results are labeled (`sim_source`, `meta.fallback`) instead of silently swapped.
- When a buy's mint account cannot be read or decoded, the verdict escalates (or blocks, if `token_extensions.on_unreadable` is `block`) instead of approving.
- Daily spend tracking is in-process plus a local JSONL file, so it is not multi-node durable.
- Early-stage software. Not financial advice, and not a custodian.
