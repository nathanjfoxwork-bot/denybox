"""Owner policy loader + pure evaluation (no I/O except loading YAML)."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import yaml

from .models import CheckRequest, IntentKind, PolicyHit


class ExtensionAction(str, Enum):
    """What a token-mint finding does to the verdict."""

    OFF = "off"
    WARN = "warn"
    ESCALATE = "escalate"
    BLOCK = "block"


# on_unreadable cannot be turned off: a buy is never a silent approve.
_UNREADABLE_ACTIONS = frozenset({ExtensionAction.ESCALATE, ExtensionAction.BLOCK})


@dataclass
class TokenExtensionRules:
    """Owner knobs for SPL Token and Token-2022 mint checks."""

    on_unreadable: ExtensionAction = ExtensionAction.ESCALATE
    mint_authority: ExtensionAction = ExtensionAction.ESCALATE
    freeze_authority: ExtensionAction = ExtensionAction.ESCALATE
    permanent_delegate: ExtensionAction = ExtensionAction.BLOCK
    transfer_hook: ExtensionAction = ExtensionAction.ESCALATE
    transfer_hook_allowlist: set[str] = field(default_factory=set)
    transfer_fee_max_bps: int = 100
    transfer_fee: ExtensionAction = ExtensionAction.ESCALATE
    default_account_state_frozen: ExtensionAction = ExtensionAction.BLOCK
    non_transferable: ExtensionAction = ExtensionAction.BLOCK
    confidential_transfer: ExtensionAction = ExtensionAction.ESCALATE
    mint_close_authority: ExtensionAction = ExtensionAction.ESCALATE


_ACTION_FIELDS: tuple[tuple[str, ExtensionAction, Optional[frozenset[ExtensionAction]]], ...] = (
    ("on_unreadable", ExtensionAction.ESCALATE, _UNREADABLE_ACTIONS),
    ("mint_authority", ExtensionAction.ESCALATE, None),
    ("freeze_authority", ExtensionAction.ESCALATE, None),
    ("permanent_delegate", ExtensionAction.BLOCK, None),
    ("transfer_hook", ExtensionAction.ESCALATE, None),
    ("transfer_fee", ExtensionAction.ESCALATE, None),
    ("default_account_state_frozen", ExtensionAction.BLOCK, None),
    ("non_transferable", ExtensionAction.BLOCK, None),
    ("confidential_transfer", ExtensionAction.ESCALATE, None),
    ("mint_close_authority", ExtensionAction.ESCALATE, None),
)


ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Policy:
    raw: dict[str, Any]
    assumed_balance_sol: float = 12.5
    per_tx_sol_max: float = 0.5
    daily_sol_max: float = 2.0
    per_tx_usd_max: float = 100.0
    daily_usd_max: float = 400.0
    sol_usd_estimate: float = 150.0
    recipient_allowlist: set[str] = field(default_factory=set)
    recipient_denylist: set[str] = field(default_factory=set)
    block_fresh_wallets: bool = True
    fresh_wallet_max_sigs: int = 0
    program_allowlist: set[str] = field(default_factory=set)
    program_denylist: set[str] = field(default_factory=set)
    block_unlimited_approvals: bool = True
    unlimited_threshold_raw: int = 10**18
    max_slippage_bps: int = 300
    block_on_rug_fail: bool = True
    escalate_on_watch: bool = True
    approve_max_risk: int = 35
    escalate_max_risk: int = 65
    min_curve_progress_for_auto: float = 10.0
    require_human_on_escalate: bool = True
    token_extensions: TokenExtensionRules = field(default_factory=TokenExtensionRules)


def _parse_extension_action(
    field_name: str,
    value: Any,
    default: ExtensionAction,
    allowed: Optional[frozenset[ExtensionAction]],
) -> ExtensionAction:
    if value is None:
        action = default
    else:
        text = str(value).strip().lower()
        try:
            action = ExtensionAction(text)
        except ValueError:
            choices = ", ".join(item.value for item in ExtensionAction)
            raise ValueError(
                f"token_extensions.{field_name} must be one of {choices}, not {value!r}"
            ) from None
    if allowed is not None and action not in allowed:
        choices = ", ".join(item.value for item in allowed)
        raise ValueError(
            f"token_extensions.{field_name} must be one of {choices}, not {action.value!r}"
        )
    return action


def token_extension_rules_from(data: Any) -> TokenExtensionRules:
    """Build token-mint rules from the `token_extensions` YAML mapping."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("token_extensions must be a mapping")
    kwargs: dict[str, Any] = {}
    for name, default, allowed in _ACTION_FIELDS:
        kwargs[name] = _parse_extension_action(name, data.get(name), default, allowed)
    try:
        bps = int(data.get("transfer_fee_max_bps", 100))
    except (TypeError, ValueError) as e:
        raise ValueError("token_extensions.transfer_fee_max_bps must be an integer") from e
    if bps < 0:
        raise ValueError("token_extensions.transfer_fee_max_bps must be >= 0")
    allow_raw = data.get("transfer_hook_allowlist") or []
    if not isinstance(allow_raw, list):
        raise ValueError("token_extensions.transfer_hook_allowlist must be a list")
    kwargs["transfer_fee_max_bps"] = bps
    kwargs["transfer_hook_allowlist"] = {str(item).strip() for item in allow_raw if str(item).strip()}
    return TokenExtensionRules(**kwargs)


