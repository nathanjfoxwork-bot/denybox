"""Build unsigned Solana txs for simulation only. Never signs. Never broadcasts."""
from __future__ import annotations

import base64
import struct
from typing import Any, Callable, Optional

from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.system_program import ID as SYSTEM_PROGRAM_ID
from solders.system_program import TransferParams, transfer
from solders.transaction import Transaction

# Public funded mainnet account — used ONLY as fee payer / from for simulateTransaction
# with sigVerify=false. No key material is held or derived for this address.
DEFAULT_SIM_FEE_PAYER = "GJRs4FwHtemZ5ZE9x3FNvJ8TMwitKTh21yxdRPqn7npE"

# Official pump.fun program (bonding curve). See pump-fun/pump-public-docs IDL.
PUMP_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
WSOL_MINT = "So11111111111111111111111111111111111111112"
SPL_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
ASSOCIATED_TOKEN_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"

# fee_config PDA seeds ["fee_config", pump_program_id]; matches docs + on-chain.
FEE_CONFIG = "8Wf5TiAheLUqBrKXeYg2JtAFFMWtKdG2BSFgqUcPVwTt"

# buy_exact_quote_in_v3 discriminator from official IDL
BUY_EXACT_QUOTE_IN_V3_DISC = bytes([225, 247, 80, 30, 213, 179, 132, 136])

# One of the eight buyback fee recipients (FEE_RECIPIENTS.md). Writable fee sink.
DEFAULT_BUYBACK_FEE_RECIPIENT = "5YxQFdt3Tr9zJLvkFccqXVUwhdTWJQc1fFg2YPbxvxeD"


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


def _pk(s: str | Pubkey) -> Pubkey:
    return s if isinstance(s, Pubkey) else Pubkey.from_string(s)


def pump_global_pda(program: str | Pubkey = PUMP_PROGRAM_ID) -> Pubkey:
    return Pubkey.find_program_address([b"global"], _pk(program))[0]


def pump_event_authority_pda(program: str | Pubkey = PUMP_PROGRAM_ID) -> Pubkey:
    return Pubkey.find_program_address([b"__event_authority"], _pk(program))[0]


def bonding_curve_pda(mint: str | Pubkey, program: str | Pubkey = PUMP_PROGRAM_ID) -> Pubkey:
    return Pubkey.find_program_address([b"bonding-curve", bytes(_pk(mint))], _pk(program))[0]


def user_volume_accumulator_pda(
    user: str | Pubkey, program: str | Pubkey = PUMP_PROGRAM_ID
) -> Pubkey:
    return Pubkey.find_program_address(
        [b"user_volume_accumulator", bytes(_pk(user))], _pk(program)
    )[0]


def associated_token_address(
    owner: str | Pubkey,
    mint: str | Pubkey,
    token_program: str | Pubkey = SPL_TOKEN_PROGRAM,
) -> Pubkey:
    return Pubkey.find_program_address(
        [bytes(_pk(owner)), bytes(_pk(token_program)), bytes(_pk(mint))],
        _pk(ASSOCIATED_TOKEN_PROGRAM),
    )[0]


def create_ata_idempotent_ix(
    *,
    payer: str | Pubkey,
    owner: str | Pubkey,
    mint: str | Pubkey,
    token_program: str | Pubkey,
) -> Instruction:
    """SPL Associated Token Account Program: CreateIdempotent (data = [1])."""
    payer_pk = _pk(payer)
    owner_pk = _pk(owner)
    mint_pk = _pk(mint)
    tp = _pk(token_program)
    ata = associated_token_address(owner_pk, mint_pk, tp)
    return Instruction(
        _pk(ASSOCIATED_TOKEN_PROGRAM),
        bytes([1]),
        [
            AccountMeta(payer_pk, True, True),
            AccountMeta(ata, False, True),
            AccountMeta(owner_pk, False, False),
            AccountMeta(mint_pk, False, False),
            AccountMeta(SYSTEM_PROGRAM_ID, False, False),
            AccountMeta(tp, False, False),
        ],
    )


