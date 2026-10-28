"""In-memory + JSONL persistence for check feed and pending queue."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .models import CheckResult, Verdict

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
FEED_PATH = DATA / "feed.jsonl"


class Store:
    def __init__(self) -> None:
        DATA.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._by_id: dict[str, CheckResult] = {}
        self._order: list[str] = []
        self._daily_spent: dict[str, float] = {}  # YYYY-MM-DD -> SOL
        self._load()

    def _load(self) -> None:
        if not FEED_PATH.exists():
            return
        try:
            with FEED_PATH.open() as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = CheckResult.model_validate_json(line)
                    except Exception:
                        continue
                    self._by_id[obj.id] = obj
                    self._order.append(obj.id)
                    if obj.verdict == Verdict.APPROVE or obj.human_decision == "APPROVE":
                        day = (obj.ts or "")[:10]
                        if day and obj.amount_sol:
                            self._daily_spent[day] = self._daily_spent.get(day, 0.0) + float(
                                obj.amount_sol
                            )
        except Exception:
            pass

    def _append(self, result: CheckResult) -> None:
        with FEED_PATH.open("a") as f:
            f.write(result.model_dump_json() + "\n")

    def add(self, result: CheckResult) -> CheckResult:
        with self._lock:
            self._by_id[result.id] = result
            self._order.append(result.id)
            self._append(result)
            return result

    def get(self, check_id: str) -> Optional[CheckResult]:
        return self._by_id.get(check_id)

    def list_recent(self, limit: int = 100) -> list[CheckResult]:
        ids = list(reversed(self._order[-limit:]))
        return [self._by_id[i] for i in ids if i in self._by_id]

    def list_pending(self) -> list[CheckResult]:
        out = []
        for i in reversed(self._order):
            r = self._by_id.get(i)
            if r and r.pending and r.human_decision is None:
                out.append(r)
        return out

    def decide(self, check_id: str, decision: str, note: Optional[str] = None) -> CheckResult:
        with self._lock:
            r = self._by_id.get(check_id)
            if not r:
                raise KeyError(check_id)
            if not r.pending:
                raise ValueError("not pending")
            if r.human_decision:
                raise ValueError("already decided")
            decision = decision.upper()
            if decision not in ("APPROVE", "DENY"):
                raise ValueError("decision must be APPROVE or DENY")
            r.human_decision = decision
            r.human_decided_at = datetime.now(timezone.utc).isoformat()
            r.pending = False
            if note:
                r.reasons = list(r.reasons) + [f"human_note:{note}"]
            if decision == "APPROVE" and r.amount_sol:
                day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                self._daily_spent[day] = self._daily_spent.get(day, 0.0) + float(r.amount_sol)
            # Rewrite feed entry as new line (append-only audit).
            self._append(r)
            return r

    def daily_spent_sol(self) -> float:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return float(self._daily_spent.get(day, 0.0))


STORE = Store()