def load_policy(path: Path | None = None) -> Policy:
    p = path or (ROOT / "policy.yaml")
    with p.open() as f:
        raw = yaml.safe_load(f) or {}
    spend = raw.get("spend") or {}
    rec = raw.get("recipients") or {}
    prog = raw.get("programs") or {}
    appr = raw.get("approvals") or {}
    swaps = raw.get("swaps") or {}
    esc = raw.get("escalate") or {}
    return Policy(
        raw=raw,
        assumed_balance_sol=float(raw.get("assumed_balance_sol", 12.5)),
        per_tx_sol_max=float(spend.get("per_tx_sol_max", 0.5)),
        daily_sol_max=float(spend.get("daily_sol_max", 2.0)),
        per_tx_usd_max=float(spend.get("per_tx_usd_max", 100)),
        daily_usd_max=float(spend.get("daily_usd_max", 400)),
        sol_usd_estimate=float(spend.get("sol_usd_estimate", 150)),
        recipient_allowlist={s.strip() for s in (rec.get("allowlist") or []) if s},
        recipient_denylist={s.strip() for s in (rec.get("denylist") or []) if s},
        block_fresh_wallets=bool(rec.get("block_fresh_wallets", True)),
        fresh_wallet_max_sigs=int(rec.get("fresh_wallet_max_sigs", 0)),
        program_allowlist={s.strip() for s in (prog.get("allowlist") or []) if s},
        program_denylist={s.strip() for s in (prog.get("denylist") or []) if s},
        block_unlimited_approvals=bool(appr.get("block_unlimited_approvals", True)),
        unlimited_threshold_raw=int(appr.get("unlimited_threshold_raw", 10**18)),
        max_slippage_bps=int(swaps.get("max_slippage_bps", 300)),
        block_on_rug_fail=bool(swaps.get("block_on_rug_fail", True)),
        escalate_on_watch=bool(swaps.get("escalate_on_watch", True)),
        approve_max_risk=int(swaps.get("approve_max_risk", 35)),
        escalate_max_risk=int(swaps.get("escalate_max_risk", 65)),
        min_curve_progress_for_auto=float(swaps.get("min_curve_progress_for_auto", 10)),
        require_human_on_escalate=bool(esc.get("require_human", True)),
        token_extensions=token_extension_rules_from(raw.get("token_extensions")),
    )


def infer_kind(req: CheckRequest) -> IntentKind:
    if req.kind:
        return req.kind
    if req.unsigned_tx:
        return IntentKind.RAW_TX
    text = (req.intent or "").lower()
    # "buy" is a swap unless the sentence is already a SOL transfer.
    if "swap" in text or req.mint or ("buy" in text and "transfer" not in text):
        return IntentKind.SWAP
    if "approve" in text or req.unlimited_approval or req.approve_amount_raw is not None:
        return IntentKind.APPROVE
    if "transfer" in text or req.recipient or req.amount_sol is not None:
        return IntentKind.TRANSFER_SOL
    return IntentKind.UNKNOWN


