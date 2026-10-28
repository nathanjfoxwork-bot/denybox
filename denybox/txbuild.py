"""Build unsigned Solana txs for simulation only. Never signs. Never broadcasts."""
from __future__ import annotations

import base64
from typing import Optional

from solders.hash import Hash
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.system_program import TransferParams, transfer
from solders.transaction import Transaction

# Public funded mainnet account — used ONLY as fee payer / from for simulateTransaction
# with sigVerify=false. No key material is held or derived for this address.
DEFAULT_SIM_FEE_PAYER = "GJRs4FwHtemZ5ZE9x3FNvJ8TMwitKTh21yxdRPqn7npE"


def new_unused_pubkey() -> str:
    """Generate a brand-new pubkey and discard the keypair immediately."""
    kp = Keypair()
    pk = str(kp.pubkey())
    del kp
    return pk


def build_unsigned_sol_transfer(
    *,
    to: str,
    amount_sol: float,
    fee_payer: str = DEFAULT_SIM_FEE_PAYER,
    from_pubkey: Optional[str] = None,
) -> tuple[str, list[str]]:
    """Return (base64_unsigned_tx, programs).

    Uses a placeholder blockhash; RPC simulateTransaction must be called with
    replaceRecentBlockhash=true and sigVerify=false.
    """
    payer = Pubkey.from_string(fee_payer)
    src = Pubkey.from_string(from_pubkey or fee_payer)
    dest = Pubkey.from_string(to)
    lamports = int(round(float(amount_sol) * 1_000_000_000))
    if lamports <= 0:
        raise ValueError("amount_sol must be positive")
    ix = transfer(TransferParams(from_pubkey=src, to_pubkey=dest, lamports=lamports))
    msg = Message.new_with_blockhash([ix], payer, Hash.default())
    tx = Transaction.new_unsigned(msg)
    b64 = base64.b64encode(bytes(tx)).decode("ascii")
    return b64, ["11111111111111111111111111111111"]
