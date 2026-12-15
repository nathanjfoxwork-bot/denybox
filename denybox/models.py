"""Shared request/response models."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import uuid4

from pydantic import BaseModel, Field


class Verdict(str, Enum):
    APPROVE = "APPROVE"
    BLOCK = "BLOCK"
    ESCALATE = "ESCALATE"


class IntentKind(str, Enum):
    TRANSFER_SOL = "transfer_sol"
    SWAP = "swap"
    APPROVE = "approve"
    RAW_TX = "raw_tx"
    UNKNOWN = "unknown"


class CheckRequest(BaseModel):
    """What an agent submits before signing."""

    agent_id: str = "demo-agent"
    intent: Optional[str] = None  # e.g. "transfer 0.1 SOL to ADDR" or "swap 0.2 SOL for MINT"
    kind: Optional[IntentKind] = None
    amount_sol: Optional[float] = None
    recipient: Optional[str] = None
    mint: Optional[str] = None
    slippage_bps: Optional[int] = None
    # Base64 or base58 unsigned tx (optional). Demo rarely needs a real one.
    unsigned_tx: Optional[str] = None
    programs: list[str] = Field(default_factory=list)
    # Unlimited approve flag if agent admits it.
    unlimited_approval: bool = False
    approve_amount_raw: Optional[int] = None
    # Demo/testing: force recipient "fresh" without RPC.
    force_fresh_recipient: Optional[bool] = None
    # Demo/testing: inject rug screen snapshot fields.
    rug_override: Optional[dict[str, Any]] = None
    meta: dict[str, Any] = Field(default_factory=dict)


@dataclass
class PolicyHit:
    rule: str
    passed: bool
    detail: str


class SimResult(BaseModel):
    ok: bool
    mode: str  # "rpc_simulate" | "intent_estimate" | "skipped"
    balance_changes: list[dict[str, Any]] = Field(default_factory=list)
    programs_touched: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    error: Optional[str] = None


class RugResult(BaseModel):
    ran: bool
    mint: Optional[str] = None
    passed: Optional[bool] = None
    scanner_verdict: Optional[str] = None  # SKIP | WATCH | VALID SETUP
    scanner_score: Optional[int] = None  # 0-10 from pumpscanner
    red_flags: list[str] = Field(default_factory=list)
    green_flags: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None


class TokenScreen(BaseModel):
    """SPL Token / Token-2022 mint screen. Independent of pumpscanner."""

    ran: bool = True
    mint: Optional[str] = None
    owner: Optional[str] = None
    program: Optional[str] = None  # "spl-token" | "token-2022"
    readable: bool = True
    extensions: list[str] = Field(default_factory=list)
    block_reasons: list[str] = Field(default_factory=list)
    escalate_reasons: list[str] = Field(default_factory=list)
    warn_reasons: list[str] = Field(default_factory=list)
    info_reasons: list[str] = Field(default_factory=list)
    risk_delta: int = 0
    error: Optional[str] = None
    details: dict[str, Any] = Field(default_factory=dict)


class CheckResult(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:12])
    ts: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    agent_id: str
    intent: Optional[str] = None
    kind: IntentKind = IntentKind.UNKNOWN
    amount_sol: Optional[float] = None
    recipient: Optional[str] = None
    mint: Optional[str] = None
    verdict: Verdict
    risk_score: int  # 0-100, higher = riskier
    reasons: list[str] = Field(default_factory=list)
    policy_hits: list[PolicyHit] = Field(default_factory=list)
    simulation: Optional[SimResult] = None
    rug: Optional[RugResult] = None
    token_screen: Optional[TokenScreen] = None
    pending: bool = False
    human_decision: Optional[str] = None  # APPROVE | DENY after escalate
    human_decided_at: Optional[str] = None
    # Echo of request.meta so demo/fallback flags surface in the API result.
    meta: dict[str, Any] = Field(default_factory=dict)


class PendingAction(BaseModel):
    decision: str  # APPROVE | DENY
    note: Optional[str] = None
