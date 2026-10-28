from __future__ import annotations

import base64
import struct

from solders.pubkey import Pubkey
from solders.transaction import Transaction

from denybox.txbuild import (
    ASSOCIATED_TOKEN_PROGRAM,
    BUY_EXACT_QUOTE_IN_V3_DISC,
    DEFAULT_BUYBACK_FEE_RECIPIENT,
    DEFAULT_SIM_FEE_PAYER,
    FEE_CONFIG,
    PUMP_PROGRAM_ID,
    SPL_TOKEN_PROGRAM,
    TOKEN_2022_PROGRAM,
    WSOL_MINT,
    associated_token_address,
    bonding_curve_pda,
    build_buy_exact_quote_in_v3_ix,
    build_unsigned_pump_buy,
    build_unsigned_sol_transfer,
    create_ata_idempotent_ix,
    detect_mint_token_program,
    new_unused_pubkey,
    pump_event_authority_pda,
    pump_global_pda,
    user_volume_accumulator_pda,
)


def test_new_unused_pubkey_looks_base58():
    pk = new_unused_pubkey()
    assert 32 <= len(pk) <= 44
    assert pk.isalnum()


def test_build_unsigned_transfer_decodes():
    dest = new_unused_pubkey()
    b64, programs = build_unsigned_sol_transfer(to=dest, amount_sol=0.1)
    raw = base64.b64decode(b64)
    assert len(raw) > 50
    assert "11111111111111111111111111111111" in programs


def test_pump_pdas_are_deterministic():
    assert str(pump_global_pda()) == "4wTV1YmiEkRvAtNtsSGPtUrqRYQMe5SKy2uB4Jjaxnjf"
    assert str(pump_event_authority_pda()) == "Ce6TQqeHC9p8KetsN6JsjHK7UTZk7nasjjnr7XxXp9F1"
    mint = Pubkey.from_string("11111111111111111111111111111112")
    bc = bonding_curve_pda(mint)
    assert isinstance(bc, Pubkey)
    uva = user_volume_accumulator_pda(DEFAULT_SIM_FEE_PAYER)
    assert isinstance(uva, Pubkey)


def test_create_ata_idempotent_ix_shape():
    mint = new_unused_pubkey()
    ix = create_ata_idempotent_ix(
        payer=DEFAULT_SIM_FEE_PAYER,
        owner=DEFAULT_SIM_FEE_PAYER,
        mint=mint,
        token_program=TOKEN_2022_PROGRAM,
    )
    assert str(ix.program_id) == ASSOCIATED_TOKEN_PROGRAM
    assert bytes(ix.data) == bytes([1])
    assert len(ix.accounts) == 6
    assert ix.accounts[0].is_signer is True
    assert ix.accounts[0].is_writable is True


def test_buy_exact_quote_in_v3_ix_accounts_and_disc():
    mint = "So11111111111111111111111111111111111111112"  # placeholder mint pubkey shape
    # Use a valid-looking random pubkey as mint
    mint = new_unused_pubkey()
    user = DEFAULT_SIM_FEE_PAYER
    spend = 250_000_000
    ix = build_buy_exact_quote_in_v3_ix(
        mint=mint,
        user=user,
        spendable_quote_lamports=spend,
        min_base_amount_out=1,
        base_token_program=TOKEN_2022_PROGRAM,
    )
    assert str(ix.program_id) == PUMP_PROGRAM_ID
    assert len(ix.accounts) == 17
    data = bytes(ix.data)
    assert data[:8] == BUY_EXACT_QUOTE_IN_V3_DISC
    spendable, min_out = struct.unpack_from("<QQ", data, 8)
    assert spendable == spend
    assert min_out == 1

    # Account order vs IDL
    assert str(ix.accounts[0].pubkey) == str(pump_global_pda())
    assert str(ix.accounts[1].pubkey) == mint
    assert str(ix.accounts[2].pubkey) == WSOL_MINT
    assert str(ix.accounts[3].pubkey) == TOKEN_2022_PROGRAM
    assert str(ix.accounts[4].pubkey) == SPL_TOKEN_PROGRAM
    bonding = bonding_curve_pda(mint)
    assert str(ix.accounts[5].pubkey) == str(bonding)
    assert ix.accounts[5].is_writable is True
    assert str(ix.accounts[6].pubkey) == str(
        associated_token_address(bonding, mint, TOKEN_2022_PROGRAM)
    )
    assert str(ix.accounts[7].pubkey) == str(
        associated_token_address(bonding, WSOL_MINT, SPL_TOKEN_PROGRAM)
    )
    assert str(ix.accounts[8].pubkey) == user
    assert ix.accounts[8].is_signer is True
    assert str(ix.accounts[9].pubkey) == str(
        associated_token_address(user, mint, TOKEN_2022_PROGRAM)
    )
    assert str(ix.accounts[10].pubkey) == str(
        associated_token_address(user, WSOL_MINT, SPL_TOKEN_PROGRAM)
    )
    assert str(ix.accounts[11].pubkey) == str(user_volume_accumulator_pda(user))
    assert str(ix.accounts[12].pubkey) == FEE_CONFIG
    assert str(ix.accounts[13].pubkey) == DEFAULT_BUYBACK_FEE_RECIPIENT
    assert ix.accounts[13].is_writable is True
    assert str(ix.accounts[14].pubkey) == "11111111111111111111111111111111"
    assert str(ix.accounts[15].pubkey) == str(pump_event_authority_pda())
    assert str(ix.accounts[16].pubkey) == PUMP_PROGRAM_ID


