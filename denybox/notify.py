"""Optional Telegram notify for ESCALATE. Only if both env vars set."""
from __future__ import annotations

import os
from typing import Optional

import httpx

from .models import CheckResult


def telegram_enabled() -> bool:
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def notify_escalate(result: CheckResult) -> Optional[str]:
    if not telegram_enabled():
        return None
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    text = (
        f"🛡️ Denybox ESCALATE\n"
        f"id: {result.id}\n"
        f"agent: {result.agent_id}\n"
        f"intent: {result.intent or result.kind}\n"
        f"risk: {result.risk_score}\n"
        f"reasons: {'; '.join(result.reasons[:5])}"
    )
    try:
        r = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": text},
            timeout=15,
        )
        if r.status_code >= 400:
            return f"telegram_http_{r.status_code}"
        return "sent"
    except Exception as e:
        return f"telegram_error:{e}"[:200]
