"""``/api/v1/trading/*`` — trader-facing trading routes.

These routes let a trader (JWT auth, ``role="trader"``) operate their
own linked master's Hyperliquid account without ever handling the
signing key themselves: the coordinator stores the master's agent key
encrypted, and this API decrypts it in-process, builds + signs the
action, and forwards it to the Hyperliquid exchange endpoint.

Why server-side trading? Traders in restricted jurisdictions (UK etc.)
need an intermediated path — the encrypted agent key stays on our
server; only the signed payload reaches Hyperliquid.
"""

from __future__ import annotations

import time as _time
from decimal import ROUND_DOWN, Decimal
from typing import Any
import httpx

import orjson
import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_db, get_hl_client, get_redis, require_trader
from src.common.crypto import decrypt_key
from src.common.hl_client import HyperliquidClient
from src.common.models import Master, MasterTrade, User
from src.common.signer import get_timestamp_ms, sign_l1_action, sign_order_action

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/v1/trading", tags=["trading"])

SLIPPAGE_BPS = 50  # 0.5% IOC cushion for market orders / closes


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class PlaceOrderRequest(BaseModel):
    coin: str
    side: str  # "buy" / "sell"
    size: float
    price: float | None = None  # None → market (IOC at current mid)
    reduce_only: bool = False
    order_type: str = "market"  # "market" / "limit"
    tp: float | None = None  # Take Profit Market trigger price
    sl: float | None = None  # Stop Loss Market trigger price


class ClosePositionRequest(BaseModel):
    coin: str
    percent: int = 100  # 25 | 50 | 75 | 100


class SetLeverageRequest(BaseModel):
    coin: str
    leverage: int = Field(ge=1)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _settings() -> Any:
    from src.api import deps as api_deps

    s = api_deps._settings
    if s is None:
        raise HTTPException(status_code=500, detail="Settings not initialized")
    return s


def _encryption_key() -> str:
    s = _settings()
    key = getattr(s, "encryption_key", None)
    if not key:
        raise HTTPException(status_code=500, detail="encryption_key not configured")
    return key


def _is_mainnet() -> bool:
    return getattr(_settings(), "hyperliquid_network", "mainnet") == "mainnet"


async def _get_trader_master(user: User, db: AsyncSession) -> Master:
    """Return the active master strategy linked to ``user``, or 400."""
    result = await db.execute(
        select(Master).where(
            Master.user_id == user.id,
            Master.status == "active",
        )
    )
    master = result.scalar_one_or_none()
    if master is None:
        raise HTTPException(
            status_code=400, detail="No active master account linked"
        )
    return master


async def _get_coin_meta(redis: Any, coin: str) -> dict[str, Any]:
    raw = await redis.get(f"meta:{coin}")
    if raw is None:
        raise HTTPException(status_code=400, detail=f"Unknown coin {coin}")
    try:
        return orjson.loads(raw)
    except orjson.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=f"Meta decode failed: {exc}")


def _round_price_int(price: float | Decimal) -> str:
    """Round a price to whole-dollar tick (BTC-style)."""
    return str(
        Decimal(str(price)).quantize(Decimal("1"), rounding=ROUND_DOWN)
    )


def _round_price_sig_figs(price: Decimal, sig_figs: int = 5) -> str:
    """Round price to N significant figures — works for any coin (BTC, DOGE, PEPE, etc.)."""
    if price <= 0:
        return "0"
    magnitude = int(price.log10().to_integral_value(rounding=ROUND_DOWN))
    decimal_places = max(0, sig_figs - 1 - int(magnitude))
    quantize = Decimal(10) ** -decimal_places
    rounded = price.quantize(quantize, rounding=ROUND_DOWN)
    return f"{rounded.normalize():f}"

def _format_price(price: Decimal) -> str:
    """Normalise to string without trailing zeros."""
    return f"{price.normalize():f}"


def _format_size(size: float | Decimal) -> str:
    """Format size without scientific notation (e.g. 0.00006, not 6e-05)."""
    d = Decimal(str(size))
    if d == d.to_integral_value():
        return str(int(d))
    return f"{d.normalize():f}"


def _build_trigger_order(
    asset: int,
    *,
    is_buy: bool,
    trigger_price: str,
    size: float,
    tpsl: str,  # "tp" or "sl"
) -> dict[str, Any]:
    trigger_px = trigger_price
    return {
        "type": "order",
        "orders": [
            {
                "a": asset,
                "b": is_buy,
                "p": trigger_px,
                "s": _format_size(size),
                "r": True,
                "t": {"trigger": {"isMarket": True, "triggerPx": trigger_px, "tpsl": tpsl}},
            }
        ],
        "grouping": "positionTpsl",
    }


