"""Rug screen is optional: when pumpscanner is missing it is skipped cleanly, never a silent pass."""
from __future__ import annotations

from denybox import rug as rug_mod
from denybox.engine import decide_verdict
from denybox.models import CheckRequest, IntentKind
from denybox.policy import evaluate_policy, load_policy


def test_rug_skipped_cleanly_when_pumpscanner_unavailable(monkeypatch):
    monkeypatch.setattr(rug_mod, "PUMPSCANNER_AVAILABLE", False)
    res = rug_mod.enrich_and_score("SomeMint1111111111111111111111111111111111")
    assert res.ran is False
    assert res.passed is None
    assert res.error == "pumpscanner_unavailable"
    assert "rug check skipped" in res.reasons[0]
    res2 = rug_mod.score_from_snapshot_fields("SomeMint", {"top10_pct": 99})
    assert res2.ran is False


def test_verdict_notes_skipped_rug_check():
    policy = load_policy()
    req = CheckRequest(agent_id="t", intent="swap 0.1 SOL for X", kind=IntentKind.SWAP, amount_sol=0.1, mint="X")
    plan = decide_verdict(
        kind=IntentKind.SWAP,
        req=req,
        policy=policy,
        pol=evaluate_policy(req, policy, recipient_sig_count=10),
        rug=rug_mod.skipped_result("X"),
    )
    assert any("rug check skipped" in r for r in plan.reasons)
