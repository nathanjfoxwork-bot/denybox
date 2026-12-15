"""Regression: fetch_fresh_pump_token must not silently None under a running loop."""
from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import patch

import pytest

from denybox.rug import (
    PUMPSCANNER_AVAILABLE,
    FreshTokenFetch,
    _run_coro_sync,
    fetch_fresh_pump_token,
    fetch_fresh_pump_token_async,
)


SAMPLE_MSG = {
    "mint": "FreshMint1111111111111111111111111111111",
    "name": "Fresh",
    "symbol": "FRSH",
    "traderPublicKey": "Creator1111111111111111111111111111111",
    "bondingCurveKey": "Curve111111111111111111111111111111111",
    "signature": "sig",
    "initialBuy": 1.0,
    "vSolInBondingCurve": 30.0,
}


class _FakeWs:
    def __init__(self, messages: list[Any]):
        self._messages = list(messages)
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)

    async def recv(self) -> str:
        if not self._messages:
            await asyncio.sleep(60)
            raise asyncio.TimeoutError()
        msg = self._messages.pop(0)
        if isinstance(msg, BaseException):
            raise msg
        if isinstance(msg, dict):
            return json.dumps(msg)
        return str(msg)

    async def __aenter__(self) -> "_FakeWs":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


def _patch_ws(messages: list[Any]):
    fake = _FakeWs(messages)

    def connect(*_a, **_kw):
        return fake

    return patch("websockets.connect", side_effect=connect), fake


def test_async_fetch_returns_token_when_ws_emits_create():
    p, fake = _patch_ws([SAMPLE_MSG])

    async def _run():
        with p:
            return await fetch_fresh_pump_token_async(timeout_sec=2.0)

    result = asyncio.run(_run())
    assert result.ok
    assert result.token is not None
    assert result.token["mint"] == SAMPLE_MSG["mint"]
    assert result.source == "pumpportal_ws"
    assert result.error is None
    assert fake.sent


def test_async_fetch_timeout_is_loud_not_silent_none():
    p, _fake = _patch_ws([{"hello": "world"}])

    async def _run():
        with p:
            return await fetch_fresh_pump_token_async(timeout_sec=0.3)

    result = asyncio.run(_run())
    assert not result.ok
    assert result.token is None
    assert result.error is not None
    assert "timed out" in result.error.lower() or "timeout" in result.error.lower()
    assert result.source == "none"


def test_async_fetch_ws_error_is_loud():
    def boom(*_a, **_kw):
        raise ConnectionError("ws down")

    async def _run():
        with patch("websockets.connect", side_effect=boom):
            return await fetch_fresh_pump_token_async(timeout_sec=1.0)

    result = asyncio.run(_run())
    assert not result.ok
    assert result.token is None
    assert result.error is not None
    assert "ws down" in result.error or "pumpportal" in result.error.lower()


def test_sync_fetch_works_with_no_running_loop():
    token = {
        "mint": "M",
        "name": "n",
        "symbol": "s",
        "source": "pumpportal_ws",
    }

    async def fake_async(timeout_sec: float = 20.0) -> FreshTokenFetch:
        return FreshTokenFetch(token=token, source="pumpportal_ws")

    with patch("denybox.rug.fetch_fresh_pump_token_async", side_effect=fake_async):
        result = fetch_fresh_pump_token(timeout_sec=1.0)
    assert result.ok
    assert result.token["mint"] == "M"


def test_sync_fetch_inside_running_loop_does_not_silently_none():
    """Bug regression: asyncio.run under a running loop used to raise → bare except → None.

    Sync wrapper called FROM inside a running loop must still return FreshTokenFetch
    (worker-thread offload), never a silent None / empty ok.
    """
    token = {
        "mint": "LoopMint111111111111111111111111111111",
        "name": "Loop",
        "symbol": "LOOP",
        "source": "pumpportal_ws",
    }

    async def fake_async(timeout_sec: float = 20.0) -> FreshTokenFetch:
        return FreshTokenFetch(token=token, source="pumpportal_ws")

    async def call_sync_from_async() -> FreshTokenFetch:
        with patch("denybox.rug.fetch_fresh_pump_token_async", side_effect=fake_async):
            return fetch_fresh_pump_token(timeout_sec=1.0)

    result = asyncio.run(call_sync_from_async())
    assert isinstance(result, FreshTokenFetch)
    assert result.ok, f"expected ok fetch inside loop, got error={result.error!r}"
    assert result.token is not None
    assert result.token["mint"] == token["mint"]
    assert result.error is None


