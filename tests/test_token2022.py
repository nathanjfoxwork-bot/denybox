"""Token-2022 / SPL mint screen. Fixture account bytes only — no network."""
from __future__ import annotations

import base64
import struct
from pathlib import Path

import base58
import pytest

from denybox import engine as engine_mod
from denybox import rug as rug_mod
from denybox.engine import decide_verdict, run_check
from denybox.models import CheckRequest, IntentKind, RugResult, SimResult, Verdict
from denybox.policy import ExtensionAction, Policy, evaluate_policy, load_policy
from denybox.token2022 import assess_mint_account, screen_mint
from denybox.txbuild import SPL_TOKEN_PROGRAM, TOKEN_2022_PROGRAM, new_unused_pubkey

ROOT = Path(__file__).resolve().parents[1]

# Fixed 32-byte pubkeys (not all-zero). base58 of these is what the verdict names.
DELEGATE = bytes([9]) * 32
HOOK = bytes([4]) * 32
HOOK_AUTHORITY = bytes([3]) * 32
CLOSE = bytes([5]) * 32
FREEZE = bytes([6]) * 32
MINT_AUTH = bytes([8]) * 32


def _b58(raw: bytes) -> str:
    return base58.b58encode(raw).decode("ascii")


def _base(
    *,
    mint_authority: bytes | None = None,
    freeze_authority: bytes | None = None,
    initialized: bool = True,
    supply: int = 1_000_000,
    decimals: int = 6,
) -> bytearray:
    buf = bytearray(82)
    if mint_authority is None:
        struct.pack_into("<I", buf, 0, 0)
    else:
        struct.pack_into("<I", buf, 0, 1)
        buf[4:36] = mint_authority
    struct.pack_into("<Q", buf, 36, supply)
    buf[44] = decimals
    buf[45] = 1 if initialized else 0
    if freeze_authority is None:
        struct.pack_into("<I", buf, 46, 0)
    else:
        struct.pack_into("<I", buf, 46, 1)
        buf[50:82] = freeze_authority
    return buf


def _token2022(*entries: tuple[int, bytes], **base_kw) -> bytes:
    """Mint base + 83 zero pad + account type 1 + packed TLV entries."""
    out = bytearray(_base(**base_kw))
    out.extend(b"\x00" * (165 - len(out)))
    out.append(1)  # AccountType::Mint
    for typ, payload in entries:
        out += struct.pack("<HH", typ, len(payload))
        out += payload
    return bytes(out)


def _fee_payload(older_bps: int, newer_bps: int) -> bytes:
    """TransferFeeConfig value, 108 bytes. Fee bps sit at offsets 88 and 106."""

    def one(epoch: int, bps: int) -> bytes:
        return struct.pack("<QQH", epoch, 1_000_000, bps)

    raw = (b"\x11" * 32) + (b"\x12" * 32) + struct.pack("<Q", 0) + one(0, older_bps) + one(5, newer_bps)
    assert len(raw) == 108
    assert struct.unpack_from("<H", raw, 88)[0] == older_bps
    assert struct.unpack_from("<H", raw, 106)[0] == newer_bps
    return raw


def _value(data: bytes, owner: str) -> dict:
    """Recorded getAccountInfo `value` shape (base64)."""
    return {
        "lamports": 1_461_600,
        "owner": owner,
        "executable": False,
        "rentEpoch": 0,
        "space": len(data),
        "data": [base64.b64encode(data).decode("ascii"), "base64"],
    }


def _isolated(**overrides) -> Policy:
    policy = load_policy()
    rules = policy.token_extensions
    for name in (
        "mint_authority",
        "freeze_authority",
        "permanent_delegate",
        "transfer_hook",
        "transfer_fee",
        "default_account_state_frozen",
        "non_transferable",
        "confidential_transfer",
        "mint_close_authority",
    ):
        setattr(rules, name, ExtensionAction.OFF)
    rules.on_unreadable = ExtensionAction.ESCALATE
    for key, value in overrides.items():
        setattr(rules, key, value)
    return policy