def detect_mint_token_program(
    mint: str,
    *,
    rpc_get_account_info: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> str:
    """Return SPL Token or Token-2022 program id that owns the mint account.

    If rpc_get_account_info is provided it should return the getAccountInfo
    `value` dict (or None). Otherwise a small public-RPC probe is used.
    """
    value: Optional[dict[str, Any]] = None
    if rpc_get_account_info is not None:
        value = rpc_get_account_info(mint)
    else:
        import httpx

        from .simulate import resolve_rpc_urls

        last_err: Optional[Exception] = None
        for url in resolve_rpc_urls():
            try:
                r = httpx.post(
                    url,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "getAccountInfo",
                        "params": [mint, {"encoding": "base64"}],
                    },
                    timeout=20.0,
                )
                if r.status_code in (429, 502, 503):
                    continue
                data = r.json()
                if "error" in data:
                    last_err = RuntimeError(str(data["error"]))
                    continue
                value = (data.get("result") or {}).get("value")
                break
            except Exception as e:
                last_err = e
                continue
        if value is None and last_err is not None:
            raise RuntimeError(f"detect_mint_token_program failed: {last_err}")

    if not value or not value.get("owner"):
        # Recent pump create_v2 coins are Token-2022; prefer that as default.
        return TOKEN_2022_PROGRAM
    owner = value["owner"]
    if owner not in (SPL_TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        raise ValueError(f"mint {mint} owned by unexpected program {owner}")
    return owner


def build_buy_exact_quote_in_v3_ix(
    *,
    mint: str | Pubkey,
    user: str | Pubkey,
    spendable_quote_lamports: int,
    min_base_amount_out: int = 1,
    base_token_program: str | Pubkey = TOKEN_2022_PROGRAM,
    quote_mint: str | Pubkey = WSOL_MINT,
    quote_token_program: str | Pubkey = SPL_TOKEN_PROGRAM,
    buyback_fee_recipient: str | Pubkey = DEFAULT_BUYBACK_FEE_RECIPIENT,
    program: str | Pubkey = PUMP_PROGRAM_ID,
    partial_fill: Optional[bool] = None,
) -> Instruction:
    """Build the pump.fun `buy_exact_quote_in_v3` instruction (17 accounts).

    Account order matches the official IDL / TRADE_V3.md. Does not create the
    user base ATA — callers should prepend create_ata_idempotent_ix.
    """
    if spendable_quote_lamports <= 0:
        raise ValueError("spendable_quote_lamports must be positive")
    if min_base_amount_out < 0:
        raise ValueError("min_base_amount_out must be >= 0")

    program_pk = _pk(program)
    mint_pk = _pk(mint)
    user_pk = _pk(user)
    quote_mint_pk = _pk(quote_mint)
    base_tp = _pk(base_token_program)
    quote_tp = _pk(quote_token_program)

    bonding = bonding_curve_pda(mint_pk, program_pk)
    assoc_base_bc = associated_token_address(bonding, mint_pk, base_tp)
    assoc_quote_bc = associated_token_address(bonding, quote_mint_pk, quote_tp)
    user_base = associated_token_address(user_pk, mint_pk, base_tp)
    user_quote = associated_token_address(user_pk, quote_mint_pk, quote_tp)
    uva = user_volume_accumulator_pda(user_pk, program_pk)

    data = BUY_EXACT_QUOTE_IN_V3_DISC + struct.pack(
        "<QQ", int(spendable_quote_lamports), int(min_base_amount_out)
    )
    if partial_fill is not None:
        # OptionBool: Some(bool) encoded as 1 + bool byte in Anchor layouts used here.
        data += bytes([1, 1 if partial_fill else 0])

    metas = [
        AccountMeta(pump_global_pda(program_pk), False, False),  # global
        AccountMeta(mint_pk, False, False),  # base_mint
        AccountMeta(quote_mint_pk, False, False),  # quote_mint
        AccountMeta(base_tp, False, False),  # base_token_program
        AccountMeta(quote_tp, False, False),  # quote_token_program
        AccountMeta(bonding, False, True),  # bonding_curve
        AccountMeta(assoc_base_bc, False, True),  # associated_base_bonding_curve
        AccountMeta(assoc_quote_bc, False, True),  # associated_quote_bonding_curve
        AccountMeta(user_pk, True, True),  # user (signer, writable)
        AccountMeta(user_base, False, True),  # associated_base_user
        AccountMeta(user_quote, False, True),  # associated_quote_user
        AccountMeta(uva, False, True),  # user_volume_accumulator
        AccountMeta(_pk(FEE_CONFIG), False, False),  # fee_config
        AccountMeta(_pk(buyback_fee_recipient), False, True),  # buyback_fee_recipient
        AccountMeta(SYSTEM_PROGRAM_ID, False, False),  # system_program
        AccountMeta(pump_event_authority_pda(program_pk), False, False),  # event_authority
        AccountMeta(program_pk, False, False),  # program
    ]
    return Instruction(program_pk, data, metas)


def build_unsigned_pump_buy(
    *,
    mint: str,
    amount_sol: float,
    fee_payer: str = DEFAULT_SIM_FEE_PAYER,
    user: Optional[str] = None,
    min_tokens_out: int = 1,
    base_token_program: Optional[str] = None,
    buyback_fee_recipient: str = DEFAULT_BUYBACK_FEE_RECIPIENT,
    rpc_get_account_info: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> tuple[str, list[str], dict[str, str]]:
    """Build an unsigned pump.fun bonding-curve buy (create-ATA + buy_exact_quote_in_v3).

    Returns (base64_unsigned_tx, programs, meta_accounts).
    Never signs. Never broadcasts. Caller must simulate with
    sigVerify=false and replaceRecentBlockhash=true.
    """
    user_s = user or fee_payer
    lamports = int(round(float(amount_sol) * 1_000_000_000))
    if lamports <= 0:
        raise ValueError("amount_sol must be positive")

    base_tp = base_token_program or detect_mint_token_program(
        mint, rpc_get_account_info=rpc_get_account_info
    )

    create_ix = create_ata_idempotent_ix(
        payer=fee_payer,
        owner=user_s,
        mint=mint,
        token_program=base_tp,
    )
    buy_ix = build_buy_exact_quote_in_v3_ix(
        mint=mint,
        user=user_s,
        spendable_quote_lamports=lamports,
        min_base_amount_out=min_tokens_out,
        base_token_program=base_tp,
        buyback_fee_recipient=buyback_fee_recipient,
    )

    payer = _pk(fee_payer)
    msg = Message.new_with_blockhash([create_ix, buy_ix], payer, Hash.default())
    tx = Transaction.new_unsigned(msg)
    b64 = base64.b64encode(bytes(tx)).decode("ascii")

    bonding = bonding_curve_pda(mint)
    user_base = associated_token_address(user_s, mint, base_tp)
    meta = {
        "mint": mint,
        "user": user_s,
        "fee_payer": fee_payer,
        "bonding_curve": str(bonding),
        "user_base_ata": str(user_base),
        "base_token_program": base_tp,
        "buyback_fee_recipient": buyback_fee_recipient,
        "instruction": "buy_exact_quote_in_v3",
        "program": PUMP_PROGRAM_ID,
    }
    programs = [
        ASSOCIATED_TOKEN_PROGRAM,
        PUMP_PROGRAM_ID,
        "11111111111111111111111111111111",
        base_tp,
        SPL_TOKEN_PROGRAM,
    ]
    return b64, programs, meta