def _hl_raise_for_error(resp: dict[str, Any], context: str) -> None:
    """Raise HTTPException on top-level or per-order errors from Hyperliquid."""
    if resp.get("status") != "ok":
        detail = resp.get("response") or resp
        raise HTTPException(status_code=400, detail=f"{context}: {detail}")
    try:
        for s in resp["response"]["data"]["statuses"]:
            if "error" in s:
                raise HTTPException(status_code=400, detail=f"{context}: {s['error']}")
    except (KeyError, TypeError):
        pass


def _build_limit_order(
    asset: int,
    *,
    is_buy: bool,
    price: str | Decimal,
    size: float | Decimal,
    tif: str,
    reduce_only: bool,
) -> dict[str, Any]:
    return {
        "type": "order",
        "orders": [
            {
                "a": asset,
                "b": is_buy,
                "p": _format_price(Decimal(str(price))),
                "s": _format_size(size),
                "r": reduce_only,
                "t": {"limit": {"tif": tif}},
            }
        ],
        "grouping": "na",
    }


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------


@router.post("/order")
async def place_order(
    body: PlaceOrderRequest,
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> dict[str, Any]:
    master = await _get_trader_master(user, db)
    meta = await _get_coin_meta(redis, body.coin)
    asset_index = int(meta["asset_index"])

    is_buy = body.side.lower() == "buy"
    slippage = Decimal(SLIPPAGE_BPS) / Decimal("10000")

    if body.order_type == "market":
        mids = await hl_client.get_all_mids()
        mid_raw = mids.get(body.coin)
        if mid_raw is None:
            raise HTTPException(
                status_code=400, detail=f"No mid price for {body.coin}"
            )
        mid = Decimal(str(mid_raw))
        price_dec = mid * (Decimal("1") + slippage) if is_buy else mid * (
            Decimal("1") - slippage
        )
        price = _round_price_sig_figs(price_dec)
        tif = "Ioc"
    else:
        if body.price is None:
            raise HTTPException(
                status_code=400, detail="price is required for limit orders"
            )
        price_dec = Decimal(str(body.price))
        price = _round_price_sig_figs(price_dec)
        tif = "Gtc"

    private_key = decrypt_key(master.agent_key_encrypted, _encryption_key())

    action = _build_limit_order(
        asset_index,
        is_buy=is_buy,
        price=price,
        size=body.size,
        tif=tif,
        reduce_only=body.reduce_only,
    )
    payload = sign_order_action(
        private_key=private_key,
        action=action,
        nonce=get_timestamp_ms(),
        vault_address=None,
        is_mainnet=_is_mainnet(),
    )
    response = await hl_client.place_order(payload)
    log.info(
        "trading_order_placed",
        user_id=user.id,
        coin=body.coin,
        side=body.side,
        size=body.size,
        order_type=body.order_type,
        hl_response=response,
    )
    _hl_raise_for_error(response, "order")

    if body.order_type == "market" and (body.tp is not None or body.sl is not None):
        close_is_buy = not is_buy
        nonce_offset = 1
        for tpsl_type, tpsl_price in (("tp", body.tp), ("sl", body.sl)):
            if tpsl_price is None:
                continue
            trigger_action = _build_trigger_order(
                asset_index,
                is_buy=close_is_buy,
                trigger_price=_format_price(Decimal(str(tpsl_price))),
                size=body.size,
                tpsl=tpsl_type,
            )
            trigger_payload = sign_order_action(
                private_key=private_key,
                action=trigger_action,
                nonce=get_timestamp_ms() + nonce_offset,
                vault_address=None,
                is_mainnet=_is_mainnet(),
            )
            tpsl_response = await hl_client.place_order(trigger_payload)
            log.info(
                "trading_tpsl_placed",
                user_id=user.id,
                coin=body.coin,
                tpsl=tpsl_type,
                price=tpsl_price,
                hl_response=tpsl_response,
            )
            _hl_raise_for_error(tpsl_response, tpsl_type)
            nonce_offset += 1

    return response


@router.post("/close")
async def close_position(
    body: ClosePositionRequest,
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> dict[str, Any]:
    master = await _get_trader_master(user, db)
    meta = await _get_coin_meta(redis, body.coin)
    asset_index = int(meta["asset_index"])

    try:
        state = await hl_client.get_clearinghouse_state(master.wallet_address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail="Hyperliquid API error")
    position = None
    for p in state.get("assetPositions", []) or []:
        pos = p.get("position") or {}
        if pos.get("coin") == body.coin:
            position = pos
            break
    if position is None:
        raise HTTPException(status_code=400, detail="No open position")

    try:
        szi = Decimal(str(position.get("szi") or "0"))
    except Exception:
        szi = Decimal(0)
    if szi == 0:
        raise HTTPException(status_code=400, detail="No open position")

    is_long = szi > 0
    is_buy = not is_long  # closing long → sell; closing short → buy
    full_size = szi.copy_abs()

    # Partial close: round DOWN to sz_decimals so we never exceed the position.
    # 100% is kept exact — avoids leaving dust from rounding.
    sz_decimals = int(meta.get("sz_decimals", 5))
    if body.percent == 100:
        size = full_size
    else:
        if body.percent not in (25, 50, 75):
            raise HTTPException(status_code=400, detail="percent must be 25, 50, 75 or 100")
        quantize = Decimal(10) ** -sz_decimals
        size = (full_size * Decimal(body.percent) / Decimal(100)).quantize(
            quantize, rounding=ROUND_DOWN
        )
        if size <= 0:
            raise HTTPException(
                status_code=400,
                detail=f"Close size rounds to zero at {sz_decimals} decimals",
            )

    mids = await hl_client.get_all_mids()
    mid_raw = mids.get(body.coin)
    if mid_raw is None:
        raise HTTPException(
            status_code=400, detail=f"No mid price for {body.coin}"
        )
    mid = Decimal(str(mid_raw))
    slippage = Decimal(SLIPPAGE_BPS) / Decimal("10000")
    price_dec = mid * (Decimal("1") + slippage) if is_buy else mid * (
        Decimal("1") - slippage
    )
    price = _round_price_sig_figs(price_dec)

    private_key = decrypt_key(master.agent_key_encrypted, _encryption_key())

    action = _build_limit_order(
        asset_index,
        is_buy=is_buy,
        price=price,
        size=size,
        tif="Ioc",
        reduce_only=True,
    )
    payload = sign_order_action(
        private_key=private_key,
        action=action,
        nonce=get_timestamp_ms(),
        vault_address=None,
        is_mainnet=_is_mainnet(),
    )
    response = await hl_client.place_order(payload)
    _hl_raise_for_error(response, "close")
    log.info(
        "trading_position_closed",
        user_id=user.id,
        coin=body.coin,
        direction="LONG" if is_long else "SHORT",
        size=str(size),
        percent=body.percent,
        hl_response=response,
    )
    return response


@router.post("/leverage")
async def set_leverage(
    body: SetLeverageRequest,
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> dict[str, Any]:
    master = await _get_trader_master(user, db)
    meta = await _get_coin_meta(redis, body.coin)
    asset_index = int(meta["asset_index"])

    private_key = decrypt_key(master.agent_key_encrypted, _encryption_key())

    action = {
        "type": "updateLeverage",
        "asset": asset_index,
        "isCross": True,
        "leverage": body.leverage,
    }
    nonce = get_timestamp_ms()
    signature = sign_l1_action(
        private_key=private_key,
        action=action,
        nonce=nonce,
        vault_address=None,
        is_mainnet=_is_mainnet(),
    )
    payload = {
        "action": action,
        "nonce": nonce,
        "signature": signature,
        "vaultAddress": None,
    }
    response = await hl_client.update_leverage(payload)
    log.info(
        "trading_leverage_set",
        user_id=user.id,
        coin=body.coin,
        leverage=body.leverage,
    )
    return response


# ---------------------------------------------------------------------------
# Read-only views
# ---------------------------------------------------------------------------


@router.get("/positions")
async def get_positions(
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> list[dict[str, Any]]:
    master = await _get_trader_master(user, db)
    try:
        state = await hl_client.get_clearinghouse_state(master.wallet_address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail="Hyperliquid API error")

    positions: list[dict[str, Any]] = []
    for p in state.get("assetPositions", []) or []:
        pos = p.get("position") or {}
        positions.append(
            {
                "coin": pos.get("coin"),
                "size": pos.get("szi"),
                "entry_px": pos.get("entryPx"),
                "unrealized_pnl": pos.get("unrealizedPnl"),
                "leverage": (pos.get("leverage") or {}).get("value"),
            }
        )
    return positions


@router.get("/balance")
async def get_balance(
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> dict[str, Any]:
    master = await _get_trader_master(user, db)
    try:
        state = await hl_client.get_clearinghouse_state(master.wallet_address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail="Hyperliquid API error")
    ms = state.get("marginSummary", {}) or {}
    return {
        "account_value": ms.get("accountValue"),
        "total_margin_used": ms.get("totalMarginUsed"),
        "withdrawable": state.get("withdrawable"),
        "total_ntl_pos": ms.get("totalNtlPos"),
    }


def _detect_tpsl(o: dict[str, Any]) -> str | None:
    """Classify a frontend open order as 'tp', 'sl', or None."""
    if not o.get("isTrigger"):
        return None
    trigger_px = o.get("triggerPx")
    if not trigger_px or str(trigger_px) == "0":
        return None
    # Primary: explicit tpsl field ("tp" / "sl")
    tpsl = (o.get("tpsl") or "").lower()
    if tpsl in ("tp", "sl"):
        return tpsl
    # Fallback: parse human-readable orderType string
    order_type_str = (o.get("orderType") or "").lower()
    if "take profit" in order_type_str:
        return "tp"
    if "stop loss" in order_type_str or "stop market" in order_type_str:
        return "sl"
    return None


@router.get("/orders")
async def get_open_orders(
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> list[dict[str, Any]]:
    """Return all open orders (limit + TP/SL) for the master account."""
    master = await _get_trader_master(user, db)
    try:
        orders = await hl_client.get_frontend_open_orders(master.wallet_address)
    except (ValueError, httpx.HTTPStatusError):
        return []
    result = []
    for o in orders:
        tpsl = _detect_tpsl(o)
        if tpsl is not None:
            result.append({
                "oid": o.get("oid"),
                "coin": o.get("coin"),
                "order_type": tpsl,          # "tp" | "sl"
                "price": str(o.get("triggerPx", "")),
                "sz": o.get("sz"),
                "side": o.get("side"),
                "reduce_only": o.get("reduceOnly", False),
            })
        elif not o.get("isTrigger"):
            result.append({
                "oid": o.get("oid"),
                "coin": o.get("coin"),
                "order_type": "limit",
                "price": str(o.get("limitPx", "")),
                "sz": o.get("sz"),
                "side": o.get("side"),
                "reduce_only": o.get("reduceOnly", False),
            })
    return result


class CancelOrderRequest(BaseModel):
    oid: int
    coin: str


@router.post("/cancel")
async def cancel_order(
    body: CancelOrderRequest,
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> dict[str, Any]:
    """Cancel an open order on the master account."""
    master = await _get_trader_master(user, db)
    meta = await _get_coin_meta(redis, body.coin)
    asset_index = int(meta["asset_index"])
    private_key = decrypt_key(master.agent_key_encrypted, _encryption_key())
    action = {
        "type": "cancel",
        "cancels": [{"a": asset_index, "o": body.oid}],
    }
    payload = sign_order_action(
        private_key=private_key,
        action=action,
        nonce=get_timestamp_ms(),
        vault_address=None,
        is_mainnet=_is_mainnet(),
    )
    response = await hl_client.cancel_order(payload)
    _hl_raise_for_error(response, "cancel")
    return response


class SetTpslRequest(BaseModel):
    coin: str
    tpsl_type: str       # "tp" | "sl"
    price: float
    size: float
    is_long: bool        # True → long position → trigger order is SELL
    cancel_oid: int | None = None   # existing TP/SL order to cancel first


@router.post("/tpsl")
async def set_tpsl(
    body: SetTpslRequest,
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> dict[str, Any]:
    """Cancel (optional) then place a standalone TP or SL trigger order."""
    if body.tpsl_type not in ("tp", "sl"):
        raise HTTPException(status_code=400, detail="tpsl_type must be 'tp' or 'sl'")

    master = await _get_trader_master(user, db)
    meta = await _get_coin_meta(redis, body.coin)
    asset_index = int(meta["asset_index"])
    private_key = decrypt_key(master.agent_key_encrypted, _encryption_key())

    # ── Cancel existing order first ───────────────────────────────────────
    if body.cancel_oid is not None:
        cancel_action = {
            "type": "cancel",
            "cancels": [{"a": asset_index, "o": body.cancel_oid}],
        }
        cancel_payload = sign_order_action(
            private_key=private_key,
            action=cancel_action,
            nonce=get_timestamp_ms(),
            vault_address=None,
            is_mainnet=_is_mainnet(),
        )
        cancel_resp = await hl_client.cancel_order(cancel_payload)
        _hl_raise_for_error(cancel_resp, "cancel_tpsl")

    # ── Place new trigger order ───────────────────────────────────────────
    is_buy = not body.is_long   # long pos → TP/SL sells; short pos → TP/SL buys
    trigger_price = _format_price(Decimal(str(body.price)))

    action = _build_trigger_order(
        asset_index,
        is_buy=is_buy,
        trigger_price=trigger_price,
        size=body.size,
        tpsl=body.tpsl_type,
    )
    payload = sign_order_action(
        private_key=private_key,
        action=action,
        nonce=get_timestamp_ms(),
        vault_address=None,
        is_mainnet=_is_mainnet(),
    )
    response = await hl_client.place_order(payload)
    _hl_raise_for_error(response, "set_tpsl")
    log.info("trading_tpsl_set", user_id=user.id, coin=body.coin,
             tpsl_type=body.tpsl_type, price=body.price)
    return response


def _trade_side_for_order(o: dict[str, Any]) -> str:
    """Determine which trade side (long/short) an open order belongs to."""
    order_side = o.get("side", "")  # "B" (buy) or "A" (ask/sell)
    is_reduce = o.get("reduce_only", False)
    order_type = o.get("order_type", "")
    if is_reduce or order_type in ("tp", "sl"):
        # TP/SL reduce the existing position, so they belong to the opposite direction
        return "long" if order_side == "A" else "short"
    # Regular limit: buying opens/adds long, selling opens/adds short
    return "long" if order_side == "B" else "short"


@router.get("/active-trades")
async def get_active_trades(
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
    redis: Any = Depends(get_redis),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> list[dict[str, Any]]:
    """Return active trades grouped by coin+side (hedge mode).

    Each trade bundles the open position, limit orders, and TP/SL orders
    for one side. Creates or reuses a ``master_trades`` DB record so callers
    get a stable ``trade_id`` for future desync logic.
    """
    master = await _get_trader_master(user, db)

    # ── fetch live data from Hyperliquid ──────────────────────────────────
    try:
        state = await hl_client.get_clearinghouse_state(master.wallet_address)
    except (ValueError, httpx.HTTPStatusError) as exc:
        raise HTTPException(status_code=502, detail=f"Hyperliquid API error: {exc}")

    try:
        raw_orders = await hl_client.get_frontend_open_orders(master.wallet_address)
    except (ValueError, httpx.HTTPStatusError):
        raw_orders = []

    # ── classify open orders (same logic as /orders) ─────────────────────
    open_orders: list[dict[str, Any]] = []
    for o in raw_orders:
        tpsl = _detect_tpsl(o)
        trigger_cond = o.get("triggerCondition") or ""
        if tpsl is not None:
            open_orders.append({
                "oid": o.get("oid"),
                "coin": o.get("coin"),
                "order_type": tpsl,
                "price": str(o.get("triggerPx", "")),
                "sz": o.get("sz"),
                "orig_sz": o.get("origSz"),
                "side": o.get("side"),
                "reduce_only": True,
                "timestamp": o.get("timestamp"),
                "trigger_condition": trigger_cond,
            })
        elif not o.get("isTrigger"):
            open_orders.append({
                "oid": o.get("oid"),
                "coin": o.get("coin"),
                "order_type": "limit",
                "price": str(o.get("limitPx", "")),
                "sz": o.get("sz"),
                "orig_sz": o.get("origSz"),
                "side": o.get("side"),
                "reduce_only": o.get("reduceOnly", False),
                "timestamp": o.get("timestamp"),
                "trigger_condition": trigger_cond,
            })

    # ── build trade map keyed by (coin, side) ─────────────────────────────
    TradeKey = tuple[str, str]
    trade_map: dict[TradeKey, dict[str, Any]] = {}

    for p in state.get("assetPositions", []) or []:
        pos = p.get("position") or {}
        coin = pos.get("coin")
        if not coin:
            continue
        try:
            szi = float(pos.get("szi") or 0)
        except (TypeError, ValueError):
            szi = 0.0
        if szi == 0:
            continue
        trade_side = "long" if szi > 0 else "short"
        key: TradeKey = (coin, trade_side)
        trade_map.setdefault(key, {"position": None, "orders": []})
        funding = pos.get("cumFunding") or {}
        pos_value_str = str(pos.get("positionValue") or "0")
        try:
            mark_px_str = str(round(float(pos_value_str) / abs(szi), 8)) if abs(szi) > 0 else "0"
        except Exception:
            mark_px_str = "0"
        trade_map[key]["position"] = {
            "coin": coin,
            "size": pos.get("szi"),
            "entry_px": pos.get("entryPx"),
            "unrealized_pnl": pos.get("unrealizedPnl"),
            "leverage": (pos.get("leverage") or {}).get("value"),
            "position_value": pos_value_str,
            "liq_px": pos.get("liquidationPx"),
            "margin_used": pos.get("marginUsed"),
            "cum_funding": str(funding.get("sinceOpen", "0")),
            "mark_px": mark_px_str,
        }

    for o in open_orders:
        coin = o.get("coin")
        if not coin:
            continue
        trade_side = _trade_side_for_order(o)
        key = (coin, trade_side)
        trade_map.setdefault(key, {"position": None, "orders": []})
        trade_map[key]["orders"].append(o)

    # ── sync master_trades records ────────────────────────────────────────
    active_keys = set(trade_map.keys())

    # close stale active trades that no longer have position or orders
    stale_stmt = select(MasterTrade).where(
        MasterTrade.master_id == master.id,
        MasterTrade.status == "active",
    )
    existing_active: list[MasterTrade] = list(
        (await db.execute(stale_stmt)).scalars()
    )
    _TRADE_ID_KEY = "master_trade:{master_id}:{coin}:{side}"
    for row in existing_active:
        if (row.coin, row.side) not in active_keys:
            row.status = "closed"
            await redis.delete(
                _TRADE_ID_KEY.format(
                    master_id=master.id, coin=row.coin, side=row.side
                )
            )

    # find or create records for currently active trades
    result: list[dict[str, Any]] = []
    for (coin, trade_side), data in trade_map.items():
        lookup = select(MasterTrade).where(
            MasterTrade.master_id == master.id,
            MasterTrade.coin == coin,
            MasterTrade.side == trade_side,
            MasterTrade.status == "active",
        )
        trade_row = (await db.execute(lookup)).scalar_one_or_none()
        if trade_row is None:
            trade_row = MasterTrade(
                master_id=master.id,
                coin=coin,
                side=trade_side,
                status="active",
            )
            db.add(trade_row)
            await db.flush()

        result.append({
            "trade_id": trade_row.id,
            "coin": coin,
            "side": trade_side,
            "position": data["position"],
            "orders": data["orders"],
        })

    await db.commit()
    return result


@router.get("/instruments")
async def get_instruments(
    user: User = Depends(require_trader),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """Return the active instruments this trader's master is allowed to trade.

    Resolved via ``master_instruments`` — admins grant a master access
    to a subset of the catalog, and the trader sees only that subset in
    their panel. Returns an empty list when the master has no
    assignments yet.
    """
    from src.common.models import Instrument, MasterInstrument

    master = await _get_trader_master(user, db)
    stmt = (
        select(Instrument)
        .join(MasterInstrument, MasterInstrument.instrument_id == Instrument.id)
        .where(
            MasterInstrument.master_id == master.id,
            Instrument.status == "active",
        )
        .order_by(Instrument.asset_index)
    )
    result = await db.execute(stmt)
    instruments = list(result.scalars().all())
    return [
        {
            "coin": i.coin,
            "asset_index": i.asset_index,
            "sz_decimals": i.sz_decimals,
            "max_leverage": i.max_leverage,
        }
        for i in instruments
    ]


# ---------------------------------------------------------------------------
# Candles (for charting)
# ---------------------------------------------------------------------------

_INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


@router.get("/candles/{coin}")
async def get_candles(
    coin: str,
    interval: str = "1m",
    _user: User = Depends(require_trader),
    hl_client: HyperliquidClient = Depends(get_hl_client),
) -> list[dict[str, Any]]:
    """Return 300 candles for ``coin`` in lightweight-charts format."""
    now_ms = int(_time.time() * 1000)
    step = _INTERVAL_MS.get(interval, 60_000)
    start_ms = now_ms - 300 * step
    try:
        data = await hl_client._post_info(
            {
                "type": "candleSnapshot",
                "req": {
                    "coin": coin,
                    "interval": interval,
                    "startTime": start_ms,
                    "endTime": now_ms,
                },
            }
        )
        return [
            {
                "time": int(c["t"]) // 1000,
                "open": float(c["o"]),
                "high": float(c["h"]),
                "low": float(c["l"]),
                "close": float(c["c"]),
            }
            for c in (data or [])
        ]
    except Exception:  # noqa: BLE001
        return []