def test_build_unsigned_pump_buy_with_mock_rpc():
    """Mock getAccountInfo so the builder needs no live RPC."""
    mint = new_unused_pubkey()

    def fake_get_account_info(addr: str):
        assert addr == mint
        return {
            "lamports": 1461600,
            "owner": TOKEN_2022_PROGRAM,
            "data": ["", "base64"],
            "executable": False,
            "rentEpoch": 0,
        }

    b64, programs, meta = build_unsigned_pump_buy(
        mint=mint,
        amount_sol=0.25,
        fee_payer=DEFAULT_SIM_FEE_PAYER,
        rpc_get_account_info=fake_get_account_info,
    )
    raw = base64.b64decode(b64)
    assert len(raw) > 100
    tx = Transaction.from_bytes(raw)
    # create-ATA-idempotent + buy_exact_quote_in_v3
    assert len(tx.message.instructions) == 2
    assert PUMP_PROGRAM_ID in programs
    assert ASSOCIATED_TOKEN_PROGRAM in programs
    assert meta["instruction"] == "buy_exact_quote_in_v3"
    assert meta["base_token_program"] == TOKEN_2022_PROGRAM
    assert meta["mint"] == mint
    assert meta["bonding_curve"] == str(bonding_curve_pda(mint))

    # Second ix is the pump buy — verify discriminator via compiled message
    buy_compiled = tx.message.instructions[1]
    # Resolve program id from account keys
    prog_id = str(tx.message.account_keys[buy_compiled.program_id_index])
    assert prog_id == PUMP_PROGRAM_ID
    assert bytes(buy_compiled.data)[:8] == BUY_EXACT_QUOTE_IN_V3_DISC


def test_build_unsigned_pump_buy_spl_token_mint():
    mint = new_unused_pubkey()

    def fake_get_account_info(addr: str):
        return {"owner": SPL_TOKEN_PROGRAM, "lamports": 1, "data": ["", "base64"]}

    b64, programs, meta = build_unsigned_pump_buy(
        mint=mint,
        amount_sol=0.1,
        rpc_get_account_info=fake_get_account_info,
    )
    assert meta["base_token_program"] == SPL_TOKEN_PROGRAM
    assert SPL_TOKEN_PROGRAM in programs
    assert len(base64.b64decode(b64)) > 80


def test_detect_mint_token_program_uses_injected_rpc():
    mint = new_unused_pubkey()

    def fake(addr: str):
        return {"owner": TOKEN_2022_PROGRAM}

    assert detect_mint_token_program(mint, rpc_get_account_info=fake) == TOKEN_2022_PROGRAM

    def fake_spl(addr: str):
        return {"owner": SPL_TOKEN_PROGRAM}

    assert detect_mint_token_program(mint, rpc_get_account_info=fake_spl) == SPL_TOKEN_PROGRAM


def test_detect_mint_token_program_defaults_when_missing():
    mint = new_unused_pubkey()
    assert (
        detect_mint_token_program(mint, rpc_get_account_info=lambda _a: None)
        == TOKEN_2022_PROGRAM
    )
