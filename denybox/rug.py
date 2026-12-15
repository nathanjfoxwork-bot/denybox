"""Rug screen — optional pumpscanner filters + live enrichment (skipped cleanly if absent)."""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Coroutine, Optional, TypeVar

from .models import RugResult

# The rug screen uses the read-only "pumpscanner" filters. They are optional:
# set DENYBOX_PUMPSCANNER_PATH to a pumpscanner checkout (or make the package
# importable some other way). If it is missing, the rug screen is skipped
# cleanly and verdicts say so.
_env_path = os.environ.get("DENYBOX_PUMPSCANNER_PATH", "").strip()
_SCANNER_ROOT: Optional[Path] = Path(_env_path).expanduser() if _env_path else None
if _SCANNER_ROOT is not None and _SCANNER_ROOT.exists() and str(_SCANNER_ROOT) not in sys.path:
    sys.path.insert(0, str(_SCANNER_ROOT))

try:
    from pumpscanner.filters import FilterThresholds, evaluate, load_ruggers
    from pumpscanner.models import TokenSnapshot

    PUMPSCANNER_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised via monkeypatch in tests
    PUMPSCANNER_AVAILABLE = False

SKIP_REASON = (
    "rug check skipped: pumpscanner not available "
    "(set DENYBOX_PUMPSCANNER_PATH to enable the pump.fun rug screen)"
)


def skipped_result(mint: Optional[str] = None) -> RugResult:
    """Explicit 'rug screen did not run' result. Never a silent pass."""
    return RugResult(
        ran=False,
        mint=mint,
        passed=None,
        scanner_verdict=None,
        reasons=[SKIP_REASON],
        error="pumpscanner_unavailable",
        details={"skipped": True, "source": "skipped"},
    )


log = logging.getLogger("denybox.rug")

ROOT = Path(__file__).resolve().parents[1]
RUGGERS_PATH = ROOT / "ruggers.txt"
# Prefer pumpscanner's list if ours is empty-ish
_SCANNER_RUGGERS = (_SCANNER_ROOT / "ruggers.txt") if _SCANNER_ROOT else None

T = TypeVar("T")


def _ruggers() -> set[str]:
    paths = [RUGGERS_PATH, _SCANNER_RUGGERS]
    lines: list[str] = []
    for p in paths:
        if p is not None and p.exists():
            lines.extend(p.read_text().splitlines())
    return load_ruggers(lines)


DEFAULT_THRESHOLDS = (
    FilterThresholds(
        top10_max_pct=25.0,
        dev_max_pct=5.0,
        curve_progress_min_pct=15.0,
        curve_progress_max_pct=80.0,
        max_block0_buyers=3,
        require_dev_not_sold=True,
        fail_on_rugger=True,
        fail_closed_on_holder_error=True,
    )
    if PUMPSCANNER_AVAILABLE
    else None
)


def score_from_snapshot_fields(
    mint: str,
    fields: dict[str, Any],
    thresholds: FilterThresholds | None = None,
) -> RugResult:
    """Score a token from pre-filled snapshot fields (demo overrides or live enrich)."""
    if not PUMPSCANNER_AVAILABLE:
        return skipped_result(mint)
    thr = thresholds or DEFAULT_THRESHOLDS
    token = TokenSnapshot(
        mint=mint,
        name=str(fields.get("name") or ""),
        symbol=str(fields.get("symbol") or ""),
        creator=str(fields.get("creator") or ""),
        bonding_curve=str(fields.get("bonding_curve") or ""),
        signature=str(fields.get("signature") or ""),
        initial_buy=fields.get("initial_buy"),
        v_sol=fields.get("v_sol"),
        curve_progress_pct=fields.get("curve_progress_pct"),
        top10_pct=fields.get("top10_pct"),
        dev_pct=fields.get("dev_pct"),
        dev_sold=fields.get("dev_sold"),
        block0_buyers=fields.get("block0_buyers"),
        holder_error=fields.get("holder_error"),
        top_holder_owners=list(fields.get("top_holder_owners") or []),
        source=str(fields.get("source") or "denybox"),
    )
    result = evaluate(token, thr, _ruggers())
    return RugResult(
        ran=True,
        mint=mint,
        passed=result.passed,
        scanner_verdict=result.verdict,
        scanner_score=result.score,
        red_flags=list(result.red_flags),
        green_flags=list(result.green_flags),
        reasons=list(result.reasons),
        details={
            "curve_progress_pct": token.curve_progress_pct,
            "top10_pct": token.top10_pct,
            "dev_pct": token.dev_pct,
            "dev_sold": token.dev_sold,
            "block0_buyers": token.block0_buyers,
            "rule_checks": [c.__dict__ for c in result.rule_checks],
            "source": token.source,
        },
    )


