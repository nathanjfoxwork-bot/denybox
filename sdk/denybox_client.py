"""Minimal Denybox SDK — wrap your agent signer: check before sign.

READ-ONLY on the Denybox side. Your signer still holds the key; Denybox
only returns APPROVE / BLOCK / ESCALATE. Never send a private key here.
"""
from __future__ import annotations

from typing import Any, Callable

import httpx


class DenyboxBlocked(Exception):
    def __init__(self, result: dict):
        self.result = result
        super().__init__(f"Denybox blocked: {result.get('reasons')}")


class DenyboxEscalated(Exception):
    def __init__(self, result: dict):
        self.result = result
        super().__init__(f"Denybox escalated to human: id={result.get('id')}")


class DenyboxClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8787", agent_id: str = "sdk-agent"):
        self.base_url = base_url.rstrip("/")
        self.agent_id = agent_id
        self._http = httpx.Client(timeout=60.0)

    def check(self, **payload: Any) -> dict:
        payload.setdefault("agent_id", self.agent_id)
        r = self._http.post(f"{self.base_url}/v1/check", json=payload)
        r.raise_for_status()
        return r.json()

    def wrap_signer(self, sign_fn: Callable[[dict], Any]) -> Callable[[dict], Any]:
        """Return a signer that calls Denybox before invoking sign_fn.

        sign_fn receives the original intent dict only after APPROVE.
        On BLOCK → DenyboxBlocked. On ESCALATE → DenyboxEscalated (no auto-sign).
        """

        def guarded(intent: dict) -> Any:
            result = self.check(**intent)
            verdict = result.get("verdict")
            if verdict == "APPROVE":
                return sign_fn(intent)
            if verdict == "BLOCK":
                raise DenyboxBlocked(result)
            if verdict == "ESCALATE":
                raise DenyboxEscalated(result)
            raise RuntimeError(f"unknown verdict: {verdict}")

        return guarded


if __name__ == "__main__":
    # Smoke against a running server; uses policy allowlist from /v1/policy.
    client = DenyboxClient()
    policy = client._http.get(f"{client.base_url}/v1/policy").json()
    allow = (policy.get("recipient_allowlist") or [None])[0]

    def fake_sign(intent: dict) -> str:
        return f"signed:{intent.get('intent')}"

    signer = client.wrap_signer(fake_sign)
    if allow:
        ok = signer(
            {
                "intent": f"transfer 0.1 SOL to {allow}",
                "amount_sol": 0.1,
                "recipient": allow,
                "force_fresh_recipient": False,
            }
        )
        print("signed:", ok)
