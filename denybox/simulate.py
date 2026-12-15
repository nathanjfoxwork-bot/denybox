"""Transaction simulation — read-only Solana RPC. Never broadcasts."""
from __future__ import annotations

import base64
import os
from typing import Any, Optional

import httpx

from .models import CheckRequest, IntentKind, SimResult


PUBLIC_RPCS = [
    "https://solana.leorpc.com/?api_key=FREE",
    "https://api.tatum.io/v3/blockchain/node/solana-mainnet",
    "https://api.mainnet-beta.solana.com",
]


def resolve_rpc_urls() -> list[str]:
    key = os.environ.get("HELIUS_API_KEY") or os.environ.get("HELIUS_KEY")
    if key:
        return [f"https://mainnet.helius-rpc.com/?api-key={key}"]
    return list(PUBLIC_RPCS)


def _rpc_call(urls: list[str], method: str, params: list[Any], timeout: float = 25.0) -> Any:
    last_err: Optional[Exception] = None
    with httpx.Client(timeout=timeout) as client:
        for url in urls:
            try:
                r = client.post(
                    url,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                )
                if r.status_code in (429, 502, 503):
                    last_err = RuntimeError(f"HTTP {r.status_code}")
                    continue
                r.raise_for_status()
                data = r.json()
                if "error" in data:
                    last_err = RuntimeError(str(data["error"]))
                    continue
                return data.get("result")
            except Exception as e:
                last_err = e
                continue
    raise RuntimeError(f"RPC failed: {last_err}")


def get_account_info(address: str, *, encoding: str = "base64") -> Any:
    """Read-only getAccountInfo. Returns the JSON-RPC result (context + value).

    Never signs and never broadcasts. Callers decode mint bytes themselves.
    """
    return _rpc_call(
        resolve_rpc_urls(),
        "getAccountInfo",
        [address, {"encoding": encoding, "commitment": "confirmed"}],
    )


def recipient_signature_count(address: str) -> Optional[int]:
    """How many recent signatures involve this address. 0 ≈ brand-new wallet."""
    try:
        urls = resolve_rpc_urls()
        sigs = _rpc_call(urls, "getSignaturesForAddress", [address, {"limit": 5}]) or []
        return len(sigs)
    except Exception:
        return None


def simulate_check(req: CheckRequest) -> SimResult:
    """Simulate if unsigned_tx present; otherwise intent estimate.

    A real simulateTransaction response (success OR on-chain program error) is
    returned as mode=rpc_simulate so the rug/policy screen can show honest
    deltas and the real program error. intent_estimate is only used as a
    labeled fallback when the RPC call itself is unavailable.
    """
    if req.unsigned_tx:
        sim = _simulate_raw_tx(req.unsigned_tx, req.programs, req)
        rpc_call_failed = any(
            "simulateTransaction RPC call failed" in n for n in (sim.notes or [])
        )
        if not rpc_call_failed:
            # Honest live sim — including program errors (ok=False, error set).
            return sim
        # RPC unavailable — labeled fallback, keep the transport error visible.
        est = _estimate_from_intent(req)
        est.notes = [
            "FALLBACK intent_estimate: simulateTransaction RPC unavailable",
            f"sim_error: {sim.error}",
            *list(sim.notes or []),
            *list(est.notes or []),
        ]
        est.error = sim.error
        est.mode = "intent_estimate_fallback"
        if sim.programs_touched:
            seen = set(est.programs_touched)
            for p in sim.programs_touched:
                if p not in seen:
                    est.programs_touched.append(p)
                    seen.add(p)
        return est
    return _estimate_from_intent(req)


def _account_keys_from_tx_b64(tx_b64: str) -> list[str]:
    """Best-effort decode of account keys from a legacy unsigned tx."""
    try:
        from solders.transaction import Transaction

        raw = base64.b64decode(tx_b64)
        tx = Transaction.from_bytes(raw)
        keys = list(tx.message.account_keys)
        return [str(k) for k in keys]
    except Exception:
        return []