def test_sync_fetch_inside_loop_surfaces_network_failure_loudly():
    async def fake_fail(timeout_sec: float = 20.0) -> FreshTokenFetch:
        return FreshTokenFetch(error="pumpportal_ws_error:mocked", source="none")

    async def call_sync_from_async() -> FreshTokenFetch:
        with patch("denybox.rug.fetch_fresh_pump_token_async", side_effect=fake_fail):
            return fetch_fresh_pump_token(timeout_sec=1.0)

    result = asyncio.run(call_sync_from_async())
    assert isinstance(result, FreshTokenFetch)
    assert not result.ok
    assert result.token is None
    assert result.error is not None
    assert "mocked" in result.error


def test_run_coro_sync_offloads_when_loop_running():
    async def add(a: int, b: int) -> int:
        await asyncio.sleep(0)
        return a + b

    async def inside() -> int:
        return _run_coro_sync(lambda: add(2, 3))

    assert asyncio.run(inside()) == 5


def test_run_coro_sync_direct_when_no_loop():
    async def add(a: int, b: int) -> int:
        return a + b

    assert _run_coro_sync(lambda: add(4, 5)) == 9


def test_fresh_token_fetch_truthiness_contract():
    """Callers must use .ok / .token — dataclass instance is always truthy."""
    empty = FreshTokenFetch()
    assert not empty.ok
    assert empty.token is None
    assert bool(empty)  # truthy object — demo_agent must use .ok
    good = FreshTokenFetch(token={"mint": "X"}, source="pumpportal_ws")
    assert good.ok


@pytest.mark.skipif(not PUMPSCANNER_AVAILABLE, reason="pumpscanner not available (set DENYBOX_PUMPSCANNER_PATH)")
def test_engine_surfaces_rug_override_fallback_in_result_meta(monkeypatch):
    """rug_override / fixture path must set meta.fallback — never a silent swap."""
    from denybox.engine import run_check
    from denybox.models import CheckRequest, IntentKind, SimResult
    from denybox.policy import load_policy
    from denybox import engine as engine_mod

    monkeypatch.setattr(
        engine_mod,
        "simulate_check",
        lambda req: SimResult(ok=True, mode="intent_estimate", error=None),
    )
    monkeypatch.setattr(engine_mod, "recipient_signature_count", lambda *_a, **_k: 10)

    policy = load_policy()
    req = CheckRequest(
        agent_id="test",
        intent="swap 0.25 SOL for RugDemoMint",
        kind=IntentKind.SWAP,
        amount_sol=0.25,
        mint="RugDemoMint1111111111111111111111111111111",
        slippage_bps=500,
        rug_override={
            "name": "RugDemo",
            "symbol": "RUG",
            "creator": "2nWvy2vPm9zDdoWfEQqHjiBARDELzW3wu7FNCuodApvk",
            "curve_progress_pct": 5.0,
            "top10_pct": 62.0,
            "dev_pct": 18.0,
            "dev_sold": True,
            "block0_buyers": 12,
            "top_holder_owners": ["2nWvy2vPm9zDdoWfEQqHjiBARDELzW3wu7FNCuodApvk"],
            "source": "synthetic_fixture",
        },
        meta={
            "scenario": "c_rug_fail",
            "fallback": True,
            "fallback_reason": "no live mint",
            "sim": "intent_estimate",
        },
    )
    result = run_check(req, policy)
    assert result.meta.get("fallback") is True
    assert result.meta.get("fallback_reason")
    assert result.rug is not None and result.rug.ran
    assert (result.rug.details or {}).get("fallback") is True
    assert (result.rug.details or {}).get("source") in ("synthetic_fixture", "override")
