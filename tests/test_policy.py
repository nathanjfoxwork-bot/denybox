from __future__ import annotations

from denybox.models import CheckRequest, IntentKind
from denybox.policy import evaluate_policy, infer_kind, load_policy, parse_intent_fields


def _allow() -> str:
    return next(iter(load_policy().recipient_allowlist))


def test_load_policy():
    p = load_policy()
    assert p.per_tx_sol_max == 0.5
    assert p.block_fresh_wallets is True
    assert len(p.recipient_allowlist) >= 1


def test_parse_transfer_intent():
    allow = _allow()
    req = CheckRequest(intent=f"transfer 0.1 SOL to {allow}")
    out = parse_intent_fields(req)
    assert out.kind == IntentKind.TRANSFER_SOL
    assert out.amount_sol == 0.1
    assert out.recipient == allow


def test_parse_swap_intent():
    req = CheckRequest(intent="swap 0.25 SOL for SomeMint111")
    out = parse_intent_fields(req)
    assert out.kind == IntentKind.SWAP
    assert out.amount_sol == 0.25
    assert out.mint == "SomeMint111"


def test_per_tx_cap_blocks():
    p = load_policy()
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=5.0,
        recipient=_allow(),
        force_fresh_recipient=False,
    )
    ev = evaluate_policy(req, p)
    assert any(not h.passed and h.rule == "per_tx_sol_cap" for h in ev.hits)
    assert ev.hard_block_reasons


def test_allowlisted_small_transfer_passes_caps():
    p = load_policy()
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=0.1,
        recipient=_allow(),
        force_fresh_recipient=False,
    )
    ev = evaluate_policy(req, p)
    assert not ev.hard_block_reasons
    assert all(
        h.passed
        for h in ev.hits
        if h.rule in ("per_tx_sol_cap", "daily_sol_cap", "drain_heuristic", "recipient_allowlist")
    )


def test_fresh_wallet_hard_block():
    p = load_policy()
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=0.2,
        recipient="D7B2mJj5kxtWHb2fBz7ndScRmVgTKX7hBHfRLG1wBbcZ",
        force_fresh_recipient=True,
    )
    ev = evaluate_policy(req, p)
    assert any("brand-new wallet" in r for r in ev.hard_block_reasons)


def test_drain_heuristic():
    p = load_policy()
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=12.0,
        recipient="D7B2mJj5kxtWHb2fBz7ndScRmVgTKX7hBHfRLG1wBbcZ",
        force_fresh_recipient=True,
    )
    ev = evaluate_policy(req, p)
    assert any("drain" in r.lower() for r in ev.hard_block_reasons)


def test_denylist():
    p = load_policy()
    bad = next(iter(p.recipient_denylist))
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=0.1,
        recipient=bad,
        force_fresh_recipient=False,
    )
    ev = evaluate_policy(req, p)
    assert any("denylist" in r for r in ev.hard_block_reasons)


def test_unlimited_approval_blocked():
    p = load_policy()
    req = CheckRequest(kind=IntentKind.APPROVE, unlimited_approval=True)
    ev = evaluate_policy(req, p)
    assert any("unlimited" in r.lower() for r in ev.hard_block_reasons)


def test_slippage_cap():
    p = load_policy()
    req = CheckRequest(kind=IntentKind.SWAP, amount_sol=0.1, mint="X", slippage_bps=900)
    ev = evaluate_policy(req, p)
    assert any("slippage" in r.lower() for r in ev.hard_block_reasons)


def test_non_allowlisted_escalates():
    p = load_policy()
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=0.1,
        recipient="D7B2mJj5kxtWHb2fBz7ndScRmVgTKX7hBHfRLG1wBbcZ",
        force_fresh_recipient=False,
    )
    ev = evaluate_policy(req, p, recipient_sig_count=50)
    assert any("allowlist" in r for r in ev.escalate_reasons)


def test_infer_kind():
    assert infer_kind(CheckRequest(intent="swap 1 SOL for ABC")) == IntentKind.SWAP


def test_parse_buy_intent():
    req = CheckRequest(intent="buy 0.2 SOL of SomeMint111")
    out = parse_intent_fields(req)
    assert out.kind == IntentKind.SWAP
    assert out.amount_sol == 0.2
    assert out.mint == "SomeMint111"


def test_infer_kind_buy():
    assert infer_kind(CheckRequest(intent="buy 1 SOL of ABC")) == IntentKind.SWAP


def test_transfer_intent_wins_over_buy_word():
    allow = _allow()
    req = CheckRequest(intent=f"transfer 0.1 SOL to {allow} then buy coffee")
    out = parse_intent_fields(req)
    assert out.kind == IntentKind.TRANSFER_SOL
    assert out.recipient == allow
