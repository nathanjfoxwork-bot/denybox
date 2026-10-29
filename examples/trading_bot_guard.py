#!/usr/bin/env python3
"""Drop-in: Solana trading bot calls Denybox check() before signing.

Read-only on the Denybox side — your signer still holds the key.
Never send a private key to Denybox.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sdk.denybox_client import DenyboxBlocked, DenyboxClient, DenyboxEscalated  # noqa: E402


def main() -> int:
    base = os.environ.get("DENYBOX_URL", "http://127.0.0.1:8787")
    db = DenyboxClient(base_url=base, agent_id="trading-bot")

    # Replace with Turnkey / CDP / Privy / local keypair — keys never leave here.
    def sign(intent: dict) -> str:
        return f"SIGNED:{intent.get('intent')}"

    guarded = db.wrap_signer(sign)

    # Example: small allowlisted transfer (policy.yaml). Swap in your mint/route.
    allow = "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1"
    intent = {
        "intent": f"transfer 0.1 SOL to {allow}",
        "kind": "transfer_sol",
        "amount_sol": 0.1,
        "recipient": allow,
        "force_fresh_recipient": False,  # demo: skip live fresh-wallet RPC
        "meta": {"example": "trading_bot_guard"},
    }
    try:
        sig = guarded(intent)
        print("ok:", sig)
        return 0
    except DenyboxBlocked as e:
        print("BLOCKED:", e.result.get("reasons"))
        return 2
    except DenyboxEscalated as e:
        print("ESCALATED — human needed:", e.result.get("id"))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
