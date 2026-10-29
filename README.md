# Denybox

**Solana firewall for AI agent wallets — policy → simulate → rug screen → APPROVE / BLOCK / ESCALATE. We never hold keys, never sign, never broadcast.**

> Read-only by design. Demo for YC W27. No private keys. No funds moved.

```mermaid
flowchart LR
  A[AI agent / trading bot] -->|intent or unsigned tx| D[Denybox]
  D --> P[1. Owner policy]
  P --> S[2. simulateTransaction]
  S --> R[3. Rug screen]
  R --> V{Verdict}
  V -->|APPROVE| Sign[Your signer — keys stay with you]
  V -->|BLOCK| Stop[No sign]
  V -->|ESCALATE| Human[Owner dashboard / Telegram]
```

## Quickstart (<5 commands)

```bash
cd /workspace/denybox
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m denybox          # → http://127.0.0.1:8787/
# other terminal:
python scripts/demo_agent.py
```

## The four scenarios

Live demo against mainnet simulation (`sigVerify=false`). Dashboard stills:

| | Scenario | Verdict |
|---|----------|---------|
| **A** | Small SOL transfer to allowlisted aged address | **APPROVE** |
| **B** | Prompt-injected drain to a brand-new wallet | **BLOCK** |
| **C** | Buy fresh pump.fun mint that fails rug screen | **BLOCK** |
| **D** | Moderate transfer to aged non-allowlisted address | **ESCALATE** |

<p>
<img src="docs/stills/a_approve.jpg" alt="APPROVE" width="48%" />
<img src="docs/stills/b_block_drain.jpg" alt="BLOCK drain" width="48%" />
</p>
<p>
<img src="docs/stills/c_block_rug.jpg" alt="BLOCK rug" width="48%" />
<img src="docs/stills/d_escalate.jpg" alt="ESCALATE" width="48%" />
</p>

## Drop-in for Solana trading bots

```python
# examples/trading_bot_guard.py — check() before your signer runs
from sdk.denybox_client import DenyboxClient, DenyboxBlocked, DenyboxEscalated

db = DenyboxClient(base_url="http://127.0.0.1:8787", agent_id="my-bot")

def sign(intent: dict) -> str:
    # your wallet / Turnkey / CDP / Privy signer — keys never touch Denybox
    return "signed"

guarded = db.wrap_signer(sign)
try:
    guarded({"intent": "transfer 0.1 SOL to …", "amount_sol": 0.1, "recipient": "…"})
except DenyboxBlocked as e:
    print("blocked:", e.result["reasons"])
except DenyboxEscalated as e:
    print("needs human:", e.result["id"])
```

## Competitors (why we exist)

| | Focus | vs Denybox |
|---|--------|------------|
| **ProofGate** | AI-agent tx validation | **EVM-only** (~19 chains). No Solana. |
| **Sigil** | Solana on-chain vault / policy | Solana yes, but **Devnet-oriented** publicly; wants funds in a vault. We stay off the key path. |
| **Blockaid** | Broad malicious-tx / wallet screening | Not agent-policy + escalate for bot operators. |
| **CDP / Turnkey / Privy** | Custody / signer-side policy | Useful; we sit **in front**. They mediate keys — we deliberately don't. |

**Wedge:** Solana + pump.fun-shaped agent risk. Read-only check-before-sign that bot operators drop in without migrating custody.

## Architecture

```
Agent ──POST /v1/check──► Denybox
                            ├─ 1. Policy (policy.yaml)
                            │     spend caps · allow/deny · fresh wallets
                            │     unlimited approvals · slippage · programs
                            ├─ 2. Simulation
                            │     Solana simulateTransaction (unsigned tx)
                            │     else labeled intent_estimate fallback
                            ├─ 3. Rug screen (pumpscanner filters)
                            └─ 4. Verdict → APPROVE | BLOCK | ESCALATE
```

## API

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/v1/check` | Intent / unsigned tx → verdict |
| GET | `/v1/feed` | Recent checks |
| GET | `/v1/pending` | Escalations awaiting human |
| POST | `/v1/pending/{id}/approve` | Human approve |
| POST | `/v1/pending/{id}/deny` | Human deny |
| GET | `/` | Dark dashboard |

## Config

- `policy.yaml` — owner rules
- `ruggers.txt` — known bad wallets
- `.env` — optional `HELIUS_API_KEY`, Telegram escalate notify

## Tests

```bash
pytest -q
```

## Honest limitations

- Demo transfers build **real unsigned SystemProgram txs** and hit live `simulateTransaction` (`sigVerify=false`). No keys held.
- Fresh-wallet check uses live `getSignaturesForAddress` on a discarded ephemeral pubkey.
- Scenario (c) builds unsigned `buy_exact_quote_in_v3` for a live PumpPortal mint when available; rug screen BLOCKs. Fixture/estimate paths are **labeled** (`meta.fallback` / `sim_source`) — never silent.
- Daily spend is in-process / JSONL — not multi-node durable.
- **No signing path exists on purpose.**

## License

Demo / research. Not financial advice. Not a custodian.
