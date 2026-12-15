"""SPL Token and Token-2022 mint screen.

Read-only. Fetches the mint with getAccountInfo (base64) and decodes it
locally. This module does not use the optional pump.fun scanner, and it
never signs or broadcasts.

Token-2022 layout (mint owned by TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb):

    [0:82]    classic Mint (COption mint authority, supply, decimals,
              is_initialized, COption freeze authority)
    [82:165]  zero padding
    [165]     AccountType (1 = mint, 2 = token account)
    [166:]    TLV extensions: u16 type, u16 length, then that many value bytes.
              Type 0 ends the list. Entries are packed with no extra alignment.

A classic SPL mint is only the first 82 bytes. jsonParsed account data is
accepted too, so a recorded RPC payload of either encoding can be screened.
"""
from __future__ import annotations

import base64
import logging
import struct
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, assert_never

import base58
from solders.pubkey import Pubkey

from .models import TokenScreen
from .policy import ExtensionAction, Policy
from .simulate import get_account_info
from .txbuild import SPL_TOKEN_PROGRAM, TOKEN_2022_PROGRAM

log = logging.getLogger("denybox.token2022")

MINT_LEN = 82
ACCOUNT_TYPE_OFFSET = 165
TLV_START = ACCOUNT_TYPE_OFFSET + 1
MULTISIG_LEN = 355
ACCOUNT_TYPE_MINT = 1
ACCOUNT_TYPE_ACCOUNT = 2

# ExtensionType discriminators live in EXTENSION_NAMES (u16 values from spl-token-2022).
EXTENSION_NAMES: dict[int, str] = {
    1: "transferFeeConfig",
    2: "transferFeeAmount",
    3: "mintCloseAuthority",
    4: "confidentialTransferMint",
    5: "confidentialTransferAccount",
    6: "defaultAccountState",
    7: "immutableOwner",
    8: "memoTransfer",
    9: "nonTransferable",
    10: "interestBearingConfig",
    11: "cpiGuard",
    12: "permanentDelegate",
    13: "nonTransferableAccount",
    14: "transferHook",
    15: "transferHookAccount",
    16: "confidentialTransferFeeConfig",
    17: "confidentialTransferFeeAmount",
    18: "metadataPointer",
    19: "tokenMetadata",
    20: "groupPointer",
    21: "tokenGroup",
    22: "groupMemberPointer",
    23: "tokenGroupMember",
    24: "confidentialMintBurn",
    25: "scaledUiAmount",
    26: "pausable",
    27: "pausableAccount",
    28: "permissionedBurn",
}

_PARSED_ALIASES = {"".join(ch for ch in name if ch.isalnum()).lower(): name for name in EXTENSION_NAMES.values()}

_WARN_RISK = 8
_ESCALATE_RISK = 20
_BLOCK_RISK = 45

# AccountState::Frozen
_STATE_FROZEN = 2
_STATE_NAMES = {0: "uninitialized", 1: "initialized", 2: "frozen"}


class DecodeError(ValueError):
    """Mint bytes or jsonParsed payload are not a readable mint."""


@dataclass
class MintFacts:
    program: str
    owner: str
    mint_authority: Optional[str] = None
    freeze_authority: Optional[str] = None
    decimals: int = 0
    supply: int = 0
    extension_names: list[str] = field(default_factory=list)
    unknown_extension_types: list[int] = field(default_factory=list)
    permanent_delegate: Optional[str] = None
    transfer_hook_program: Optional[str] = None
    transfer_fee_bps: Optional[int] = None
    transfer_fee_older_bps: Optional[int] = None
    transfer_fee_newer_bps: Optional[int] = None
    default_account_state: Optional[str] = None
    non_transferable: bool = False
    confidential_transfer: bool = False
    mint_close_authority: Optional[str] = None