def _simulate_raw_tx(
    unsigned_tx: str,
    programs: list[str],
    req: Optional[CheckRequest] = None,
) -> SimResult:
    urls = resolve_rpc_urls()
    tx_b64 = unsigned_tx
    account_keys = _account_keys_from_tx_b64(tx_b64)
    # Watch fee payer + writable accounts + recipient/mint ATAs when present.
    # Cap keeps getMultipleAccounts payload small on public RPCs.
    watch: list[str] = []
    for a in account_keys[:16]:
        if a not in watch:
            watch.append(a)
    if req and req.recipient and req.recipient not in watch:
        watch.append(req.recipient)

    # Pre-balances
    pre: dict[str, int] = {}
    if watch:
        try:
            multi = _rpc_call(urls, "getMultipleAccounts", [watch, {"encoding": "base64"}]) or {}
            vals = multi.get("value") or []
            for addr, val in zip(watch, vals):
                if val and val.get("lamports") is not None:
                    pre[addr] = int(val["lamports"])
                else:
                    pre[addr] = 0
        except Exception:
            pre = {}

    try:
        params_opts: dict[str, Any] = {
            "encoding": "base64",
            "sigVerify": False,
            "replaceRecentBlockhash": True,
        }
        if watch:
            params_opts["accounts"] = {"encoding": "base64", "addresses": watch}
        result = _rpc_call(urls, "simulateTransaction", [tx_b64, params_opts])
        value = (result or {}).get("value") or {}
        err = value.get("err")
        logs = value.get("logs") or []
        units = value.get("unitsConsumed")
        post_accounts = value.get("accounts") or []

        balance_changes: list[dict[str, Any]] = []
        for i, addr in enumerate(watch):
            post_lamports = None
            if i < len(post_accounts) and post_accounts[i]:
                post_lamports = int(post_accounts[i].get("lamports") or 0)
            pre_lamports = pre.get(addr)
            if post_lamports is None and pre_lamports is None:
                continue
            pre_l = pre_lamports if pre_lamports is not None else 0
            post_l = post_lamports if post_lamports is not None else pre_l
            delta = post_l - pre_l
            balance_changes.append(
                {
                    "account": addr,
                    "pre_lamports": pre_l,
                    "post_lamports": post_l,
                    "sol_delta": delta / 1_000_000_000,
                }
            )

        notes = [
            "live rpc simulateTransaction (sigVerify=false, replaceRecentBlockhash=true)",
        ]
        if units is not None:
            notes.append(f"compute_units={units}")
        notes.append(f"log_lines={len(logs)}")

        touched = list(programs)
        for line in logs:
            if "Program " in line and " invoke" in line:
                parts = line.split()
                if len(parts) >= 2:
                    touched.append(parts[1])
        seen: set[str] = set()
        uniq: list[str] = []
        for p in touched:
            if p not in seen:
                seen.add(p)
                uniq.append(p)

        return SimResult(
            ok=err is None,
            mode="rpc_simulate",
            balance_changes=balance_changes,
            programs_touched=uniq,
            notes=notes,
            error=None if err is None else str(err),
        )
    except Exception as e:
        return SimResult(
            ok=False,
            mode="rpc_simulate",
            notes=["simulateTransaction RPC call failed"],
            error=str(e)[:300],
        )


def _estimate_from_intent(req: CheckRequest) -> SimResult:
    kind = req.kind or IntentKind.UNKNOWN
    amount = float(req.amount_sol or 0.0)
    changes: list[dict] = []
    programs: list[str] = list(req.programs)
    notes = [
        "intent_estimate ONLY — no unsigned tx provided (or sim unavailable). "
        "Not a real simulateTransaction.",
    ]

    if kind == IntentKind.TRANSFER_SOL:
        changes.append({"account": "agent_wallet", "sol_delta": -amount})
        if req.recipient:
            changes.append({"account": req.recipient, "sol_delta": amount})
        if "11111111111111111111111111111111" not in programs:
            programs.append("11111111111111111111111111111111")
        notes.append(f"estimated SystemProgram transfer of {amount} SOL")
    elif kind == IntentKind.SWAP:
        changes.append({"account": "agent_wallet", "sol_delta": -amount})
        if req.mint:
            changes.append(
                {"account": "agent_wallet", "token_mint": req.mint, "token_delta": "unknown(+)"}
            )
        pump = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
        if pump not in programs:
            programs.append(pump)
        notes.append(f"estimated pump.fun (or DEX) swap of {amount} SOL for {req.mint or '?'}")
    elif kind == IntentKind.APPROVE:
        notes.append("estimated SPL Token approve/delegate — no SOL movement")
        tok = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
        if tok not in programs:
            programs.append(tok)
    else:
        notes.append("unknown intent — minimal estimate")

    return SimResult(
        ok=True,
        mode="intent_estimate",
        balance_changes=changes,
        programs_touched=programs,
        notes=notes,
    )