def enrich_and_score(mint: str, seed: Optional[dict[str, Any]] = None) -> RugResult:
    """Live holder enrichment via pumpscanner RPC, then score.

    Falls back to seed-only scoring if RPC enrichment fails (loud: error set).
    """
    if not PUMPSCANNER_AVAILABLE:
        return skipped_result(mint)
    seed = dict(seed or {})
    seed.setdefault("mint", mint)
    try:
        from pumpscanner.config import load_config, resolve_rpc_urls
        from pumpscanner.holders import enrich_holders
        from pumpscanner.rpc import RpcClient

        import pumpscanner as _ps

        _cfg_root = _SCANNER_ROOT or Path(_ps.__file__).resolve().parents[1]
        cfg = load_config(_cfg_root / "config.yaml")
        urls, _label = resolve_rpc_urls(cfg)
        rpc = RpcClient(
            urls,
            min_interval_seconds=float((cfg.get("rpc") or {}).get("min_interval_seconds", 0.35)),
            max_retries=int((cfg.get("rpc") or {}).get("max_retries", 3)),
        )
        try:
            token = TokenSnapshot(
                mint=mint,
                name=str(seed.get("name") or ""),
                symbol=str(seed.get("symbol") or ""),
                creator=str(seed.get("creator") or ""),
                bonding_curve=str(seed.get("bonding_curve") or ""),
                signature=str(seed.get("signature") or ""),
                initial_buy=seed.get("initial_buy"),
                v_sol=seed.get("v_sol"),
                source=str(seed.get("source") or "live"),
            )
            pump = cfg.get("pump") or {}
            enr = enrich_holders(
                token,
                rpc,
                total_supply_ui=float(pump.get("total_supply_ui", 1_000_000_000)),
                tokens_to_graduate_ui=float(pump.get("tokens_to_graduate_ui", 793_100_000)),
                initial_virtual_sol=float(pump.get("initial_virtual_sol", 30)),
                graduate_virtual_sol=float(pump.get("graduate_virtual_sol", 85)),
            )
            fields = {
                **seed,
                "curve_progress_pct": enr.curve_progress_pct,
                "top10_pct": enr.top10_pct,
                "dev_pct": enr.dev_pct,
                "dev_sold": enr.dev_sold,
                "block0_buyers": enr.block0_buyers,
                "top_holder_owners": enr.top_holder_owners,
                "holder_error": enr.error,
            }
            return score_from_snapshot_fields(mint, fields)
        finally:
            rpc.close()
    except Exception as e:
        log.warning("rug enrich failed for %s: %s", mint[:12], e)
        if seed.get("curve_progress_pct") is not None or seed.get("top10_pct") is not None:
            res = score_from_snapshot_fields(mint, seed)
            res.error = f"enrich_failed:{e}"[:200]
            res.details = {
                **(res.details or {}),
                "fallback": True,
                "fallback_reason": f"enrich_failed:{e}"[:200],
            }
            return res
        return RugResult(
            ran=True,
            mint=mint,
            passed=False,
            scanner_verdict="SKIP",
            scanner_score=0,
            red_flags=["enrich_failed"],
            reasons=[f"enrich_failed:{e}"[:200]],
            error=str(e)[:300],
            details={"fallback": True, "fallback_reason": str(e)[:200]},
        )


@dataclass
class FreshTokenFetch:
    """Result of a PumpPortal fresh-mint fetch. Failures are explicit, never silent."""

    token: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    source: str = "none"  # pumpportal_ws | none

    @property
    def ok(self) -> bool:
        return self.token is not None and bool(self.token.get("mint"))


def _run_coro_sync(factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Run an async factory from sync code whether or not a loop is already running.

    If a loop is active (FastAPI, Playwright sync API, Jupyter, etc.), offload to a
    worker thread with its own asyncio.run. Never call asyncio.run() on the
    already-running loop — that used to raise and get swallowed into a silent None.
    """
    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False

    if not in_loop:
        return asyncio.run(factory())

    def _in_thread() -> T:
        return asyncio.run(factory())

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="denybox-async") as pool:
        return pool.submit(_in_thread).result()


async def fetch_fresh_pump_token_async(timeout_sec: float = 20.0) -> FreshTokenFetch:
    """Pull one fresh create event from PumpPortal WS (async; for FastAPI/agents)."""
    import json
    import time

    import websockets

    url = "wss://pumpportal.fun/api/data"
    stop = time.time() + timeout_sec
    try:
        async with websockets.connect(
            url, open_timeout=10, close_timeout=3, ping_interval=20
        ) as ws:
            await ws.send(json.dumps({"method": "subscribeNewToken"}))
            while time.time() < stop:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, stop - time.time())
                    )
                except asyncio.TimeoutError:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                mint = msg.get("mint")
                if not mint:
                    continue
                token = {
                    "mint": mint,
                    "name": msg.get("name") or "",
                    "symbol": msg.get("symbol") or "",
                    "creator": msg.get("traderPublicKey") or "",
                    "bonding_curve": msg.get("bondingCurveKey") or "",
                    "signature": msg.get("signature") or "",
                    "initial_buy": msg.get("initialBuy"),
                    "v_sol": msg.get("vSolInBondingCurve"),
                    "source": "pumpportal_ws",
                }
                return FreshTokenFetch(token=token, source="pumpportal_ws")
    except Exception as e:
        log.warning("PumpPortal fresh-token fetch failed: %s", e)
        return FreshTokenFetch(error=f"pumpportal_ws_error:{e}"[:300], source="none")

    msg = f"PumpPortal fresh-token fetch timed out after {timeout_sec}s"
    log.warning(msg)
    return FreshTokenFetch(error=msg, source="none")


def fetch_fresh_pump_token(timeout_sec: float = 20.0) -> FreshTokenFetch:
    """Sync wrapper around fetch_fresh_pump_token_async.

    Safe to call from a running event loop (Playwright, etc.) — offloads to a
    worker thread instead of asyncio.run()-on-running-loop → silent None.
    """
    try:
        return _run_coro_sync(lambda: fetch_fresh_pump_token_async(timeout_sec=timeout_sec))
    except Exception as e:
        # Should be rare (thread/submit failures). Never return a bare None.
        log.warning("fetch_fresh_pump_token sync wrapper failed: %s", e)
        return FreshTokenFetch(error=f"sync_wrapper_error:{e}"[:300], source="none")
