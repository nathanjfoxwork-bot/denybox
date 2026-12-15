"""Denybox FastAPI service + dark heavy-metal dashboard."""
from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .engine import run_check
from .models import CheckRequest, PendingAction, Verdict
from .policy import load_policy
from .store import STORE

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

app = FastAPI(
    title="Denybox",
    description="Solana-first firewall between an AI agent and its wallet. READ-ONLY — verdicts only.",
    version="0.1.0",
)

STATIC = ROOT / "static"
STATIC.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

_policy = load_policy()


@app.get("/health")
def health():
    return {
        "ok": True,
        "service": "denybox",
        "version": "0.1.0",
        "read_only": True,
        "pending": len(STORE.list_pending()),
        "checks": len(STORE.list_recent(1000)),
    }


@app.post("/v1/check")
def check(req: CheckRequest):
    result = run_check(req, _policy)
    return JSONResponse(result.model_dump())


@app.get("/v1/feed")
def feed(limit: int = 50):
    return [r.model_dump() for r in STORE.list_recent(limit)]


@app.get("/v1/pending")
def pending():
    return [r.model_dump() for r in STORE.list_pending()]


@app.post("/v1/pending/{check_id}/approve")
def approve(check_id: str, body: PendingAction | None = None):
    try:
        note = body.note if body else None
        r = STORE.decide(check_id, "APPROVE", note)
        return r.model_dump()
    except KeyError:
        raise HTTPException(404, "check not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/v1/pending/{check_id}/deny")
def deny(check_id: str, body: PendingAction | None = None):
    try:
        note = body.note if body else None
        r = STORE.decide(check_id, "DENY", note)
        return r.model_dump()
    except KeyError:
        raise HTTPException(404, "check not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/v1/policy")
