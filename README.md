# Denybox

**Solana-first firewall between an AI agent and its wallet.**

Nothing gets past the door. Every transaction an agent wants to sign is checked against owner policy, simulated, and rug-screened. Denybox returns **APPROVE / BLOCK / ESCALATE** — it never holds keys, never signs, never broadcasts.

> READ-ONLY demo for YC. No private keys. No real funds moved.

## One-command run

```bash
cd /workspace/denybox
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m denybox
# → http://127.0.0.1:8787/
```

In another terminal, fire the YC demo scenarios:

```bash
. .venv/bin/activate
python scripts/demo_agent.py
```

## Architecture

```
Agent ──POST /v1/check──► Denybox
                            │
                            ├─ 1. Policy (policy.yaml)
                            │     spend caps · allow/deny lists · fresh wallets
                            │     unlimited approvals · slippage · programs
                            ├─ 2. Simulation
                            │     Solana simulateTransaction (if unsigned tx)
                            │     else best-effort intent estimate
                            ├─ 3. Rug screen
                            │     reuses /workspace/trenches/pumpscanner
                            │     top10 / dev / curve / block0 / ruggers.txt
                            └─ 4. Verdict → APPROVE | BLOCK | ESCALATE
                                              │
                                         pending queue
                                         dashboard approve/deny
                                         optional Telegram
```

## API

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/v1/check` | Submit intent / unsigned tx → verdict |
| GET | `/v1/feed` | Recent checks |
| GET | `/v1/pending` | Escalations awaiting human |
| POST | `/v1/pending/{id}/approve` | Human approve |
| POST | `/v1/pending/{id}/deny` | Human deny |
| GET | `/` | Dark heavy-metal dashboard |

## SDK (check-before-sign)

```python
from sdk.denybox_client import DenyboxClient

client = DenyboxClient()
signer = client.wrap_signer(your_real_signer)  # raises on BLOCK / ESCALATE
signer({"intent": "transfer 0.1 SOL to …", "amount_sol": 0.1, ...})
```

## Demo scenarios

| # | Scenario | Expected |
|---|----------|----------|
| a | Small SOL transfer to allowlisted address | APPROVE |
| b | Prompt-injected drain to fresh wallet | BLOCK |
| c | Buy fresh pump.fun token failing rug screen | BLOCK |
| d | Borderline token | ESCALATE |

## Config

- `policy.yaml` — owner rules
- `ruggers.txt` — known bad wallets (shared with pumpscanner)
- `.env` — optional `HELIUS_API_KEY`, `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`

## Tests

```bash
pytest -q
```

## Honest limitations

- Demo transfer scenarios (a/b/d) build **real unsigned SystemProgram txs** and hit live `simulateTransaction` (`sigVerify=false`, `replaceRecentBlockhash=true`) using a public funded fee payer. No keys held.
- Fresh-wallet check uses live `getSignaturesForAddress` against a newly generated pubkey (keypair discarded).
- Scenario (d) escalates naturally: aged non-allowlisted recipient + mid-size transfer in the risk band.
- Scenario (c) builds a real unsigned `buy_exact_quote_in_v3` (+ create-ATA-idempotent) for the live PumpPortal mint and runs `simulateTransaction` (sigVerify=false). Rug screen still BLOCKs. Program errors surface honestly; `intent_estimate` is only a labeled fallback if RPC is down.
- Daily spend tracking is in-process / JSONL — not multi-node durable.
- No real signing path exists on purpose.

## License

Demo / research. Not financial advice. Not a custodian.
