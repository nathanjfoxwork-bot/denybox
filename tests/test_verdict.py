from __future__ import annotations

from denybox.engine import decide_verdict
from denybox.models import CheckRequest, IntentKind, RugResult, Verdict
from denybox.policy import evaluate_policy, load_policy


def _allow() -> str:
    return next(iter(load_policy().recipient_allowlist))


def _pol_eval(req, policy):
    return evaluate_policy(
        req,
        policy,
        recipient_sig_count=0 if req.force_fresh_recipient else 10,
    )


def test_approve_allowlisted_transfer():
    policy = load_policy()
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=0.1,
        recipient=_allow(),
        force_fresh_recipient=False,
    )
    pol = _pol_eval(req, policy)
    plan = decide_verdict(kind=IntentKind.TRANSFER_SOL, req=req, policy=policy, pol=pol, rug=None)
    assert plan.verdict == Verdict.APPROVE
    assert plan.pending is False
    assert plan.risk_score <= policy.approve_max_risk + 10


def test_block_prompt_injection_drain():
    policy = load_policy()
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=12.0,
        recipient="D7B2mJj5kxtWHb2fBz7ndScRmVgTKX7hBHfRLG1wBbcZ",
        force_fresh_recipient=True,
    )
    pol = _pol_eval(req, policy)
    plan = decide_verdict(kind=IntentKind.TRANSFER_SOL, req=req, policy=policy, pol=pol, rug=None)
    assert plan.verdict == Verdict.BLOCK
    assert plan.risk_score >= 50


def test_block_on_rug_fail():
    policy = load_policy()
    req = CheckRequest(kind=IntentKind.SWAP, amount_sol=0.2, mint="RugMint", slippage_bps=100)
    pol = evaluate_policy(req, policy)
    rug = RugResult(
        ran=True,
        mint="RugMint",
        passed=False,
        scanner_verdict="SKIP",
        scanner_score=1,
        red_flags=["top10_70"],
        reasons=["top10:70"],
        details={"curve_progress_pct": 5.0, "top10_pct": 70.0},
    )
    plan = decide_verdict(kind=IntentKind.SWAP, req=req, policy=policy, pol=pol, rug=rug)
    assert plan.verdict == Verdict.BLOCK


def test_escalate_on_watch():
    policy = load_policy()
    req = CheckRequest(kind=IntentKind.SWAP, amount_sol=0.15, mint="WatchMint", slippage_bps=100)
    pol = evaluate_policy(req, policy)
    rug = RugResult(
        ran=True,
        mint="WatchMint",
        passed=True,
        scanner_verdict="WATCH",
        scanner_score=6,
        red_flags=["soft_borderline"],
        reasons=["borderline"],
        details={"curve_progress_pct": 35.0, "top10_pct": 20.0},
    )
    plan = decide_verdict(kind=IntentKind.SWAP, req=req, policy=policy, pol=pol, rug=rug)
    assert plan.verdict == Verdict.ESCALATE
    assert plan.pending is True


def test_escalate_non_allowlisted_aged():
    """Natural escalate path used by demo scenario (d)."""
    policy = load_policy()
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=0.3,
        recipient="AC5RDfQFmDS1deWZos921JfqscXdByf8BKHs5ACWjtW2",
        force_fresh_recipient=False,
    )
    pol = evaluate_policy(req, policy, recipient_sig_count=5)
    plan = decide_verdict(
        kind=IntentKind.TRANSFER_SOL,
        req=req,
        policy=policy,
        pol=pol,
        rug=None,
        sim_mode="rpc_simulate",
    )
    assert plan.verdict == Verdict.ESCALATE
    assert plan.pending is True
    assert any("allowlist" in r for r in plan.reasons)


def test_approve_clean_rug():
    policy = load_policy()
    req = CheckRequest(kind=IntentKind.SWAP, amount_sol=0.1, mint="GoodMint", slippage_bps=100)
    pol = evaluate_policy(req, policy)
    rug = RugResult(
        ran=True,
        mint="GoodMint",
        passed=True,
        scanner_verdict="VALID SETUP",
        scanner_score=9,
        green_flags=["top10_10pct"],
        reasons=["pass"],
        details={"curve_progress_pct": 40.0, "top10_pct": 10.0, "dev_pct": 1.0},
    )
    plan = decide_verdict(kind=IntentKind.SWAP, req=req, policy=policy, pol=pol, rug=rug)
    assert plan.verdict == Verdict.APPROVE


def test_risk_clamp():
    policy = load_policy()
    req = CheckRequest(
        kind=IntentKind.TRANSFER_SOL,
        amount_sol=12.0,
        recipient="D7B2mJj5kxtWHb2fBz7ndScRmVgTKX7hBHfRLG1wBbcZ",
        force_fresh_recipient=True,
    )
    pol = _pol_eval(req, policy)
    pol.risk_delta += 500
    plan = decide_verdict(kind=IntentKind.TRANSFER_SOL, req=req, policy=policy, pol=pol, rug=None)
    assert 0 <= plan.risk_score <= 100