def _screen(data: bytes, owner: str = TOKEN_2022_PROGRAM, policy=None):
    policy = policy or load_policy()
    return assess_mint_account("fixture-mint", _value(data, owner), policy)


def _plan(policy, screen, *, rug=None, kind=IntentKind.SWAP, sim_mode="intent_estimate"):
    req = CheckRequest(kind=kind, amount_sol=0.1, mint=screen.mint or "fixture-mint", slippage_bps=50)
    return decide_verdict(
        kind=kind,
        req=req,
        policy=policy,
        pol=evaluate_policy(req, policy),
        rug=rug,
        sim_mode=sim_mode,
        token_screen=screen,
    )


def test_policy_yaml_defaults():
    rules = load_policy().token_extensions
    assert rules.on_unreadable is ExtensionAction.ESCALATE
    assert rules.permanent_delegate is ExtensionAction.BLOCK
    assert rules.transfer_hook is ExtensionAction.ESCALATE
    assert rules.transfer_hook_allowlist == set()
    assert rules.transfer_fee is ExtensionAction.ESCALATE
    assert rules.transfer_fee_max_bps == 100
    assert rules.default_account_state_frozen is ExtensionAction.BLOCK
    assert rules.non_transferable is ExtensionAction.BLOCK
    assert rules.confidential_transfer is ExtensionAction.ESCALATE
    assert rules.mint_close_authority is ExtensionAction.ESCALATE
    assert rules.freeze_authority is ExtensionAction.ESCALATE
    assert rules.mint_authority is ExtensionAction.ESCALATE


def test_missing_section_keeps_safe_defaults(tmp_path):
    path = tmp_path / "policy.yaml"
    path.write_text("spend:\n  per_tx_sol_max: 1\n")
    rules = load_policy(path).token_extensions
    assert rules.permanent_delegate is ExtensionAction.BLOCK
    assert rules.on_unreadable is ExtensionAction.ESCALATE
    assert rules.transfer_fee_max_bps == 100


