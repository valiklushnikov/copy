"""EIP-712 signing for Hyperliquid orders and user-signed actions.

This module is a 1-to-1 port of the relevant pieces of
``hyperliquid-python-sdk/hyperliquid/utils/signing.py`` (the canonical
implementation maintained by the Hyperliquid team). The byte layout of
:func:`action_hash` and the EIP-712 domains/types must match the SDK
exactly — Hyperliquid validates signatures server-side against the same
hash, so any divergence makes the signature invalid.

Two distinct signing schemes are exposed:

* :func:`sign_l1_action` — for L1 actions like orders, cancels, and
  modifies. Uses a *phantom agent* with a fixed ``chainId=1337`` domain
  and ``source = "a"`` (mainnet) or ``"b"`` (testnet).
* :func:`sign_user_signed_action` — for user-signed actions like
  withdraw, USD transfer, etc. Uses the
  ``HyperliquidSignTransaction`` domain with
  ``signatureChainId = "0x66eee"`` (421614) for both networks.
"""

from __future__ import annotations

import time
from typing import Any

import msgpack
from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_account.signers.local import LocalAccount
from eth_utils import keccak, to_hex

# ---------------------------------------------------------------------------
# Constants — must match the Hyperliquid SDK exactly
# ---------------------------------------------------------------------------

L1_DOMAIN_CHAIN_ID = 1337  # Phantom chain id used in the L1 EIP-712 domain
L1_DOMAIN_NAME = "Exchange"
USER_SIGNED_DOMAIN_NAME = "HyperliquidSignTransaction"
USER_SIGNED_CHAIN_ID_HEX = "0x66eee"  # 421614, used for *both* networks
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"

EIP712_DOMAIN_TYPE = [
    {"name": "name", "type": "string"},
    {"name": "version", "type": "string"},
    {"name": "chainId", "type": "uint256"},
    {"name": "verifyingContract", "type": "address"},
]

AGENT_TYPE = [
    {"name": "source", "type": "string"},
    {"name": "connectionId", "type": "bytes32"},
]


# ---------------------------------------------------------------------------
# Account / address helpers
# ---------------------------------------------------------------------------


def _load_account(private_key: str) -> LocalAccount:
    """Load a :class:`LocalAccount` from a hex private key.

    Raises ``ValueError`` for any malformed input.
    """
    try:
        return Account.from_key(private_key)
    except Exception as exc:  # eth_keys raises a variety of subclasses
        raise ValueError(f"Invalid private key: {exc}") from exc


def get_address_from_key(private_key: str) -> str:
    """Return the EIP-55 checksummed address for ``private_key``."""
    return _load_account(private_key).address


def address_to_bytes(address: str) -> bytes:
    """Decode a hex address (with or without ``0x`` prefix) to raw bytes."""
    return bytes.fromhex(address[2:] if address.startswith("0x") else address)


# ---------------------------------------------------------------------------
# Action hash — byte-exact port of SDK's ``action_hash``
# ---------------------------------------------------------------------------


def action_hash(
    action: Any,
    nonce: int,
    vault_address: str | None = None,
    expires_after: int | None = None,
) -> bytes:
    """Compute the keccak256 connection_id for an L1 action.

    Layout::

        msgpack(action) || nonce_be8 || vault_marker || optional_expires

    where ``vault_marker`` is ``0x00`` when ``vault_address`` is ``None``
    or ``0x01 || addr_bytes`` otherwise, and ``optional_expires`` (when
    ``expires_after`` is set) is ``0x00 || expires_be8``.
    """
    data = msgpack.packb(action)
    data += nonce.to_bytes(8, "big")
    if vault_address is None:
        data += b"\x00"
    else:
        data += b"\x01"
        data += address_to_bytes(vault_address)
    if expires_after is not None:
        data += b"\x00"
        data += expires_after.to_bytes(8, "big")
    return keccak(data)


# ---------------------------------------------------------------------------
# EIP-712 payload builders
# ---------------------------------------------------------------------------


def construct_phantom_agent(connection_id: bytes, is_mainnet: bool) -> dict[str, Any]:
    """Build the phantom Agent struct signed for L1 actions."""
    return {
        "source": "a" if is_mainnet else "b",
        "connectionId": connection_id,
    }