def policy_view():
    p = _policy
    return {
        "assumed_balance_sol": p.assumed_balance_sol,
        "per_tx_sol_max": p.per_tx_sol_max,
        "daily_sol_max": p.daily_sol_max,
        "recipient_allowlist": sorted(p.recipient_allowlist),
        "recipient_denylist": sorted(p.recipient_denylist),
        "block_fresh_wallets": p.block_fresh_wallets,
        "block_unlimited_approvals": p.block_unlimited_approvals,
        "max_slippage_bps": p.max_slippage_bps,
        "approve_max_risk": p.approve_max_risk,
        "escalate_max_risk": p.escalate_max_risk,
        "token_extensions": {
            "on_unreadable": p.token_extensions.on_unreadable.value,
            "mint_authority": p.token_extensions.mint_authority.value,
            "freeze_authority": p.token_extensions.freeze_authority.value,
            "permanent_delegate": p.token_extensions.permanent_delegate.value,
            "transfer_hook": p.token_extensions.transfer_hook.value,
            "transfer_hook_allowlist": sorted(p.token_extensions.transfer_hook_allowlist),
            "transfer_fee_max_bps": p.token_extensions.transfer_fee_max_bps,
            "transfer_fee": p.token_extensions.transfer_fee.value,
            "default_account_state_frozen": p.token_extensions.default_account_state_frozen.value,
            "non_transferable": p.token_extensions.non_transferable.value,
            "confidential_transfer": p.token_extensions.confidential_transfer.value,
            "mint_close_authority": p.token_extensions.mint_close_authority.value,
        },
        "daily_spent_sol": STORE.daily_spent_sol(),
    }


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>DENYBOX — nothing gets past the door</title>
<style>
  :root {
    --bg: #0a0a0c;
    --panel: #121218;
    --border: #2a2a35;
    --text: #e8e6e3;
    --muted: #8a8690;
    --approve: #3ddc97;
    --block: #ff3b5c;
    --escalate: #ffb020;
    --accent: #c4a35a;
    --metal: linear-gradient(135deg, #1a1a22 0%, #0d0d10 50%, #1c1a14 100%);
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: "IBM Plex Mono", "SF Mono", Menlo, Consolas, monospace;
    background: var(--bg); color: var(--text); min-height: 100vh;
    background-image:
      radial-gradient(ellipse at top, #1a1510 0%, transparent 55%),
      radial-gradient(ellipse at bottom right, #120810 0%, transparent 40%);
  }
  header {
    padding: 28px 32px 12px; border-bottom: 1px solid var(--border);
    background: var(--metal);
    display: flex; align-items: flex-end; justify-content: space-between; gap: 16px;
    flex-wrap: wrap;
  }
  h1 {
    margin: 0; font-size: 28px; letter-spacing: 0.18em; font-weight: 700;
    color: var(--accent); text-shadow: 0 0 24px rgba(196,163,90,0.35);
  }
  .tagline { color: var(--muted); font-size: 12px; letter-spacing: 0.12em; margin-top: 6px; }
  .badge {
    border: 1px solid var(--border); padding: 6px 12px; border-radius: 999px;
    font-size: 11px; color: var(--muted); letter-spacing: 0.08em;
  }
  .badge strong { color: var(--approve); }
  main { padding: 24px 32px 64px; max-width: 1100px; margin: 0 auto; }
  .stats {
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 24px;
  }
  @media (max-width: 800px) { .stats { grid-template-columns: 1fr 1fr; } }
  .stat {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
    padding: 14px 16px;
  }
  .stat .label { font-size: 10px; color: var(--muted); letter-spacing: 0.14em; }
  .stat .value { font-size: 22px; margin-top: 6px; font-weight: 700; }
  h2 {
    font-size: 13px; letter-spacing: 0.2em; color: var(--accent);
    border-bottom: 1px solid var(--border); padding-bottom: 8px; margin: 28px 0 14px;
  }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 16px 18px; margin-bottom: 12px;
    box-shadow: inset 0 1px 0 rgba(255,255,255,0.03);
  }
  .card.APPROVE { border-left: 3px solid var(--approve); }
  .card.BLOCK { border-left: 3px solid var(--block); }
  .card.ESCALATE { border-left: 3px solid var(--escalate); }
  .row { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; align-items: center; }
  .verdict {
    font-weight: 800; letter-spacing: 0.14em; font-size: 14px;
  }
  .verdict.APPROVE { color: var(--approve); }
  .verdict.BLOCK { color: var(--block); }
  .verdict.ESCALATE { color: var(--escalate); }
  .meta { color: var(--muted); font-size: 11px; }
  .intent { margin: 10px 0 6px; font-size: 13px; }
  .reasons { margin: 8px 0 0; padding-left: 18px; color: #c9c4bc; font-size: 12px; }
  .reasons li { margin: 3px 0; }
  .risk {
    display: inline-block; padding: 2px 8px; border-radius: 6px;
    background: #1c1c24; border: 1px solid var(--border); font-size: 11px;
  }
  .actions { display: flex; gap: 8px; margin-top: 12px; }
  button {
    cursor: pointer; border: 1px solid var(--border); background: #1a1a22;
    color: var(--text); padding: 8px 14px; border-radius: 8px;
    font-family: inherit; font-size: 12px; letter-spacing: 0.1em; font-weight: 700;
  }
  button.ok { border-color: var(--approve); color: var(--approve); }
  button.no { border-color: var(--block); color: var(--block); }
  button:hover { filter: brightness(1.2); }
  .empty { color: var(--muted); font-size: 13px; padding: 12px 0; }
  footer {
    text-align: center; color: #555; font-size: 10px; letter-spacing: 0.16em;
    padding: 24px; border-top: 1px solid var(--border);
  }
</style>
</head>
<body>
<header>
  <div>
    <h1>DENYBOX</h1>
    <div class="tagline">NOTHING GETS PAST THE DOOR · SOLANA AGENT FIREWALL · READ-ONLY</div>
  </div>
  <div class="badge">STATUS <strong>LIVE</strong> · NO KEYS · NO BROADCAST</div>
</header>
<main>
  <div class="stats">
    <div class="stat"><div class="label">CHECKS</div><div class="value" id="s-total">0</div></div>
    <div class="stat"><div class="label">APPROVED</div><div class="value" style="color:var(--approve)" id="s-ok">0</div></div>
    <div class="stat"><div class="label">BLOCKED</div><div class="value" style="color:var(--block)" id="s-block">0</div></div>
    <div class="stat"><div class="label">PENDING</div><div class="value" style="color:var(--escalate)" id="s-pend">0</div></div>
  </div>

  <h2>PENDING HUMAN REVIEW</h2>
  <div id="pending"><div class="empty">No escalations waiting.</div></div>

  <h2>LIVE FEED</h2>
  <div id="feed"><div class="empty">Waiting for agent checks…</div></div>
</main>
<footer>DENYBOX v0.1 · POLICY + SIM + RUG SCREEN · YC DEMO</footer>
<script>
async function decide(id, action) {
  await fetch('/v1/pending/' + id + '/' + action, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({decision: action.toUpperCase() === 'approve' ? 'APPROVE' : 'DENY'})
  });
  refresh();
}
function card(r, showActions) {
  const reasons = (r.reasons || []).map(x => `<li>${esc(x)}</li>`).join('') || '<li>none</li>';
  const intent = r.intent || `${r.kind} ${r.amount_sol ?? ''} ${r.mint || r.recipient || ''}`;
  const human = r.human_decision ? ` · human: ${r.human_decision}` : '';
  const sim = r.simulation || {};
  const progs = (sim.programs_touched || []).slice(0,4).map(p => esc(p.slice(0,8)+'…')).join(' ');
  const deltas = (sim.balance_changes || []).slice(0,4).map(c => {
    const d = (c.sol_delta === undefined || c.sol_delta === null) ? '?' : Number(c.sol_delta).toFixed(4);
    return `<li>Δ ${esc(String(c.account||'?').slice(0,10))}… ${d} SOL</li>`;
  }).join('');
  const simBlock = `<div class="meta" style="margin-top:8px">SIM ${esc(sim.mode||'?')} · ok=${sim.ok}
    ${progs ? ' · programs '+progs : ''}</div>
    ${deltas ? `<ul class="reasons">${deltas}</ul>` : ''}`;
  const actions = showActions ? `<div class="actions">
      <button class="ok" onclick="decide('${r.id}','approve')">APPROVE</button>
      <button class="no" onclick="decide('${r.id}','deny')">DENY</button>
    </div>` : '';
  return `<div class="card ${r.verdict}">
    <div class="row">
      <div class="verdict ${r.verdict}">${r.verdict}</div>
      <div class="meta">${esc(r.ts || '')} · id ${r.id}${human}</div>
    </div>
    <div class="intent">${esc(intent)}</div>
    <div class="row">
      <span class="risk">RISK ${r.risk_score}/100 · agent ${esc(r.agent_id || '')}</span>
    </div>
    ${simBlock}
    <ul class="reasons">${reasons}</ul>
    ${actions}
  </div>`;
}
function esc(s) {
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
async function refresh() {
  const [feed, pending] = await Promise.all([
    fetch('/v1/feed?limit=40').then(r => r.json()),
    fetch('/v1/pending').then(r => r.json()),
  ]);
  let ok=0, block=0;
  for (const r of feed) {
    if (r.verdict === 'APPROVE' || r.human_decision === 'APPROVE') ok++;
    if (r.verdict === 'BLOCK' || r.human_decision === 'DENY') block++;
  }
  document.getElementById('s-total').textContent = feed.length;
  document.getElementById('s-ok').textContent = ok;
  document.getElementById('s-block').textContent = block;
  document.getElementById('s-pend').textContent = pending.length;

  document.getElementById('pending').innerHTML = pending.length
    ? pending.map(r => card(r, true)).join('')
    : '<div class="empty">No escalations waiting.</div>';
  document.getElementById('feed').innerHTML = feed.length
    ? feed.map(r => card(r, false)).join('')
    : '<div class="empty">Waiting for agent checks…</div>';
}
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    return HTMLResponse(DASHBOARD_HTML)


def create_app() -> FastAPI:
    return app