def test_unknown_action_and_unreadable_off_rejected(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("token_extensions:\n  permanent_delegate: shrug\n")
    with pytest.raises(ValueError, match="permanent_delegate"):
        load_policy(bad)
    off = tmp_path / "off.yaml"
    off.write_text("token_extensions:\n  on_unreadable: off\n")
    with pytest.raises(ValueError, match="on_unreadable"):
        load_policy(off)
    neg = tmp_path / "neg.yaml"
    neg.write_text("token_extensions:\n  transfer_fee_max_bps: -5\n")
    with pytest.raises(ValueError, match="transfer_fee_max_bps"):
        load_policy(neg)


def test_screen_module_does_not_import_pumpscanner():
    src = (ROOT / "denybox" / "token2022.py").read_text()
    assert "import pumpscanner" not in src
    assert "from pumpscanner" not in src


def test_clean_token2022_mint_approves():
    # Benign metadata pointer (type 18), no authorities, no scored extensions.
    raw = _token2022((18, b"\x00" * 64))
    assert raw[165] == 1
    assert raw[82:165] == b"\x00" * 83
    assert struct.unpack_from("<HH", raw, 166) == (18, 64)
    policy = load_policy()
    screen = _screen(raw, policy=policy)
    assert screen.readable is True
    assert screen.program == "token-2022"
    assert screen.extensions == ["metadataPointer"]
    assert screen.block_reasons == []
    assert screen.escalate_reasons == []
    assert "token-2022 checks passed" in screen.info_reasons
    plan = _plan(policy, screen)
    assert plan.verdict == Verdict.APPROVE
    assert any("token-2022 checks passed" in r for r in plan.reasons)


def test_clean_spl_mint_approves():
    raw = bytes(_base())
    assert len(raw) == 82
    policy = load_policy()
    screen = _screen(raw, SPL_TOKEN_PROGRAM, policy)
    assert screen.program == "spl-token"
    assert screen.extensions == []
    assert "spl token checks passed" in screen.info_reasons
    assert _plan(policy, screen).verdict == Verdict.APPROVE

    # A Token-2022 mint with no TLV extensions is the same 82-byte prefix.
    bare = _screen(raw, TOKEN_2022_PROGRAM, policy)
    assert bare.program == "token-2022"
    assert bare.extensions == []
    assert "token-2022 checks passed" in bare.info_reasons
    assert _plan(policy, bare).verdict == Verdict.APPROVE


def test_permanent_delegate_blocks_and_names_the_address():
    raw = _token2022((12, DELEGATE))
    assert struct.unpack_from("<HH", raw, 166) == (12, 32)
    assert raw[170:202] == DELEGATE
    policy = load_policy()
    screen = _screen(raw, policy=policy)
    assert screen.details["permanent_delegate"] == _b58(DELEGATE)
    assert any(_b58(DELEGATE) in r and "move or burn" in r for r in screen.block_reasons)
    assert _plan(policy, screen).verdict == Verdict.BLOCK


def test_zero_permanent_delegate_is_not_a_block():
    screen = _screen(_token2022((12, bytes(32))))
    assert screen.details["permanent_delegate"] is None
    assert screen.block_reasons == []
    assert "token-2022 checks passed" in screen.info_reasons


def test_permanent_delegate_can_be_turned_off():
    policy = _isolated()
    screen = _screen(_token2022((12, DELEGATE)), policy=policy)
    assert screen.block_reasons == []
    assert screen.details["permanent_delegate"] == _b58(DELEGATE)
    assert _plan(policy, screen).verdict == Verdict.APPROVE


def test_transfer_hook_escalates_unless_allowlisted():
    raw = _token2022((14, HOOK_AUTHORITY + HOOK))
    assert struct.unpack_from("<HH", raw, 166) == (14, 64)
    policy = load_policy()
    screen = _screen(raw, policy=policy)
    assert screen.details["transfer_hook_program"] == _b58(HOOK)
    assert any(_b58(HOOK) in r and "not allowlisted" in r for r in screen.escalate_reasons)
    assert _plan(policy, screen).verdict == Verdict.ESCALATE

    allowed = load_policy()
    allowed.token_extensions.transfer_hook_allowlist.add(_b58(HOOK))
    clean = _screen(raw, policy=allowed)
    assert clean.escalate_reasons == []
    assert any("allowlisted" in r for r in clean.info_reasons)
    assert _plan(allowed, clean).verdict == Verdict.APPROVE


def test_transfer_hook_with_no_program_is_not_flagged():
    screen = _screen(_token2022((14, HOOK_AUTHORITY + bytes(32))))
    assert screen.details["transfer_hook_program"] is None
    assert screen.escalate_reasons == []


def test_transfer_fee_above_threshold_names_the_bps():
    policy = load_policy()
    assert policy.token_extensions.transfer_fee_max_bps == 100
    screen = _screen(_token2022((1, _fee_payload(40, 250))), policy=policy)
    assert screen.details["transfer_fee_bps"] == 250
    assert screen.details["transfer_fee_older_bps"] == 40
    assert screen.details["transfer_fee_newer_bps"] == 250
    assert any("250 bps exceeds policy max 100 bps" in r for r in screen.escalate_reasons)
    assert any("older 40 bps, newer 250 bps" in r for r in screen.escalate_reasons)
    assert _plan(policy, screen).verdict == Verdict.ESCALATE


def test_transfer_fee_uses_the_higher_scheduled_fee():
    # Newer fee is quiet; the older schedule is still live until its epoch passes.
    screen = _screen(_token2022((1, _fee_payload(1000, 10))))
    assert screen.details["transfer_fee_bps"] == 1000
    assert any("1000 bps exceeds policy max 100 bps" in r for r in screen.escalate_reasons)


def test_transfer_fee_at_the_cap_does_not_escalate():
    policy = load_policy()
    screen = _screen(_token2022((1, _fee_payload(100, 100))), policy=policy)
    assert screen.escalate_reasons == []
    assert any("100 bps is within policy max 100 bps" in r for r in screen.info_reasons)
    assert _plan(policy, screen).verdict == Verdict.APPROVE


def test_transfer_fee_action_can_block():
    policy = _isolated(transfer_fee=ExtensionAction.BLOCK)
    screen = _screen(_token2022((1, _fee_payload(0, 500))), policy=policy)
    assert screen.block_reasons
    assert _plan(policy, screen).verdict == Verdict.BLOCK


def test_default_account_state_frozen_blocks():
    policy = load_policy()
    frozen = _screen(_token2022((6, b"\x02")), policy=policy)
    assert frozen.details["default_account_state"] == "frozen"
    assert any("created frozen" in r for r in frozen.block_reasons)
    assert _plan(policy, frozen).verdict == Verdict.BLOCK

    initialized = _screen(_token2022((6, b"\x01")), policy=policy)
    assert initialized.details["default_account_state"] == "initialized"
    assert initialized.block_reasons == []
    assert "token-2022 checks passed" in initialized.info_reasons


def test_non_transferable_blocks():
    # Type 9, length 0, then an odd-length metadata blob, then the delegate.
    # Packed with no 4-byte alignment — the delegate must still be found.
    raw = _token2022((9, b""), (19, b"abcdefg"), (12, DELEGATE))
    assert struct.unpack_from("<HH", raw, 166) == (9, 0)
    assert struct.unpack_from("<HH", raw, 170) == (19, 7)
    assert struct.unpack_from("<HH", raw, 181) == (12, 32)
    assert raw[185:217] == DELEGATE
    policy = load_policy()
    screen = _screen(raw, policy=policy)
    assert "nonTransferable" in screen.extensions
    assert "tokenMetadata" in screen.extensions
    assert "permanentDelegate" in screen.extensions
    assert any("cannot be transferred or sold" in r for r in screen.block_reasons)
    assert any("permanent delegate" in r for r in screen.block_reasons)
    assert _plan(policy, screen).verdict == Verdict.BLOCK


def test_confidential_transfer_escalates():
    policy = load_policy()
    mint_ext = _screen(_token2022((4, b"\x00" * 65)), policy=policy)
    assert mint_ext.details["confidential_transfer"] is True
    assert any("balances can be hidden" in r for r in mint_ext.escalate_reasons)
    assert _plan(policy, mint_ext).verdict == Verdict.ESCALATE

    fee_ext = _screen(_token2022((16, b"\x02" * 8)), policy=policy)
    assert fee_ext.details["confidential_transfer"] is True
    assert fee_ext.escalate_reasons


def test_mint_close_authority_escalates_and_zero_does_not():
    policy = load_policy()
    live = _screen(_token2022((3, CLOSE)), policy=policy)
    assert live.details["mint_close_authority"] == _b58(CLOSE)
    assert any(_b58(CLOSE) in r and "close this mint" in r for r in live.escalate_reasons)
    assert _plan(policy, live).verdict == Verdict.ESCALATE

    empty = _screen(_token2022((3, bytes(32))), policy=policy)
    assert empty.details["mint_close_authority"] is None
    assert empty.escalate_reasons == []
    assert "token-2022 checks passed" in empty.info_reasons


def test_spl_freeze_and_mint_authority_escalate():
    policy = load_policy()
    frozen = _screen(bytes(_base(freeze_authority=FREEZE)), SPL_TOKEN_PROGRAM, policy)
    assert any(_b58(FREEZE) in r and "frozen" in r for r in frozen.escalate_reasons)
    assert _plan(policy, frozen).verdict == Verdict.ESCALATE

    minty = _screen(bytes(_base(mint_authority=MINT_AUTH)), SPL_TOKEN_PROGRAM, policy)
    assert any(_b58(MINT_AUTH) in r and "supply can be increased" in r for r in minty.escalate_reasons)
    assert _plan(policy, minty).verdict == Verdict.ESCALATE


def test_token2022_mint_authority_is_the_same_check():
    policy = load_policy()
    screen = _screen(_token2022(mint_authority=MINT_AUTH), policy=policy)
    assert any("mint authority" in r for r in screen.escalate_reasons)
    assert _plan(policy, screen).verdict == Verdict.ESCALATE


def test_warn_mint_authority_still_approves():
    policy = _isolated(mint_authority=ExtensionAction.WARN)
    screen = _screen(_token2022(mint_authority=MINT_AUTH), policy=policy)
    assert screen.escalate_reasons == []
    assert any("supply can be increased" in r for r in screen.warn_reasons)
    plan = _plan(policy, screen)
    assert plan.verdict == Verdict.APPROVE
    assert any("supply can be increased" in r for r in plan.reasons)


def test_frozen_default_blocks_even_when_a_fee_would_only_escalate():
    policy = load_policy()
    screen = _screen(_token2022((6, b"\x02"), (1, _fee_payload(0, 400))), policy=policy)
    plan = _plan(policy, screen)
    assert plan.verdict == Verdict.BLOCK
    assert any("created frozen" in r for r in plan.reasons)
    assert any("400 bps" in r for r in plan.reasons)


def test_passing_rug_does_not_hide_a_transfer_hook():
    policy = load_policy()
    screen = _screen(_token2022((14, HOOK_AUTHORITY + HOOK)), policy=policy)
    rug = RugResult(
        ran=True,
        mint="fixture-mint",
        passed=True,
        scanner_verdict="VALID SETUP",
        scanner_score=9,
        reasons=["pass"],
        details={"curve_progress_pct": 40.0},
    )
    plan = _plan(policy, screen, rug=rug)
    assert plan.verdict == Verdict.ESCALATE
    assert any("not allowlisted" in r for r in plan.reasons)
    assert any("rug screen passed" in r for r in plan.reasons)


def test_failed_rug_still_blocks_a_clean_mint():
    policy = load_policy()
    screen = _screen(_token2022((18, b"\x00" * 64)), policy=policy)
    rug = RugResult(
        ran=True,
        mint="fixture-mint",
        passed=False,
        scanner_verdict="SKIP",
        scanner_score=1,
        reasons=["top10 high"],
        details={"curve_progress_pct": 5.0},
    )
    plan = _plan(policy, screen, rug=rug)
    assert plan.verdict == Verdict.BLOCK
    assert any("rug screen FAILED" in r for r in plan.reasons)
    assert any("token-2022 checks passed" in r for r in plan.reasons)


def test_malformed_or_wrong_account_escalates():
    policy = load_policy()

    def _bad(data: bytes, owner: str = TOKEN_2022_PROGRAM):
        screen = _screen(data, owner, policy)
        assert screen.readable is False
        assert screen.escalate_reasons
        assert "escalating instead of approving" in screen.escalate_reasons[0]
        assert _plan(policy, screen).verdict == Verdict.ESCALATE
        return screen

    truncated = bytearray(_token2022())
    truncated += struct.pack("<HH", 12, 50)  # claims 50 bytes that are not there
    assert "tlv length" in (_bad(bytes(truncated)).error or "")

    padded = bytearray(_token2022())
    padded[100] = 1
    assert "padding" in (_bad(bytes(padded)).error or "")

    token_account = bytearray(_token2022())
    token_account[165] = 2
    assert "token account" in (_bad(bytes(token_account)).error or "")

    assert "multisig" in (_bad(b"\x00" * 355).error or "")
    assert "not initialized" in (_bad(_token2022(initialized=False)).error or "")
    assert "not SPL Token" in (
        _bad(bytes(_base()), "11111111111111111111111111111111").error or ""
    )

    short_delegate = _bad(_token2022((12, b"\x01" * 8)))
    assert "truncated" in (short_delegate.error or "")


def test_on_unreadable_block():
    policy = load_policy()
    policy.token_extensions.on_unreadable = ExtensionAction.BLOCK
    screen = _screen(b"\x00" * 10, policy=policy)
    assert screen.block_reasons
    assert "blocking the buy" in screen.block_reasons[0]
    assert _plan(policy, screen).verdict == Verdict.BLOCK


def test_json_parsed_matches_base64_for_permanent_delegate():
    policy = load_policy()
    raw = _token2022((12, DELEGATE))
    from_bytes = _screen(raw, policy=policy)
    parsed = {
        "owner": TOKEN_2022_PROGRAM,
        "lamports": 1,
        "data": {
            "program": "spl-token-2022",
            "space": len(raw),
            "parsed": {
                "type": "mint",
                "info": {
                    "isInitialized": True,
                    "decimals": 6,
                    "supply": "1000000",
                    "mintAuthority": None,
                    "freezeAuthority": None,
                    "extensions": [
                        {
                            "extension": "permanentDelegate",
                            "state": {"delegate": _b58(DELEGATE)},
                        }
                    ],
                },
            },
        },
    }
    from_json = assess_mint_account("fixture-mint", parsed, policy)
    assert from_json.block_reasons == from_bytes.block_reasons
    assert from_json.details["permanent_delegate"] == _b58(DELEGATE)
    assert _plan(policy, from_json).verdict == Verdict.BLOCK


def test_json_parsed_transfer_hook_fee_and_frozen_state():
    policy = load_policy()
    value = {
        "owner": TOKEN_2022_PROGRAM,
        "data": {
            "parsed": {
                "type": "mint",
                "info": {
                    "isInitialized": True,
                    "decimals": 9,
                    "supply": "1",
                    "mintAuthority": None,
                    "freezeAuthority": None,
                    "extensions": [
                        {
                            "extension": "transferHook",
                            "state": {"authority": _b58(HOOK_AUTHORITY), "programId": _b58(HOOK)},
                        },
                        {
                            "extension": "transferFeeConfig",
                            "state": {
                                "olderTransferFee": {
                                    "epoch": "0",
                                    "maximumFee": "0",
                                    "transferFeeBasisPoints": 0,
                                },
                                "newerTransferFee": {
                                    "epoch": "9",
                                    "maximumFee": "5",
                                    "transferFeeBasisPoints": 150,
                                },
                            },
                        },
                        {
                            "extension": "defaultAccountState",
                            "state": {"accountState": "frozen"},
                        },
                    ],
                },
            }
        },
    }
    screen = assess_mint_account("fixture-mint", value, policy)
    assert any("not allowlisted" in r for r in screen.escalate_reasons)
    assert any("150 bps" in r for r in screen.escalate_reasons)
    assert any("created frozen" in r for r in screen.block_reasons)
    assert _plan(policy, screen).verdict == Verdict.BLOCK


def test_screen_mint_rejects_bad_pubkey_without_fetch():
    def _boom(_addr: str):
        raise AssertionError("fetch must not run")

    screen = screen_mint("not-a-mint", load_policy(), fetch=_boom)
    assert screen.readable is False
    assert "not a valid solana pubkey" in (screen.error or "")
    assert screen.escalate_reasons


def test_screen_mint_reads_rpc_envelope_via_injected_fetch():
    mint = new_unused_pubkey()
    raw = _token2022((3, CLOSE))
    seen: list[str] = []

    def fetch(addr: str):
        seen.append(addr)
        return {"context": {"slot": 42}, "value": _value(raw, TOKEN_2022_PROGRAM)}

    screen = screen_mint(mint, load_policy(), fetch=fetch)
    assert seen == [mint]
    assert any("close this mint" in r for r in screen.escalate_reasons)


def test_missing_account_and_rpc_error_escalate():
    mint = new_unused_pubkey()
    policy = load_policy()
    missing = screen_mint(mint, policy, fetch=lambda _a: {"context": {"slot": 1}, "value": None})
    assert missing.readable is False
    assert "does not exist" in (missing.error or "")
    assert "could not be read" in missing.escalate_reasons[0]

    def _down(_addr: str):
        raise RuntimeError("rpc down")

    failed = screen_mint(mint, policy, fetch=_down)
    assert "rpc down" in (failed.error or "")
    assert "could not be read" in failed.escalate_reasons[0]
    assert _plan(policy, failed).verdict == Verdict.ESCALATE
    assert _plan(policy, failed).pending is True


def _patch_offline(monkeypatch, account_value):
    monkeypatch.setattr(rug_mod, "PUMPSCANNER_AVAILABLE", False)
    monkeypatch.setattr(
        engine_mod,
        "simulate_check",
        lambda req: SimResult(ok=True, mode="intent_estimate"),
    )
    monkeypatch.setattr(engine_mod.STORE, "daily_spent_sol", lambda: 0.0)
    monkeypatch.setattr(
        "denybox.token2022.get_account_info",
        lambda _addr: {"context": {"slot": 1}, "value": account_value},
    )


def test_run_check_blocks_delegate_without_pumpscanner(monkeypatch):
    mint = new_unused_pubkey()
    _patch_offline(monkeypatch, _value(_token2022((12, DELEGATE)), TOKEN_2022_PROGRAM))
    result = run_check(
        CheckRequest(kind=IntentKind.SWAP, amount_sol=0.1, mint=mint, slippage_bps=50),
        load_policy(),
    )
    assert result.verdict == Verdict.BLOCK
    assert result.token_screen is not None and result.token_screen.readable is True
    assert any("permanent delegate" in r and _b58(DELEGATE) in r for r in result.reasons)
    assert any("rug check skipped" in r for r in result.reasons)


def test_run_check_clean_mint_approves_without_pumpscanner(monkeypatch):
    mint = new_unused_pubkey()
    _patch_offline(monkeypatch, _value(_token2022((18, b"\x00" * 64)), TOKEN_2022_PROGRAM))
    result = run_check(
        CheckRequest(kind=IntentKind.SWAP, amount_sol=0.1, mint=mint, slippage_bps=50),
        load_policy(),
    )
    assert result.verdict == Verdict.APPROVE
    assert result.pending is False
    assert any("rug check skipped" in r for r in result.reasons)
    assert any("token-2022 checks passed" in r for r in result.reasons)


def test_run_check_unreadable_mint_escalates_without_pumpscanner(monkeypatch):
    mint = new_unused_pubkey()
    _patch_offline(monkeypatch, None)
    result = run_check(
        CheckRequest(kind=IntentKind.SWAP, amount_sol=0.1, mint=mint, slippage_bps=50),
        load_policy(),
    )
    assert result.verdict == Verdict.ESCALATE
    assert result.pending is True
    assert any("escalating instead of approving" in r for r in result.reasons)


def test_raw_tx_buy_is_screened(monkeypatch):
    mint = new_unused_pubkey()
    _patch_offline(monkeypatch, _value(_token2022((9, b"")), TOKEN_2022_PROGRAM))
    result = run_check(
        CheckRequest(
            intent="execute unsigned route",
            kind=IntentKind.RAW_TX,
            amount_sol=0.1,
            mint=mint,
        ),
        load_policy(),
    )
    assert result.kind == IntentKind.RAW_TX
    assert result.verdict == Verdict.BLOCK
    assert any("non-transferable" in r for r in result.reasons)


def test_sol_transfer_does_not_read_a_mint(monkeypatch):
    def _boom(_addr: str):
        raise AssertionError("transfer must not read a mint")

    monkeypatch.setattr("denybox.token2022.get_account_info", _boom)
    monkeypatch.setattr(engine_mod.STORE, "daily_spent_sol", lambda: 0.0)
    allow = next(iter(load_policy().recipient_allowlist))
    result = run_check(
        CheckRequest(
            kind=IntentKind.TRANSFER_SOL,
            amount_sol=0.1,
            recipient=allow,
            force_fresh_recipient=False,
        ),
        load_policy(),
    )
    assert result.token_screen is None
    assert result.verdict == Verdict.APPROVE