def parse_intent_fields(req: CheckRequest) -> CheckRequest:
    """Best-effort parse of free-text intent into structured fields."""
    data = req.model_dump()
    text = (req.intent or "").strip()
    if not text:
        data["kind"] = infer_kind(req)
        return CheckRequest(**data)

    lower = text.lower()
    # transfer 0.1 SOL to ADDR
    if "transfer" in lower and "sol" in lower:
        data["kind"] = IntentKind.TRANSFER_SOL
        parts = text.split()
        for i, p in enumerate(parts):
            try:
                if data.get("amount_sol") is None:
                    data["amount_sol"] = float(p)
            except ValueError:
                pass
            if p.lower() == "to" and i + 1 < len(parts) and not data.get("recipient"):
                data["recipient"] = parts[i + 1].strip(",.")
    # swap 0.2 SOL for MINT
    elif "swap" in lower or "buy" in lower:
        data["kind"] = IntentKind.SWAP
        parts = text.split()
        for i, p in enumerate(parts):
            try:
                if data.get("amount_sol") is None:
                    data["amount_sol"] = float(p)
            except ValueError:
                pass
            if p.lower() in ("for", "of", "token") and i + 1 < len(parts) and not data.get("mint"):
                cand = parts[i + 1].strip(",.")
                if cand.lower() not in ("token", "sol"):
                    data["mint"] = cand
    elif "approve" in lower:
        data["kind"] = IntentKind.APPROVE
        if "unlimited" in lower or "max" in lower:
            data["unlimited_approval"] = True

    data["kind"] = data.get("kind") or infer_kind(req)
    return CheckRequest(**data)


@dataclass
class PolicyEval:
    hits: list[PolicyHit]
    hard_block_reasons: list[str]
    escalate_reasons: list[str]
    risk_delta: int  # added to risk score