def l1_payload(phantom_agent: dict[str, Any]) -> dict[str, Any]:
    """Build the EIP-712 typed data envelope for an L1 phantom Agent."""
    return {
        "domain": {
            "chainId": L1_DOMAIN_CHAIN_ID,
            "name": L1_DOMAIN_NAME,
            "verifyingContract": ZERO_ADDRESS,
            "version": "1",
        },
        "types": {
            "Agent": AGENT_TYPE,
            "EIP712Domain": EIP712_DOMAIN_TYPE,
        },
        "primaryType": "Agent",
        "message": phantom_agent,
    }


def user_signed_payload(
    primary_type: str,
    payload_types: list[dict[str, str]],
    action: dict[str, Any],
) -> dict[str, Any]:
    """Build the EIP-712 typed data envelope for a user-signed action."""
    chain_id = int(action["signatureChainId"], 16)
    return {
        "domain": {
            "name": USER_SIGNED_DOMAIN_NAME,
            "version": "1",
            "chainId": chain_id,
            "verifyingContract": ZERO_ADDRESS,
        },
        "types": {
            primary_type: payload_types,
            "EIP712Domain": EIP712_DOMAIN_TYPE,
        },
        "primaryType": primary_type,
        "message": action,
    }


# ---------------------------------------------------------------------------
# Signing primitives
# ---------------------------------------------------------------------------


def _sign_inner(account: LocalAccount, data: dict[str, Any]) -> dict[str, Any]:
    """Sign an EIP-712 typed data envelope and return ``{r, s, v}``."""
    structured_data = encode_typed_data(full_message=data)
    signed = account.sign_message(structured_data)
    return {
        "r": to_hex(signed["r"]),
        "s": to_hex(signed["s"]),
        "v": signed["v"],
    }


def sign_l1_action(
    private_key: str,
    action: Any,
    nonce: int,
    vault_address: str | None = None,
    is_mainnet: bool = True,
    expires_after: int | None = None,
) -> dict[str, Any]:
    """Sign an L1 action (orders, cancels, modifies) for Hyperliquid.

    Returns the EIP-712 signature as ``{"r": "0x...", "s": "0x...", "v": int}``.
    """
    account = _load_account(private_key)
    connection_id = action_hash(action, nonce, vault_address, expires_after)
    phantom_agent = construct_phantom_agent(connection_id, is_mainnet)
    data = l1_payload(phantom_agent)
    return _sign_inner(account, data)


def sign_user_signed_action(
    private_key: str,
    action: dict[str, Any],
    payload_types: list[dict[str, str]],
    primary_type: str,
    is_mainnet: bool = True,
) -> dict[str, Any]:
    """Sign a user-signed action (withdraw, transfer, etc.).

    The ``action`` dict is mutated in-place to include the
    ``signatureChainId`` and ``hyperliquidChain`` fields required by the
    SDK schema before hashing.
    """
    account = _load_account(private_key)
    action["signatureChainId"] = USER_SIGNED_CHAIN_ID_HEX
    action["hyperliquidChain"] = "Mainnet" if is_mainnet else "Testnet"
    data = user_signed_payload(primary_type, payload_types, action)
    return _sign_inner(account, data)


def sign_order_action(
    private_key: str,
    action: dict[str, Any],
    nonce: int,
    vault_address: str | None = None,
    is_mainnet: bool = True,
    expires_after: int | None = None,
) -> dict[str, Any]:
    """Sign an order action and assemble the full ``/exchange`` POST body.

    This is a thin convenience wrapper around :func:`sign_l1_action` that
    returns the JSON payload Hyperliquid expects on the wire::

        {
            "action": {...},
            "nonce": <int>,
            "signature": {"r": "0x...", "s": "0x...", "v": int},
            "vaultAddress": <str|None>,
        }

    When ``expires_after`` is provided it is included as ``expiresAfter``.
    """
    signature = sign_l1_action(
        private_key=private_key,
        action=action,
        nonce=nonce,
        vault_address=vault_address,
        is_mainnet=is_mainnet,
        expires_after=expires_after,
    )
    payload: dict[str, Any] = {
        "action": action,
        "nonce": nonce,
        "signature": signature,
        "vaultAddress": vault_address,
    }
    if expires_after is not None:
        payload["expiresAfter"] = expires_after
    return payload


def get_timestamp_ms() -> int:
    """Return the current Unix time in milliseconds (Hyperliquid nonce)."""
    return int(time.time() * 1000)