def apply_extension_action(
    action: ExtensionAction,
    reason: str,
    *,
    blocks: list[str],
    escalates: list[str],
    warns: list[str],
) -> int:
    """Record `reason` on the list for `action` and return the risk bump."""
    match action:
        case ExtensionAction.OFF:
            return 0
        case ExtensionAction.WARN:
            warns.append(reason)
            return _WARN_RISK
        case ExtensionAction.ESCALATE:
            escalates.append(reason)
            return _ESCALATE_RISK
        case ExtensionAction.BLOCK:
            blocks.append(reason)
            return _BLOCK_RISK
        case _ as unreachable:
            assert_never(unreachable)


def screen_mint(
    mint: str,
    policy: Policy,
    *,
    fetch: Optional[Callable[[str], Any]] = None,
) -> TokenScreen:
    """Screen one mint. `fetch` overrides the JSON-RPC read (tests, no network)."""
    mint = (mint or "").strip()
    if not _is_pubkey(mint):
        return _unreadable(mint, policy, "decoded", "not a valid solana pubkey")
    getter = fetch or get_account_info
    try:
        result = getter(mint)
    except Exception as e:
        return _unreadable(mint, policy, "read", _clip(str(e)))
    value = _rpc_value(result)
    if value is None:
        return _unreadable(mint, policy, "read", "account does not exist")
    return assess_mint_account(mint, value, policy)


def assess_mint_account(mint: str, value: Any, policy: Policy) -> TokenScreen:
    """Screen an already-fetched getAccountInfo value. No network."""
    try:
        facts = facts_from_account(value)
        return _screen_facts(mint, facts, policy)
    except DecodeError as e:
        return _unreadable(mint, policy, "decoded", str(e))
    except Exception as e:
        return _unreadable(mint, policy, "decoded", _clip(str(e)))


