"""Interactive Hyperliquid API explorer.

Run from the project root:

    venv/bin/python scripts/explore_hl.py

Each menu item issues a request to the Hyperliquid info/exchange API or
opens a websocket subscription, prints the raw JSON response (pretty
formatted via :mod:`orjson`), shows a short human-readable summary, and
saves a timestamped copy of the response under ``scripts/responses/``.

Items 1-12 are read-only. Items 13-20 place / cancel real orders on
Hyperliquid mainnet using the configured agent wallet — every trading
action prompts for confirmation before sending.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import orjson
import websockets

# Make ``src/`` importable when the script is launched directly.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.common.signer import (  # noqa: E402  (path setup must precede import)
    get_timestamp_ms,
    sign_l1_action,
    sign_order_action,
)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

# Main wallet — funds and positions live here. info-endpoint queries use it.
ADDRESS = "0x351ba1ff24211bf436147177CD1078D93838732c"

# Agent wallet — approved by the main wallet, signs trading actions.
AGENT_ADDRESS = "0xE9d7620B4d484b6D2A1aAF29477De5dDb35103d9"
AGENT_PRIVATE_KEY = "0xf33ee7f7abaa4d5dcd092b3b897babe1048df7a2e190fd7c168f70f5667e98b7"

BASE_URL = "https://api.hyperliquid.xyz"
WS_URL = "wss://api.hyperliquid.xyz/ws"

INFO_URL = f"{BASE_URL}/info"
EXCHANGE_URL = f"{BASE_URL}/exchange"

IS_MAINNET = True

# Default trade params for menu items 13/14
BTC_TRADE_SIZE = 0.001  # min BTC perp size
BTC_SLIPPAGE = 0.005    # 0.5% IOC slippage cushion

SCRIPT_DIR = Path(__file__).resolve().parent
RESPONSES_DIR = SCRIPT_DIR / "responses"

# Cached perp meta — fetched lazily on first use
_meta_cache: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def pretty(obj: Any) -> str:
    """Pretty-print any JSON-serializable object via orjson."""
    return orjson.dumps(obj, option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS).decode()


def save_response(name: str, payload: Any) -> Path:
    """Persist a response under ``scripts/responses/<name>__<ts>.json``."""
    RESPONSES_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    path = RESPONSES_DIR / f"{name}__{ts}.json"
    path.write_bytes(orjson.dumps(payload, option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS))
    return path


def section(title: str) -> None:
    print()
    print("=" * 70)
    print(title)
    print("=" * 70)


def now_ms() -> int:
    return int(time.time() * 1000)


async def post_info(client: httpx.AsyncClient, body: dict[str, Any]) -> Any:
    """POST a body to ``/info`` and return decoded JSON."""
    response = await client.post(INFO_URL, json=body, timeout=15.0)
    response.raise_for_status()
    return response.json()


# ---------------------------------------------------------------------------
# Trading helpers
# ---------------------------------------------------------------------------


async def post_exchange(client: httpx.AsyncClient, payload: dict[str, Any]) -> Any:
    """POST a signed payload to ``/exchange`` and return decoded JSON.

    Does *not* raise on non-200 — Hyperliquid sometimes wraps errors in a
    200 response, and we want to print whatever the exchange returns.
    """
    response = await client.post(EXCHANGE_URL, json=payload, timeout=15.0)
    try:
        return response.json()
    except Exception:
        return {"_status": response.status_code, "_text": response.text}


async def get_meta_cached(client: httpx.AsyncClient) -> dict[str, Any]:
    """Return the perp meta, fetching once per process."""
    global _meta_cache
    if _meta_cache is None:
        _meta_cache = await post_info(client, {"type": "meta"})
    return _meta_cache


async def get_asset_index(client: httpx.AsyncClient, coin: str) -> int:
    """Look up the asset index of ``coin`` (e.g. ``"BTC"``) in the perp universe."""
    meta = await get_meta_cached(client)
    for i, entry in enumerate(meta.get("universe", [])):
        if entry.get("name") == coin:
            return i
    raise ValueError(f"Coin {coin!r} not found in perp universe")


async def get_mid_price(client: httpx.AsyncClient, coin: str) -> float:
    """Fetch the current mid price for ``coin`` from ``allMids``."""
    mids = await post_info(client, {"type": "allMids"})
    if coin not in mids:
        raise ValueError(f"Coin {coin!r} not found in allMids")
    return float(mids[coin])


def round_btc_price(price: float) -> str:
    """Round a BTC perp price to a whole-dollar tick, returned as string."""
    return str(int(round(price)))


def confirm(prompt: str) -> bool:
    """Return ``True`` only if the user types exactly ``y`` / ``yes``."""
    answer = input(f"{prompt} (y/n): ").strip().lower()
    return answer in ("y", "yes")


def build_l1_payload(action: dict[str, Any], nonce: int) -> dict[str, Any]:
    """Sign and assemble the full ``/exchange`` body for a non-order L1 action.

    Used for cancels, leverage updates, etc. — anything that goes through
    :func:`sign_l1_action` rather than :func:`sign_order_action`.
    """
    signature = sign_l1_action(
        private_key=AGENT_PRIVATE_KEY,
        action=action,
        nonce=nonce,
        vault_address=None,
        is_mainnet=IS_MAINNET,
    )
    return {
        "action": action,
        "nonce": nonce,
        "signature": signature,
        "vaultAddress": None,
    }


def build_order_payload(action: dict[str, Any], nonce: int) -> dict[str, Any]:
    """Sign and assemble the full ``/exchange`` body for an order action."""
    return sign_order_action(
        private_key=AGENT_PRIVATE_KEY,
        action=action,
        nonce=nonce,
        vault_address=None,
        is_mainnet=IS_MAINNET,
    )


def make_btc_order(
    asset: int,
    is_buy: bool,
    price: str,
    size: float,
    tif: str,
    reduce_only: bool = False,
) -> dict[str, Any]:
    """Build an ``order`` action with a single BTC perp leg."""
    return {
        "type": "order",
        "orders": [
            {
                "a": asset,
                "b": is_buy,
                "p": price,
                "s": str(size),
                "r": reduce_only,
                "t": {"limit": {"tif": tif}},
            }
        ],
        "grouping": "na",
    }


async def submit_and_report(
    client: httpx.AsyncClient,
    label: str,
    payload: dict[str, Any],
) -> Any:
    """Print the request, POST it, print + save the full response."""
    print("\n--- REQUEST ---")
    print(pretty(payload))
    response = await post_exchange(client, payload)
    print("\n--- RESPONSE ---")
    print(pretty(response))
    save_response(label, {"request": payload, "response": response})
    return response


# ---------------------------------------------------------------------------
# Menu actions — REST
# ---------------------------------------------------------------------------


async def action_meta(client: httpx.AsyncClient) -> None:
    section("META — perp universe")
    data = await post_info(client, {"type": "meta"})
    save_response("meta", data)
    print(pretty(data)[:2000])
    print("...")
    universe = data.get("universe", [])
    print(f"\nTotal coins: {len(universe)}")
    print(f"{'Coin':<12}{'szDecimals':>12}{'maxLeverage':>14}")
    for coin in universe[:30]:
        print(
            f"{coin.get('name', '?'):<12}"
            f"{coin.get('szDecimals', '?'):>12}"
            f"{coin.get('maxLeverage', '?'):>14}"
        )
    if len(universe) > 30:
        print(f"... and {len(universe) - 30} more")


async def action_all_mids(client: httpx.AsyncClient) -> None:
    section("ALL MIDS — current mid prices")
    data = await post_info(client, {"type": "allMids"})
    save_response("allMids", data)
    print(f"Total symbols: {len(data)}")
    print("\nFirst 20:")
    for i, (coin, price) in enumerate(list(data.items())[:20]):
        print(f"  {coin:<12} {price}")


async def action_clearinghouse_state(client: httpx.AsyncClient) -> None:
    section("CLEARINGHOUSE STATE — perp account")
    data = await post_info(client, {"type": "clearinghouseState", "user": ADDRESS})
    save_response("clearinghouseState", data)
    print(pretty(data))
    summary = data.get("marginSummary", {})
    print("\nSummary:")
    print(f"  accountValue:     {summary.get('accountValue')}")
    print(f"  totalNtlPos:      {summary.get('totalNtlPos')}")
    print(f"  totalRawUsd:      {summary.get('totalRawUsd')}")
    print(f"  totalMarginUsed:  {summary.get('totalMarginUsed')}")
    print(f"  withdrawable:     {data.get('withdrawable')}")
    positions = data.get("assetPositions", [])
    print(f"\nOpen positions: {len(positions)}")
    for p in positions:
        pos = p.get("position", {})
        print(
            f"  {pos.get('coin', '?'):<8} "
            f"szi={pos.get('szi')} "
            f"entryPx={pos.get('entryPx')} "
            f"unrealizedPnl={pos.get('unrealizedPnl')}"
        )


async def action_spot_state(client: httpx.AsyncClient) -> None:
    section("SPOT CLEARINGHOUSE STATE — spot balances")
    data = await post_info(client, {"type": "spotClearinghouseState", "user": ADDRESS})
    save_response("spotClearinghouseState", data)
    print(pretty(data))
    balances = data.get("balances", [])
    print(f"\nSpot balances: {len(balances)}")
    for b in balances:
        print(
            f"  {b.get('coin', '?'):<10} "
            f"total={b.get('total')} hold={b.get('hold')} entryNtl={b.get('entryNtl')}"
        )


async def action_open_orders(client: httpx.AsyncClient) -> None:
    section("OPEN ORDERS")
    data = await post_info(client, {"type": "openOrders", "user": ADDRESS})
    save_response("openOrders", data)
    print(pretty(data))
    print(f"\nTotal open orders: {len(data)}")
    for o in data:
        print(
            f"  oid={o.get('oid')} {o.get('coin')} "
            f"side={o.get('side')} sz={o.get('sz')} px={o.get('limitPx')} "
            f"ts={o.get('timestamp')}"
        )


async def action_user_fills(client: httpx.AsyncClient) -> None:
    section("USER FILLS — recent")
    data = await post_info(client, {"type": "userFills", "user": ADDRESS})
    save_response("userFills", data)
    print(f"Total fills: {len(data)}")
    print("\nLast 10 fills (full JSON each):\n")
    for fill in data[:10]:
        print(pretty(fill))
        print("-" * 60)


async def action_user_fills_by_time(client: httpx.AsyncClient) -> None:
    section("USER FILLS BY TIME — last hour")
    start_time = now_ms() - 3_600_000
    data = await post_info(
        client,
        {"type": "userFillsByTime", "user": ADDRESS, "startTime": start_time},
    )
    save_response("userFillsByTime", data)
    print(pretty(data))
    print(f"\nFills in last hour: {len(data)}")


async def action_order_status(client: httpx.AsyncClient) -> None:
    section("ORDER STATUS")
    raw = input("Enter oid (integer): ").strip()
    try:
        oid = int(raw)
    except ValueError:
        print(f"Invalid oid: {raw!r}")
        return
    data = await post_info(client, {"type": "orderStatus", "user": ADDRESS, "oid": oid})
    save_response(f"orderStatus_{oid}", data)
    print(pretty(data))


def action_transfer_spot_to_perp() -> None:
    section("TRANSFER SPOT → PERP")
    print("This script does not execute transfers. Use one of:")
    print()
    print("  1. Web: https://app.hyperliquid.xyz")
    print("     → Portfolio → Transfer → Spot to Perp")
    print()
    print("  2. API: POST /exchange with an action of type 'usdClassTransfer'")
    print('     action = {"type": "usdClassTransfer",')
    print('               "amount": "<USDC amount as string>",')
    print('               "toPerp": true,')
    print('               "nonce": <timestamp_ms>}')
    print("     Sign as a user-signed action (HyperliquidTransaction:UsdClassTransfer)")
    print()
    print("After transfer, run menu item 3 to verify the perp balance.")


# ---------------------------------------------------------------------------
# Menu actions — WebSocket
# ---------------------------------------------------------------------------


async def _ws_listen(subscription: dict[str, Any], handler) -> None:
    """Open a websocket, send a subscribe message, and pump messages.

    ``handler(message_count, payload)`` is invoked for each decoded
    payload. The loop exits cleanly on Ctrl+C.
    """
    sub_msg = {"method": "subscribe", "subscription": subscription}
    print(f"Connecting to {WS_URL} ...")
    print(f"Subscribing: {pretty(subscription)}")
    print("Press Ctrl+C to stop.\n")
    count = 0
    try:
        async with websockets.connect(WS_URL) as ws:
            await ws.send(orjson.dumps(sub_msg).decode())
            async for raw in ws:
                count += 1
                try:
                    payload = orjson.loads(raw)
                except orjson.JSONDecodeError:
                    print(f"[#{count}] non-json: {raw!r}")
                    continue
                handler(count, payload)
    except KeyboardInterrupt:
        print(f"\nStopped. Total messages: {count}")
    except Exception as exc:
        print(f"\nWebSocket error after {count} messages: {exc!r}")


async def action_ws_user_fills() -> None:
    section("WS — userFills")

    def handle(n: int, payload: dict[str, Any]) -> None:
        ts = time.strftime("%H:%M:%S")
        channel = payload.get("channel")
        print(f"[{ts}] #{n} channel={channel}")
        print(pretty(payload))
        save_response(f"ws_userFills_{n}", payload)
        print("-" * 60)

    await _ws_listen({"type": "userFills", "user": ADDRESS}, handle)


async def action_ws_all_mids() -> None:
    section("WS — allMids (BTC, ETH, SOL only)")
    watch = ("BTC", "ETH", "SOL")

    def handle(n: int, payload: dict[str, Any]) -> None:
        if payload.get("channel") != "allMids":
            return
        mids = payload.get("data", {}).get("mids", {})
        if not mids:
            return
        ts = time.strftime("%H:%M:%S")
        snippet = "  ".join(f"{c}={mids.get(c, '?')}" for c in watch)
        print(f"[{ts}] #{n}  {snippet}")

    await _ws_listen({"type": "allMids"}, handle)


async def action_ws_trades_btc() -> None:
    section("WS — trades BTC")

    def handle(n: int, payload: dict[str, Any]) -> None:
        if payload.get("channel") != "trades":
            print(f"[#{n}] {payload}")
            return
        trades = payload.get("data", [])
        ts = time.strftime("%H:%M:%S")
        for t in trades:
            print(
                f"[{ts}] #{n} side={t.get('side')} px={t.get('px')} "
                f"sz={t.get('sz')} hash={t.get('hash')}"
            )

    await _ws_listen({"type": "trades", "coin": "BTC"}, handle)


# ---------------------------------------------------------------------------
# Menu actions — trading
# ---------------------------------------------------------------------------


async def _btc_market_order(client: httpx.AsyncClient, is_buy: bool) -> None:
    side = "BUY" if is_buy else "SELL"
    section(f"MARKET {side} BTC ({BTC_TRADE_SIZE} BTC, IOC)")

    asset = await get_asset_index(client, "BTC")
    mid = await get_mid_price(client, "BTC")
    if is_buy:
        slipped = mid * (1 + BTC_SLIPPAGE)
    else:
        slipped = mid * (1 - BTC_SLIPPAGE)
    price = round_btc_price(slipped)

    print(f"asset_index={asset}  mid={mid}  ioc_px={price}  size={BTC_TRADE_SIZE}")
    if not confirm(f"Send IOC {side} {BTC_TRADE_SIZE} BTC @ {price}?"):
        print("Cancelled.")
        return

    action = make_btc_order(asset, is_buy, price, BTC_TRADE_SIZE, "Ioc")
    payload = build_order_payload(action, get_timestamp_ms())
    await submit_and_report(client, f"order_market_{side.lower()}", payload)


async def action_market_buy_btc(client: httpx.AsyncClient) -> None:
    await _btc_market_order(client, is_buy=True)


async def action_market_sell_btc(client: httpx.AsyncClient) -> None:
    await _btc_market_order(client, is_buy=False)


async def _btc_limit_order(client: httpx.AsyncClient, is_buy: bool) -> None:
    side = "BUY" if is_buy else "SELL"
    section(f"LIMIT {side} BTC ({BTC_TRADE_SIZE} BTC, GTC)")

    asset = await get_asset_index(client, "BTC")
    mid = await get_mid_price(client, "BTC")
    print(f"Current BTC mid: {mid}")

    raw = input("Limit price (USD): ").strip()
    try:
        price_f = float(raw)
    except ValueError:
        print(f"Invalid price: {raw!r}")
        return
    price = round_btc_price(price_f)

    print(f"asset_index={asset}  px={price}  size={BTC_TRADE_SIZE}")
    if not confirm(f"Send GTC {side} {BTC_TRADE_SIZE} BTC @ {price}?"):
        print("Cancelled.")
        return

    action = make_btc_order(asset, is_buy, price, BTC_TRADE_SIZE, "Gtc")
    payload = build_order_payload(action, get_timestamp_ms())
    await submit_and_report(client, f"order_limit_{side.lower()}", payload)


async def action_limit_buy_btc(client: httpx.AsyncClient) -> None:
    await _btc_limit_order(client, is_buy=True)


async def action_limit_sell_btc(client: httpx.AsyncClient) -> None:
    await _btc_limit_order(client, is_buy=False)


async def action_cancel_order(client: httpx.AsyncClient) -> None:
    section("CANCEL ORDER")
    asset = await get_asset_index(client, "BTC")
    raw = input("oid to cancel (BTC): ").strip()
    try:
        oid = int(raw)
    except ValueError:
        print(f"Invalid oid: {raw!r}")
        return
    if not confirm(f"Cancel BTC oid={oid}?"):
        print("Cancelled.")
        return

    action = {"type": "cancel", "cancels": [{"a": asset, "o": oid}]}
    payload = build_l1_payload(action, get_timestamp_ms())
    await submit_and_report(client, f"cancel_{oid}", payload)


async def action_cancel_all(client: httpx.AsyncClient) -> None:
    section("CANCEL ALL OPEN ORDERS")
    open_orders = await post_info(client, {"type": "openOrders", "user": ADDRESS})
    if not open_orders:
        print("No open orders.")
        return

    print(f"Found {len(open_orders)} open orders:")
    for o in open_orders:
        print(f"  oid={o.get('oid')} {o.get('coin')} side={o.get('side')} px={o.get('limitPx')} sz={o.get('sz')}")
    if not confirm(f"Cancel all {len(open_orders)} orders?"):
        print("Cancelled.")
        return

    cancels: list[dict[str, Any]] = []
    for o in open_orders:
        coin = o.get("coin")
        if not coin:
            continue
        try:
            asset = await get_asset_index(client, coin)
        except ValueError:
            print(f"  skip oid={o.get('oid')}: unknown coin {coin!r}")
            continue
        cancels.append({"a": asset, "o": int(o["oid"])})

    if not cancels:
        print("Nothing to cancel after filtering.")
        return

    action = {"type": "cancel", "cancels": cancels}
    payload = build_l1_payload(action, get_timestamp_ms())
    await submit_and_report(client, "cancel_all", payload)


async def action_set_leverage_btc(client: httpx.AsyncClient) -> None:
    section("SET LEVERAGE — BTC")
    asset = await get_asset_index(client, "BTC")
    raw = input("New leverage (integer, e.g. 5): ").strip()
    try:
        lev = int(raw)
    except ValueError:
        print(f"Invalid leverage: {raw!r}")
        return
    if lev < 1:
        print("Leverage must be >= 1")
        return

    if not confirm(f"Set BTC cross leverage to {lev}x?"):
        print("Cancelled.")
        return

    action = {
        "type": "updateLeverage",
        "asset": asset,
        "isCross": True,
        "leverage": lev,
    }
    payload = build_l1_payload(action, get_timestamp_ms())
    await submit_and_report(client, f"updateLeverage_btc_{lev}", payload)


async def action_close_position_btc(client: httpx.AsyncClient) -> None:
    section("CLOSE POSITION — BTC (market, reduce-only)")
    state = await post_info(client, {"type": "clearinghouseState", "user": ADDRESS})

    btc_pos = None
    for p in state.get("assetPositions", []):
        pos = p.get("position", {})
        if pos.get("coin") == "BTC":
            btc_pos = pos
            break

    if btc_pos is None or float(btc_pos.get("szi", 0)) == 0:
        print("No BTC position to close.")
        return

    szi = float(btc_pos["szi"])
    is_long = szi > 0
    size = abs(szi)
    is_buy = not is_long  # closing long → sell; closing short → buy

    asset = await get_asset_index(client, "BTC")
    mid = await get_mid_price(client, "BTC")
    if is_buy:
        slipped = mid * (1 + BTC_SLIPPAGE)
    else:
        slipped = mid * (1 - BTC_SLIPPAGE)
    price = round_btc_price(slipped)

    direction = "LONG" if is_long else "SHORT"
    side = "BUY" if is_buy else "SELL"
    print(f"Current BTC position: {direction} szi={szi} entryPx={btc_pos.get('entryPx')}")
    print(f"Closing with IOC {side} size={size} @ {price} (mid={mid})")
    if not confirm(f"Close BTC {direction} ({size} BTC)?"):
        print("Cancelled.")
        return

    action = make_btc_order(asset, is_buy, price, size, "Ioc", reduce_only=True)
    payload = build_order_payload(action, get_timestamp_ms())
    await submit_and_report(client, "close_btc", payload)


def _extract_resting_oid(response: Any) -> int | None:
    """Pull the first ``resting`` oid out of a ``/exchange`` order response.

    Hyperliquid wraps order results in
    ``{"status": "ok", "response": {"type": "order", "data": {"statuses": [...]}}}``
    where each status is one of ``{"resting": {"oid": ...}}``,
    ``{"filled": {...}}`` or ``{"error": "..."}``.
    """
    try:
        statuses = response["response"]["data"]["statuses"]
    except (KeyError, TypeError):
        return None
    for st in statuses:
        if isinstance(st, dict) and "resting" in st:
            try:
                return int(st["resting"].get("oid"))
            except (TypeError, ValueError):
                return None
    return None


async def action_full_test(client: httpx.AsyncClient) -> None:
    """Drive the whole REST + WS round trip in one go.

    Opens a websocket subscription to ``userFills`` + ``orderUpdates`` in
    a background task, then walks through: balance → leverage → market
    buy → position → limit sell → cancel → close → final balance. Every
    step's request/response is recorded, and at the end every WS message
    received during the run is printed and saved alongside the REST
    transcript.
    """
    section("FULL TEST — WS + trading cycle")
    print("⚠️  Full Test will:")
    print("  - Set leverage 5x for BTC")
    print(f"  - Open position BTC {BTC_TRADE_SIZE} (~$70 notional)")
    print("  - Place a limit sell ~$500 above market")
    print("  - Cancel that limit order")
    print("  - Close the position (market, reduce-only)")
    print("  - Estimated cost: ~$0.06 in fees")
    print()
    if not confirm("Proceed?"):
        print("Cancelled.")
        return

    transcript: list[dict[str, Any]] = []
    ws_messages: list[dict[str, Any]] = []

    def record(step: str, payload: Any) -> None:
        transcript.append({"step": step, "ts": time.time(), "payload": payload})

    async def ws_collector() -> None:
        try:
            async with websockets.connect(WS_URL) as ws:
                for sub in (
                    {"type": "userFills", "user": ADDRESS},
                    {"type": "orderUpdates", "user": ADDRESS},
                ):
                    await ws.send(
                        orjson.dumps({"method": "subscribe", "subscription": sub}).decode()
                    )
                async for raw in ws:
                    try:
                        data = orjson.loads(raw)
                    except orjson.JSONDecodeError:
                        continue
                    ws_messages.append({"time": time.time(), "data": data})
                    print(f"\n  📡 WS [{len(ws_messages)}]: {data.get('channel', '?')}")
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001 — explorer tool
            print(f"\n  📡 WS error: {exc!r}")

    ws_task = asyncio.create_task(ws_collector())
    await asyncio.sleep(2)  # give the WS time to connect + subscribe

    print("\n=== FULL TEST START ===")

    try:
        asset = await get_asset_index(client, "BTC")

        # ---- Step 1: balance --------------------------------------------------
        print("\n--- Step 1: Check balance ---")
        state = await post_info(client, {"type": "clearinghouseState", "user": ADDRESS})
        record("balance_initial", state)
        ms = state.get("marginSummary", {})
        print(
            f"  accountValue={ms.get('accountValue')}  "
            f"withdrawable={state.get('withdrawable')}"
        )

        # ---- Step 2: leverage -------------------------------------------------
        print("\n--- Step 2: Set leverage 5x ---")
        lev_action = {
            "type": "updateLeverage",
            "asset": asset,
            "isCross": True,
            "leverage": 5,
        }
        lev_payload = build_l1_payload(lev_action, get_timestamp_ms())
        lev_resp = await post_exchange(client, lev_payload)
        record("set_leverage", {"request": lev_payload, "response": lev_resp})
        print(pretty(lev_resp))
        await asyncio.sleep(1)

        # ---- Step 3: market buy ----------------------------------------------
        print(f"\n--- Step 3: Market Buy BTC {BTC_TRADE_SIZE} (IOC) ---")
        mid = await get_mid_price(client, "BTC")
        buy_px = round_btc_price(mid * (1 + BTC_SLIPPAGE))
        buy_action = make_btc_order(asset, True, buy_px, BTC_TRADE_SIZE, "Ioc")
        buy_payload = build_order_payload(buy_action, get_timestamp_ms())
        buy_resp = await post_exchange(client, buy_payload)
        record("market_buy", {"request": buy_payload, "response": buy_resp})
        print(pretty(buy_resp))
        await asyncio.sleep(2)  # let the WS see the fill

        # ---- Step 4: position -------------------------------------------------
        print("\n--- Step 4: Check position ---")
        state = await post_info(client, {"type": "clearinghouseState", "user": ADDRESS})
        record("position_after_buy", state)
        found = False
        for p in state.get("assetPositions", []):
            pos = p.get("position", {})
            if pos.get("coin") == "BTC":
                print(
                    f"  BTC szi={pos.get('szi')} entryPx={pos.get('entryPx')} "
                    f"unrealizedPnl={pos.get('unrealizedPnl')}"
                )
                found = True
                break
        if not found:
            print("  no BTC position recorded!")

        # ---- Step 5: limit sell far above market -----------------------------
        print("\n--- Step 5: Limit Sell +$500 above market (GTC) ---")
        mid = await get_mid_price(client, "BTC")
        sell_px = round_btc_price(mid + 500)
        sell_action = make_btc_order(asset, False, sell_px, BTC_TRADE_SIZE, "Gtc")
        sell_payload = build_order_payload(sell_action, get_timestamp_ms())
        sell_resp = await post_exchange(client, sell_payload)
        record("limit_sell", {"request": sell_payload, "response": sell_resp})
        print(pretty(sell_resp))
        limit_oid = _extract_resting_oid(sell_resp)
        print(f"  resting oid: {limit_oid}")
        await asyncio.sleep(2)

        # ---- Step 6: open orders ---------------------------------------------
        print("\n--- Step 6: Open orders ---")
        oo = await post_info(client, {"type": "openOrders", "user": ADDRESS})
        record("open_orders", oo)
        print(pretty(oo))

        # ---- Step 7: cancel limit --------------------------------------------
        print("\n--- Step 7: Cancel limit order ---")
        if limit_oid is not None:
            cancel_action = {
                "type": "cancel",
                "cancels": [{"a": asset, "o": limit_oid}],
            }
            cancel_payload = build_l1_payload(cancel_action, get_timestamp_ms())
            cancel_resp = await post_exchange(client, cancel_payload)
            record(
                "cancel_limit",
                {"request": cancel_payload, "response": cancel_resp},
            )
            print(pretty(cancel_resp))
        else:
            print("  no resting oid extracted; skipping cancel")
            record("cancel_limit", {"skipped": True})
        await asyncio.sleep(1)

        # ---- Step 8: close position ------------------------------------------
        print("\n--- Step 8: Close BTC position (market, reduce-only) ---")
        state = await post_info(client, {"type": "clearinghouseState", "user": ADDRESS})
        szi = 0.0
        for p in state.get("assetPositions", []):
            pos = p.get("position", {})
            if pos.get("coin") == "BTC":
                szi = float(pos.get("szi", 0) or 0)
                break
        if szi == 0:
            print("  no BTC position to close")
            record("close_position", {"skipped": True})
        else:
            is_long = szi > 0
            mid = await get_mid_price(client, "BTC")
            close_px_f = mid * (1 - BTC_SLIPPAGE) if is_long else mid * (1 + BTC_SLIPPAGE)
            close_px = round_btc_price(close_px_f)
            close_action = make_btc_order(
                asset,
                is_buy=not is_long,
                price=close_px,
                size=abs(szi),
                tif="Ioc",
                reduce_only=True,
            )
            close_payload = build_order_payload(close_action, get_timestamp_ms())
            close_resp = await post_exchange(client, close_payload)
            record("close_position", {"request": close_payload, "response": close_resp})
            print(pretty(close_resp))
        await asyncio.sleep(2)

        # ---- Step 9: final balance -------------------------------------------
        print("\n--- Step 9: Final balance ---")
        state = await post_info(client, {"type": "clearinghouseState", "user": ADDRESS})
        record("balance_final", state)
        ms = state.get("marginSummary", {})
        print(
            f"  accountValue={ms.get('accountValue')}  "
            f"withdrawable={state.get('withdrawable')}"
        )

    finally:
        ws_task.cancel()
        try:
            await ws_task
        except asyncio.CancelledError:
            pass

    # ---- Dump every WS message --------------------------------------------
    print(f"\n=== WS MESSAGES: {len(ws_messages)} total ===")
    for i, entry in enumerate(ws_messages, start=1):
        print(f"\n--- WS Message {i} ({time.strftime('%H:%M:%S', time.localtime(entry['time']))}) ---")
        print(pretty(entry["data"]))

    # ---- Persist artifact -------------------------------------------------
    artifact = {
        "address": ADDRESS,
        "agent": AGENT_ADDRESS,
        "started_at": transcript[0]["ts"] if transcript else time.time(),
        "finished_at": time.time(),
        "transcript": transcript,
        "ws_messages": ws_messages,
    }
    path = save_response("full_test", artifact)
    print(f"\nSaved transcript + WS log to: {path}")
    print("\n=== FULL TEST DONE ===")


# ---------------------------------------------------------------------------
# Menu loop
# ---------------------------------------------------------------------------

MENU = """
=== Hyperliquid API Explorer ===
Wallet:  {address}
Agent:   {agent}

