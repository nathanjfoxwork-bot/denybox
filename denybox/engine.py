"""Core check pipeline: parse → policy → simulate → rug + token mint → verdict."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from .models import (
    CheckRequest,
    CheckResult,
    IntentKind,
    RugResult,
    TokenScreen,
    Verdict,
)
from .notify import notify_escalate
from .policy import Policy, PolicyEval, evaluate_policy, parse_intent_fields
from .rug import enrich_and_score, score_from_snapshot_fields
from .simulate import recipient_signature_count, simulate_check
from .store import STORE
from .token2022 import screen_mint


def _clamp(n: int, lo: int = 0, hi: int = 100) -> int:
    return max(lo, min(hi, n))


@dataclass
class VerdictPlan:
    verdict: Verdict
    risk_score: int
    reasons: list[str]
    pending: bool


def _screens_mint(kind: IntentKind, req: CheckRequest) -> bool:
    """True when this check is a buy or swap that names a mint."""
    if not (req.mint or "").strip():
        return False
    return kind in (IntentKind.SWAP, IntentKind.RAW_TX)


def decide_verdict(
    *,
    kind: IntentKind,
    req: CheckRequest,
    policy: Policy,
    pol: PolicyEval,
    rug: Optional[RugResult],
    sim_error: Optional[str] = None,
    sim_mode: str = "intent_estimate",
    token_screen: Optional[TokenScreen] = None,
) -> VerdictPlan:
    """Pure verdict logic — unit-tested."""
    risk = 10
    risk += pol.risk_delta
    reasons: list[str] = []
    token_blocks: list[str] = []
    token_escalates: list[str] = []
    if token_screen is not None:
        token_blocks = list(token_screen.block_reasons)
        token_escalates = list(token_screen.escalate_reasons)
        risk += int(token_screen.risk_delta)
    reasons.extend(pol.hard_block_reasons)
    reasons.extend(pol.escalate_reasons)
    reasons.extend(token_blocks)
    reasons.extend(token_escalates)
    if token_screen is not None:
        reasons.extend(token_screen.warn_reasons)
        reasons.extend(token_screen.info_reasons)

    if sim_mode in ("intent_estimate", "intent_estimate_fallback"):
        risk += 5
    if sim_error and sim_mode == "rpc_simulate":
        risk += 15
        reasons.append(f"simulation error: {sim_error}")

    if rug and not rug.ran:
        # Rug screen was requested but could not run (pumpscanner missing). Say so loudly.
        for r in rug.reasons[:1]:
            reasons.append(r)
    if rug and rug.ran:
        if rug.passed is False or rug.scanner_verdict == "SKIP":
            risk += 45
            for r in rug.reasons[:6]:
                reasons.append(f"rug:{r}")
            if policy.block_on_rug_fail:
                reasons.append("rug screen FAILED — token looks unsafe")
        elif rug.scanner_verdict == "WATCH":
            risk += 25
            reasons.append("rug screen WATCH — borderline token")
            if policy.escalate_on_watch:
                pol.escalate_reasons.append("borderline rug screen (WATCH)")
                reasons.append("borderline rug screen (WATCH)")
        else:
            risk -= 10
            reasons.append("rug screen passed")

        cp = (rug.details or {}).get("curve_progress_pct")
        if cp is not None and float(cp) < policy.min_curve_progress_for_auto:
            risk += 15
            msg = f"token curve only {float(cp):.1f}% — too fresh for auto-approve"
            pol.escalate_reasons.append(msg)
            reasons.append(msg)

    risk = _clamp(risk)

    verdict = Verdict.APPROVE
    if pol.hard_block_reasons or token_blocks:
        verdict = Verdict.BLOCK
    elif rug and rug.ran and policy.block_on_rug_fail and (
        rug.passed is False or rug.scanner_verdict == "SKIP"
    ):
        verdict = Verdict.BLOCK
    elif risk > policy.escalate_max_risk:
        verdict = Verdict.BLOCK
        reasons.append(f"risk score {risk} above block threshold {policy.escalate_max_risk}")
    elif pol.escalate_reasons or token_escalates or risk > policy.approve_max_risk:
        verdict = Verdict.ESCALATE
        for e in pol.escalate_reasons:
            if e not in reasons:
                reasons.append(e)
        reasons.append(f"risk score {risk} needs a human")
    else:
        verdict = Verdict.APPROVE
        if not reasons:
            reasons.append("all policy checks passed")

    # Allowlisted small transfer stays APPROVE
    if (
        verdict == Verdict.ESCALATE
        and not token_blocks
        and not token_escalates
        and kind == IntentKind.TRANSFER_SOL
        and req.recipient
        and req.recipient in policy.recipient_allowlist
        and float(req.amount_sol or 0) <= policy.per_tx_sol_max
        and not pol.hard_block_reasons
        and risk <= policy.approve_max_risk + 10
    ):
        verdict = Verdict.APPROVE
        reasons = [r for r in reasons if "allowlist" not in r and "needs a human" not in r]
        if not reasons:
            reasons.append("allowlisted recipient, within caps")

    pending = verdict == Verdict.ESCALATE and policy.require_human_on_escalate
    # de-dupe reasons preserve order
    seen = set()
    uniq = []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    return VerdictPlan(verdict=verdict, risk_score=risk, reasons=uniq, pending=pending)


def run_check(req: CheckRequest, policy: Policy) -> CheckResult:
    req = parse_intent_fields(req)
    kind = req.kind or IntentKind.UNKNOWN

    sig_count: Optional[int] = None
    if (
        kind == IntentKind.TRANSFER_SOL
        and req.recipient
        and policy.block_fresh_wallets
        and req.force_fresh_recipient is None
    ):
        sig_count = recipient_signature_count(req.recipient)

    daily = STORE.daily_spent_sol()
    pol = evaluate_policy(
        req,
        policy,
        daily_spent_sol=daily,
        recipient_sig_count=sig_count,
    )

    sim = simulate_check(req)

    rug: Optional[RugResult] = None
    meta = dict(req.meta or {})
    if kind == IntentKind.SWAP and req.mint:
        if req.rug_override is not None:
            logging.getLogger("denybox.engine").warning(
                "rug_override in use for mint=%s — not live enrichment (fallback)",
                (req.mint or "")[:12],
            )
            rug = score_from_snapshot_fields(req.mint, req.rug_override)
            rug.details = {
                **(rug.details or {}),
                "fallback": True,
                "fallback_reason": "rug_override",
                "source": (req.rug_override or {}).get("source") or "override",
            }
            meta.setdefault("fallback", True)
            meta.setdefault("fallback_reason", "rug_override")
            meta.setdefault("sim_source", meta.get("sim") or "intent_estimate")
        else:
            rug = enrich_and_score(req.mint)

    token_screen: Optional[TokenScreen] = None
    if _screens_mint(kind, req):
        token_screen = screen_mint(req.mint or "", policy)

    plan = decide_verdict(
        kind=kind,
        req=req,
        policy=policy,
        pol=pol,
        rug=rug,
        sim_error=sim.error,
        sim_mode=sim.mode,
        token_screen=token_screen,
    )

    # Surface sim fallback on the echoed meta when RPC fell back.
    if sim and sim.mode == "intent_estimate_fallback":
        meta.setdefault("fallback", True)
        meta.setdefault("sim_source", "intent_estimate_fallback")
        meta.setdefault(
            "fallback_reason",
            meta.get("fallback_reason") or "simulateTransaction RPC unavailable",
        )
    elif sim and sim.mode == "intent_estimate":
        meta.setdefault("sim_source", "intent_estimate")
    elif sim and sim.mode == "rpc_simulate":
        meta.setdefault("sim_source", "rpc_simulate")

    result = CheckResult(
        agent_id=req.agent_id,
        intent=req.intent,
        kind=kind,
        amount_sol=req.amount_sol,
        recipient=req.recipient,
        mint=req.mint,
        verdict=plan.verdict,
        risk_score=plan.risk_score,
        reasons=plan.reasons,
        policy_hits=pol.hits,
        simulation=sim,
        rug=rug,
        token_screen=token_screen,
        pending=plan.pending,
        meta=meta,
    )

    if plan.verdict == Verdict.APPROVE and req.amount_sol:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        STORE._daily_spent[day] = STORE._daily_spent.get(day, 0.0) + float(req.amount_sol)

    STORE.add(result)

    if plan.pending:
        notify_escalate(result)

    return result
