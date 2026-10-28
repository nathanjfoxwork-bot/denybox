from __future__ import annotations

import base64

from denybox.txbuild import build_unsigned_sol_transfer, new_unused_pubkey


def test_new_unused_pubkey_looks_base58():
    pk = new_unused_pubkey()
    assert 32 <= len(pk) <= 44
    assert pk.isalnum()


def test_build_unsigned_transfer_decodes():
    dest = new_unused_pubkey()
    b64, programs = build_unsigned_sol_transfer(to=dest, amount_sol=0.1)
    raw = base64.b64decode(b64)
    assert len(raw) > 50
    assert "11111111111111111111111111111111" in programs