--- READ ---
 1. Meta — список инструментов
 2. AllMids — текущие цены всех монет
 3. Clearinghouse State — баланс и позиции перп
 4. Spot State — баланс спот
 5. Open Orders
 6. User Fills (последние)
 7. User Fills by Time (за последний час)
 8. Order Status (по oid)

--- WEBSOCKET ---
 9. WS userFills (Ctrl+C чтобы выйти)
10. WS allMids (BTC/ETH/SOL)
11. WS trades BTC

--- TRANSFER ---
12. Spot → Perp (инструкции)

--- TRADING (real orders, mainnet!) ---
13. Market BUY  BTC ({size} BTC, IOC)
14. Market SELL BTC ({size} BTC, IOC)
15. Limit  BUY  BTC (price prompt, GTC)
16. Limit  SELL BTC (price prompt, GTC)
17. Cancel order by oid
18. Cancel ALL open orders
19. Set leverage BTC
20. Close BTC position (market, reduce-only)
21. Full Test — WS + полный торговый цикл

 0. Выход
"""


async def main() -> None:
    print(f"Responses will be saved to: {RESPONSES_DIR}")
    async with httpx.AsyncClient() as client:
        while True:
            print(MENU.format(address=ADDRESS, agent=AGENT_ADDRESS, size=BTC_TRADE_SIZE))
            choice = input("Выбор: ").strip()
            try:
                if choice == "0":
                    print("Bye.")
                    return
                elif choice == "1":
                    await action_meta(client)
                elif choice == "2":
                    await action_all_mids(client)
                elif choice == "3":
                    await action_clearinghouse_state(client)
                elif choice == "4":
                    await action_spot_state(client)
                elif choice == "5":
                    await action_open_orders(client)
                elif choice == "6":
                    await action_user_fills(client)
                elif choice == "7":
                    await action_user_fills_by_time(client)
                elif choice == "8":
                    await action_order_status(client)
                elif choice == "9":
                    await action_ws_user_fills()
                elif choice == "10":
                    await action_ws_all_mids()
                elif choice == "11":
                    await action_ws_trades_btc()
                elif choice == "12":
                    action_transfer_spot_to_perp()
                elif choice == "13":
                    await action_market_buy_btc(client)
                elif choice == "14":
                    await action_market_sell_btc(client)
                elif choice == "15":
                    await action_limit_buy_btc(client)
                elif choice == "16":
                    await action_limit_sell_btc(client)
                elif choice == "17":
                    await action_cancel_order(client)
                elif choice == "18":
                    await action_cancel_all(client)
                elif choice == "19":
                    await action_set_leverage_btc(client)
                elif choice == "20":
                    await action_close_position_btc(client)
                elif choice == "21":
                    await action_full_test(client)
                else:
                    print(f"Unknown choice: {choice!r}")
            except httpx.HTTPStatusError as exc:
                print(f"HTTP error: {exc.response.status_code} {exc.response.text}")
            except httpx.HTTPError as exc:
                print(f"Network error: {exc!r}")
            except Exception as exc:  # noqa: BLE001 — explorer tool, keep running
                print(f"Error: {exc!r}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