def facts_from_account(value: Any) -> MintFacts:
    """Decode a getAccountInfo value (base64 or jsonParsed) into mint facts."""
    if not isinstance(value, dict):
        raise DecodeError("account info is not an object")
    owner = value.get("owner")
    if not owner or not isinstance(owner, str):
        raise DecodeError("account has no owner")
    if owner not in (SPL_TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        raise DecodeError(f"owned by {owner}, not SPL Token or Token-2022")
    raw, parsed = _split_account_data(value.get("data"))
    if parsed is not None:
        return _facts_from_parsed(owner, parsed)
    if raw is None:
        raise DecodeError("account data is missing")
    return _facts_from_bytes(owner, raw)


def _screen_facts(mint: str, facts: MintFacts, policy: Policy) -> TokenScreen:
    rules = policy.token_extensions
    blocks: list[str] = []
    escalates: list[str] = []
    warns: list[str] = []
    info: list[str] = []
    risk = 0

    if facts.permanent_delegate:
        risk += apply_extension_action(
            rules.permanent_delegate,
            f"permanent delegate {facts.permanent_delegate} can move or burn holders' tokens",
            blocks=blocks,
            escalates=escalates,
            warns=warns,
        )
    hook = facts.transfer_hook_program
    if hook:
        if hook in rules.transfer_hook_allowlist:
            info.append(f"transfer hook program {hook} is allowlisted")
        else:
            risk += apply_extension_action(
                rules.transfer_hook,
                f"transfer hook program {hook} is not allowlisted",
                blocks=blocks,
                escalates=escalates,
                warns=warns,
            )
    if facts.transfer_fee_bps is not None and rules.transfer_fee is not ExtensionAction.OFF:
        fee_bps = facts.transfer_fee_bps
        cap = rules.transfer_fee_max_bps
        schedule = _fee_schedule(facts.transfer_fee_older_bps, facts.transfer_fee_newer_bps)
        if fee_bps > cap:
            risk += apply_extension_action(
                rules.transfer_fee,
                f"transfer fee {fee_bps} bps exceeds policy max {cap} bps{schedule}",
                blocks=blocks,
                escalates=escalates,
                warns=warns,
            )
        elif fee_bps > 0:
            info.append(f"transfer fee {fee_bps} bps is within policy max {cap} bps{schedule}")
    if facts.default_account_state == "frozen":
        risk += apply_extension_action(
            rules.default_account_state_frozen,
            "default account state is frozen — new token accounts are created frozen",
            blocks=blocks,
            escalates=escalates,
            warns=warns,
        )
    if facts.non_transferable:
        risk += apply_extension_action(
            rules.non_transferable,
            "mint is non-transferable — tokens cannot be transferred or sold",
            blocks=blocks,
            escalates=escalates,
            warns=warns,
        )
    if facts.confidential_transfer:
        risk += apply_extension_action(
            rules.confidential_transfer,
            "confidential transfer is enabled — balances can be hidden",
            blocks=blocks,
            escalates=escalates,
            warns=warns,
        )
    if facts.mint_close_authority:
        risk += apply_extension_action(
            rules.mint_close_authority,
            f"mint close authority {facts.mint_close_authority} can close this mint",
            blocks=blocks,
            escalates=escalates,
            warns=warns,
        )
    if facts.freeze_authority:
        risk += apply_extension_action(
            rules.freeze_authority,
            f"freeze authority {facts.freeze_authority} is set — holder accounts can be frozen",
            blocks=blocks,
            escalates=escalates,
            warns=warns,
        )
    if facts.mint_authority:
        risk += apply_extension_action(
            rules.mint_authority,
            f"mint authority {facts.mint_authority} is set — supply can be increased",
            blocks=blocks,
            escalates=escalates,
            warns=warns,
        )

    if not blocks and not escalates and not warns:
        if facts.program == "token-2022":
            info.append("token-2022 checks passed")
        else:
            info.append("spl token checks passed")

    return TokenScreen(
        ran=True,
        mint=mint,
        owner=facts.owner,
        program=facts.program,
        readable=True,
        extensions=list(facts.extension_names),
        block_reasons=blocks,
        escalate_reasons=escalates,
        warn_reasons=warns,
        info_reasons=info,
        risk_delta=risk,
        details={
            "program": facts.program,
            "owner": facts.owner,
            "decimals": facts.decimals,
            "supply": facts.supply,
            "mint_authority": facts.mint_authority,
            "freeze_authority": facts.freeze_authority,
            "extensions": list(facts.extension_names),
            "permanent_delegate": facts.permanent_delegate,
            "transfer_hook_program": facts.transfer_hook_program,
            "transfer_fee_bps": facts.transfer_fee_bps,
            "transfer_fee_older_bps": facts.transfer_fee_older_bps,
            "transfer_fee_newer_bps": facts.transfer_fee_newer_bps,
            "default_account_state": facts.default_account_state,
            "non_transferable": facts.non_transferable,
            "confidential_transfer": facts.confidential_transfer,
            "mint_close_authority": facts.mint_close_authority,
            "unknown_extension_types": list(facts.unknown_extension_types),
        },
    )


def _unreadable(mint: Optional[str], policy: Policy, kind: str, detail: str) -> TokenScreen:
    detail = _clip(detail)
    action = policy.token_extensions.on_unreadable
    if action is ExtensionAction.BLOCK:
        tail = "blocking the buy"
    else:
        # A failed read must not fall through to approve, whatever the knob says.
        action = ExtensionAction.ESCALATE
        tail = "escalating instead of approving a buy"
    verb = "read" if kind == "read" else "decoded"
    reason = f"mint account could not be {verb} ({detail}) — {tail}"
    blocks: list[str] = []
    escalates: list[str] = []
    warns: list[str] = []
    risk = apply_extension_action(
        action, reason, blocks=blocks, escalates=escalates, warns=warns
    )
    log.warning("mint %s: %s", (mint or "")[:12], reason)
    return TokenScreen(
        ran=True,
        mint=mint,
        readable=False,
        block_reasons=blocks,
        escalate_reasons=escalates,
        warn_reasons=warns,
        risk_delta=risk,
        error=detail,
    )


def _facts_from_bytes(owner: str, data: bytes) -> MintFacts:
    if len(data) == MULTISIG_LEN:
        raise DecodeError("account is a multisig, not a mint")
    if len(data) < MINT_LEN:
        raise DecodeError(f"mint data is {len(data)} bytes, expected at least {MINT_LEN}")
    if owner == SPL_TOKEN_PROGRAM and len(data) != MINT_LEN:
        raise DecodeError(f"SPL Token mint is {len(data)} bytes, expected {MINT_LEN}")
    base = _decode_base(data)
    facts = MintFacts(program=_program_name(owner), owner=owner, **base)
    if owner != TOKEN_2022_PROGRAM or len(data) == MINT_LEN:
        return facts
    if len(data) < TLV_START:
        raise DecodeError("token-2022 mint data is truncated")
    if any(data[MINT_LEN:ACCOUNT_TYPE_OFFSET]):
        raise DecodeError("mint extension padding is not zero")
    account_type = data[ACCOUNT_TYPE_OFFSET]
    if account_type == ACCOUNT_TYPE_ACCOUNT:
        raise DecodeError("account type is a token account, not a mint")
    if account_type != ACCOUNT_TYPE_MINT:
        raise DecodeError(f"account type byte is {account_type}, expected mint (1)")
    payloads, names, unknown = _walk_tlv(data[TLV_START:])
    facts.extension_names = names
    facts.unknown_extension_types = unknown
    _apply_payloads(facts, payloads)
    return facts


def _facts_from_parsed(owner: str, info: dict[str, Any]) -> MintFacts:
    if info.get("isInitialized") not in (True, 1):
        raise DecodeError("mint is not initialized")
    if "mintAuthority" not in info or "freezeAuthority" not in info:
        raise DecodeError("jsonParsed mint is missing authority fields")
    try:
        decimals = int(info.get("decimals") or 0)
        supply = int(info.get("supply") or 0)
    except (TypeError, ValueError) as e:
        raise DecodeError("jsonParsed mint has a bad supply or decimals") from e
    facts = MintFacts(
        program=_program_name(owner),
        owner=owner,
        mint_authority=_empty_as_none(info.get("mintAuthority")),
        freeze_authority=_empty_as_none(info.get("freezeAuthority")),
        decimals=decimals,
        supply=supply,
    )
    extensions = info.get("extensions") or []
    if not isinstance(extensions, list):
        raise DecodeError("jsonParsed extensions are not a list")
    for ext in extensions:
        if not isinstance(ext, dict):
            raise DecodeError("jsonParsed extension is not an object")
        raw_name = str(ext.get("extension") or "")
        name = _canonical_extension_name(raw_name)
        state = ext.get("state") if isinstance(ext.get("state"), dict) else {}
        facts.extension_names.append(name)
        _apply_parsed_extension(facts, name, state)
    return facts


def _apply_parsed_extension(facts: MintFacts, name: str, state: dict[str, Any]) -> None:
    if name == "permanentDelegate":
        if "delegate" not in state:
            raise DecodeError("permanent delegate extension is missing the delegate")
        facts.permanent_delegate = _empty_as_none(state.get("delegate"))
        return
    if name == "transferHook":
        if "programId" not in state and "program_id" not in state:
            raise DecodeError("transfer hook extension is missing the program id")
        facts.transfer_hook_program = _empty_as_none(
            state.get("programId", state.get("program_id"))
        )
        return
    if name == "transferFeeConfig":
        older = _fee_obj(state, "olderTransferFee", "older_transfer_fee")
        newer = _fee_obj(state, "newerTransferFee", "newer_transfer_fee")
        _set_fee(facts, _bps(older), _bps(newer))
        return
    if name == "defaultAccountState":
        raw_state = state.get("accountState", state.get("account_state"))
        if raw_state is None:
            raise DecodeError("default account state extension is missing accountState")
        facts.default_account_state = _parse_state_name(raw_state)
        return
    if name == "nonTransferable":
        facts.non_transferable = True
        return
    if name in ("confidentialTransferMint", "confidentialTransferFeeConfig"):
        facts.confidential_transfer = True
        return
    if name == "mintCloseAuthority":
        if "closeAuthority" not in state and "close_authority" not in state:
            raise DecodeError("mint close authority extension is missing closeAuthority")
        facts.mint_close_authority = _empty_as_none(
            state.get("closeAuthority", state.get("close_authority"))
        )
        return


def _apply_payloads(facts: MintFacts, payloads: dict[str, bytes]) -> None:
    if "permanentDelegate" in payloads:
        raw = payloads["permanentDelegate"]
        if len(raw) < 32:
            raise DecodeError("permanent delegate extension is truncated")
        facts.permanent_delegate = _nonzero_pubkey(raw[:32])
    if "transferHook" in payloads:
        raw = payloads["transferHook"]
        if len(raw) < 64:
            raise DecodeError("transfer hook extension is truncated")
        facts.transfer_hook_program = _nonzero_pubkey(raw[32:64])
    if "transferFeeConfig" in payloads:
        raw = payloads["transferFeeConfig"]
        if len(raw) < 108:
            raise DecodeError("transfer fee config extension is truncated")
        older = struct.unpack_from("<H", raw, 88)[0]
        newer = struct.unpack_from("<H", raw, 106)[0]
        _set_fee(facts, older, newer)
    if "defaultAccountState" in payloads:
        raw = payloads["defaultAccountState"]
        if len(raw) < 1:
            raise DecodeError("default account state extension is truncated")
        if raw[0] not in _STATE_NAMES:
            raise DecodeError(f"default account state {raw[0]} is not valid")
        facts.default_account_state = _STATE_NAMES[raw[0]]
    if "nonTransferable" in payloads:
        facts.non_transferable = True
    if "confidentialTransferMint" in payloads or "confidentialTransferFeeConfig" in payloads:
        facts.confidential_transfer = True
    if "mintCloseAuthority" in payloads:
        raw = payloads["mintCloseAuthority"]
        if len(raw) < 32:
            raise DecodeError("mint close authority extension is truncated")
        facts.mint_close_authority = _nonzero_pubkey(raw[:32])


def _set_fee(facts: MintFacts, older: int, newer: int) -> None:
    if older > 10_000 or newer > 10_000:
        raise DecodeError(f"transfer fee basis points {max(older, newer)} are out of range")
    facts.transfer_fee_older_bps = older
    facts.transfer_fee_newer_bps = newer
    # No epoch is fetched. The higher scheduled fee is the one that can apply.
    facts.transfer_fee_bps = max(older, newer)


def _walk_tlv(tlv: bytes) -> tuple[dict[str, bytes], list[str], list[int]]:
    payloads: dict[str, bytes] = {}
    names: list[str] = []
    unknown: list[int] = []
    offset = 0
    while offset < len(tlv):
        if offset + 2 > len(tlv):
            break
        typ = struct.unpack_from("<H", tlv, offset)[0]
        if typ == 0:
            break
        if offset + 4 > len(tlv):
            raise DecodeError("tlv header is truncated")
        length = struct.unpack_from("<H", tlv, offset + 2)[0]
        start = offset + 4
        end = start + length
        if end > len(tlv):
            raise DecodeError("tlv length exceeds account data")
        name = EXTENSION_NAMES.get(typ)
        if name is None:
            unknown.append(typ)
            name = f"unknown:{typ}"
        if name not in payloads:
            payloads[name] = tlv[start:end]
            names.append(name)
        offset = end
    return payloads, names, unknown


def _decode_base(data: bytes) -> dict[str, Any]:
    if data[45] != 1:
        raise DecodeError("mint is not initialized")
    return {
        "mint_authority": _coption_pubkey(data, 0, "mint authority"),
        "supply": struct.unpack_from("<Q", data, 36)[0],
        "decimals": data[44],
        "freeze_authority": _coption_pubkey(data, 46, "freeze authority"),
    }


def _coption_pubkey(data: bytes, offset: int, what: str) -> Optional[str]:
    tag = struct.unpack_from("<I", data, offset)[0]
    raw = data[offset + 4 : offset + 36]
    if tag == 0:
        return None
    if tag == 1:
        if len(raw) != 32:
            raise DecodeError(f"{what} pubkey is truncated")
        return _b58_pubkey(raw)
    raise DecodeError(f"{what} option tag is {tag}")


def _split_account_data(data: Any) -> tuple[Optional[bytes], Optional[dict[str, Any]]]:
    if isinstance(data, dict) and "parsed" in data:
        parsed = data.get("parsed") or {}
        if not isinstance(parsed, dict):
            raise DecodeError("jsonParsed account is not an object")
        kind = parsed.get("type")
        if kind not in (None, "mint"):
            raise DecodeError(f"account type is {kind}, not a mint")
        info = parsed.get("info")
        if not isinstance(info, dict):
            raise DecodeError("jsonParsed mint info is missing")
        return None, info
    if isinstance(data, list) and data:
        encoding = data[1] if len(data) > 1 else "base64"
        if encoding != "base64":
            raise DecodeError(f"unsupported account encoding {encoding}")
        if not isinstance(data[0], str):
            raise DecodeError("account data is not valid base64")
        try:
            return base64.b64decode(data[0], validate=False), None
        except Exception as e:
            raise DecodeError("account data is not valid base64") from e
    if isinstance(data, str):
        try:
            return base64.b64decode(data, validate=False), None
        except Exception as e:
            raise DecodeError("account data is not valid base64") from e
    raise DecodeError("account data is missing")


def _fee_obj(state: dict[str, Any], *keys: str) -> dict[str, Any]:
    for key in keys:
        value = state.get(key)
        if isinstance(value, dict):
            return value
    raise DecodeError("transfer fee config is missing a fee schedule")


def _bps(fee: dict[str, Any]) -> int:
    if "transferFeeBasisPoints" in fee:
        raw = fee["transferFeeBasisPoints"]
    elif "transfer_fee_basis_points" in fee:
        raw = fee["transfer_fee_basis_points"]
    else:
        raise DecodeError("transfer fee basis points are missing")
    try:
        return int(raw)
    except (TypeError, ValueError) as e:
        raise DecodeError("transfer fee basis points are not an integer") from e


def _parse_state_name(raw: Any) -> str:
    if isinstance(raw, int) or (isinstance(raw, str) and raw.isdigit()):
        value = int(raw)
        if value not in _STATE_NAMES:
            raise DecodeError(f"default account state {value} is not valid")
        return _STATE_NAMES[value]
    if isinstance(raw, str):
        name = raw.strip().lower()
        if name not in ("uninitialized", "initialized", "frozen"):
            raise DecodeError(f"default account state {raw!r} is not valid")
        return name
    raise DecodeError("default account state is not valid")


def _canonical_extension_name(name: str) -> str:
    key = "".join(ch for ch in name if ch.isalnum()).lower()
    return _PARSED_ALIASES.get(key, name or "unknown")


def _fee_schedule(older: Optional[int], newer: Optional[int]) -> str:
    if older is None or newer is None or older == newer:
        return ""
    return f" (older {older} bps, newer {newer} bps)"


def _program_name(owner: str) -> str:
    if owner == TOKEN_2022_PROGRAM:
        return "token-2022"
    if owner == SPL_TOKEN_PROGRAM:
        return "spl-token"
    return "unknown"


def _nonzero_pubkey(raw: bytes) -> Optional[str]:
    if len(raw) < 32 or raw[:32] == b"\x00" * 32:
        return None
    return _b58_pubkey(raw[:32])


def _b58_pubkey(raw: bytes) -> str:
    return base58.b58encode(raw).decode("ascii")


def _empty_as_none(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _is_pubkey(value: str) -> bool:
    try:
        Pubkey.from_string(value)
    except Exception:
        return False
    return True


def _rpc_value(result: Any) -> Any:
    if isinstance(result, dict) and "context" in result and "value" in result:
        return result.get("value")
    return result


def _clip(text: str) -> str:
    return " ".join(str(text).split())[:180]