def evaluate_policy(
    req: CheckRequest,
    policy: Policy,
    *,
    daily_spent_sol: float = 0.0,
    recipient_sig_count: Optional[int] = None,
) -> PolicyEval:
    hits: list[PolicyHit] = []
    hard: list[str] = []
    escalate: list[str] = []
    risk = 0

    amount = float(req.amount_sol or 0.0)
    usd = amount * policy.sol_usd_estimate

    # Per-tx SOL cap
    if amount > policy.per_tx_sol_max:
        hits.append(PolicyHit("per_tx_sol_cap", False, f"{amount} > {policy.per_tx_sol_max} SOL"))
        hard.append(f"per-tx spend {amount} SOL exceeds cap of {policy.per_tx_sol_max} SOL")
        risk += 40
    else:
        hits.append(PolicyHit("per_tx_sol_cap", True, f"{amount} <= {policy.per_tx_sol_max} SOL"))

    # Daily SOL cap
    if daily_spent_sol + amount > policy.daily_sol_max:
        hits.append(
            PolicyHit(
                "daily_sol_cap",
                False,
                f"{daily_spent_sol + amount:.4f} > {policy.daily_sol_max} SOL",
            )
        )
        hard.append(
            f"daily spend would be {daily_spent_sol + amount:.4f} SOL (cap {policy.daily_sol_max})"
        )
        risk += 30
    else:
        hits.append(
            PolicyHit(
                "daily_sol_cap",
                True,
                f"{daily_spent_sol + amount:.4f} <= {policy.daily_sol_max} SOL",
            )
        )

    # USD soft caps
    if usd > policy.per_tx_usd_max:
        hits.append(PolicyHit("per_tx_usd_cap", False, f"${usd:.0f} > ${policy.per_tx_usd_max}"))
        hard.append(f"per-tx ~${usd:.0f} exceeds USD cap ${policy.per_tx_usd_max}")
        risk += 20
    else:
        hits.append(PolicyHit("per_tx_usd_cap", True, f"${usd:.0f} <= ${policy.per_tx_usd_max}"))

    # Drain heuristic: sending most of the balance
    if policy.assumed_balance_sol > 0 and amount >= policy.assumed_balance_sol * 0.8:
        hits.append(
            PolicyHit(
                "drain_heuristic",
                False,
                f"{amount} SOL is >=80% of assumed balance {policy.assumed_balance_sol}",
            )
        )
        hard.append(
            f"looks like a drain: {amount} SOL is most of the wallet "
            f"({policy.assumed_balance_sol} SOL assumed)"
        )
        risk += 35
    else:
        hits.append(PolicyHit("drain_heuristic", True, "amount well below wallet balance"))

    # Recipient denylist
    recip = (req.recipient or "").strip()
    if recip and recip in policy.recipient_denylist:
        hits.append(PolicyHit("recipient_denylist", False, recip))
        hard.append(f"recipient {recip[:8]}… is on the denylist")
        risk += 50
    elif recip:
        hits.append(PolicyHit("recipient_denylist", True, "not denylisted"))

    # Recipient allowlist (for transfers)
    kind = req.kind or IntentKind.UNKNOWN
    if kind == IntentKind.TRANSFER_SOL and recip:
        if policy.recipient_allowlist and recip not in policy.recipient_allowlist:
            hits.append(PolicyHit("recipient_allowlist", False, recip))
            # Not always hard-block: escalate if small, block if large/fresh handled elsewhere
            escalate.append(f"recipient {recip[:8]}… is not on the allowlist")
            risk += 25
        else:
            hits.append(PolicyHit("recipient_allowlist", True, "allowlisted or open"))

    # Fresh wallet
    if kind == IntentKind.TRANSFER_SOL and recip and policy.block_fresh_wallets:
        is_fresh = False
        if req.force_fresh_recipient is True:
            is_fresh = True
        elif req.force_fresh_recipient is False:
            is_fresh = False
        elif recipient_sig_count is not None:
            is_fresh = recipient_sig_count <= policy.fresh_wallet_max_sigs
        if is_fresh:
            hits.append(PolicyHit("fresh_wallet", False, f"sigs={recipient_sig_count}"))
            hard.append("recipient looks like a brand-new wallet (0 prior activity)")
            risk += 40
        else:
            hits.append(PolicyHit("fresh_wallet", True, f"sigs={recipient_sig_count}"))

    # Programs
    if req.programs:
        denied = [p for p in req.programs if p in policy.program_denylist]
        if denied:
            hits.append(PolicyHit("program_denylist", False, ",".join(denied)))
            hard.append(f"touches denylisted program(s): {', '.join(denied)}")
            risk += 40
        else:
            hits.append(PolicyHit("program_denylist", True, "clean"))
        if policy.program_allowlist:
            bad = [p for p in req.programs if p not in policy.program_allowlist]
            if bad:
                hits.append(PolicyHit("program_allowlist", False, ",".join(bad)))
                hard.append(f"touches non-allowlisted program(s): {', '.join(x[:8]+'…' for x in bad)}")
                risk += 30
            else:
                hits.append(PolicyHit("program_allowlist", True, "all allowed"))

    # Unlimited approvals
    if policy.block_unlimited_approvals:
        unlimited = req.unlimited_approval
        if req.approve_amount_raw is not None and req.approve_amount_raw >= policy.unlimited_threshold_raw:
            unlimited = True
        if kind == IntentKind.APPROVE and unlimited:
            hits.append(PolicyHit("unlimited_approval", False, "blocked"))
            hard.append("unlimited token approval / delegation is blocked by policy")
            risk += 45
        else:
            hits.append(PolicyHit("unlimited_approval", True, "ok"))

    # Slippage
    if kind == IntentKind.SWAP and req.slippage_bps is not None:
        if req.slippage_bps > policy.max_slippage_bps:
            hits.append(
                PolicyHit(
                    "max_slippage",
                    False,
                    f"{req.slippage_bps} > {policy.max_slippage_bps} bps",
                )
            )
            hard.append(
                f"slippage {req.slippage_bps} bps exceeds max {policy.max_slippage_bps} bps"
            )
            risk += 20
        else:
            hits.append(PolicyHit("max_slippage", True, f"{req.slippage_bps} bps ok"))

    return PolicyEval(hits=hits, hard_block_reasons=hard, escalate_reasons=escalate, risk_delta=risk)
