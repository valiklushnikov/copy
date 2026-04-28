"""AsterDex exchange adapter — V3 Binance-compatible Futures REST API.

Authentication uses EIP-712 with the ``AsterSignTransaction`` domain
(chainId=1666).  Every authenticated request includes ``user`` (wallet),
``signer`` (agent address), ``nonce`` (microsecond timestamp) and an
EIP-712 signature over the URL-encoded parameter string.

Public read endpoints (exchange info, server time) require no auth.

Authenticated endpoints (account state, orders, fills) require the
client to be initialised with ``signer`` and ``private_key``.

Write endpoints (``place_order``, ``cancel_order``, ``update_leverage``)
expect a plain dict of AsterDex REST parameters plus credentials.
Use the class-method helpers ``build_order_payload``,
``build_cancel_payload`` and ``build_leverage_payload`` inside the
executor to construct those dicts before calling the client.

Response normalization
----------------------
All read methods return data in the same shapes the rest of the system
expects from Hyperliquid so that BalancePoller, ResultConsumer, and the
front-end need no platform-specific branches:

* ``get_clearinghouse_state`` → ``{marginSummary, assetPositions, withdrawable}``
* ``get_open_orders`` / ``get_frontend_open_orders`` → list of HL-style order dicts
* ``get_user_fills_by_time`` → list of HL-style fill dicts
* ``get_meta`` → ``{universe: [{name, szDecimals, maxLeverage, symbol}]}``

Write responses are normalized to ``{"status": "ok", "response": {...}}``
matching the HL ``/exchange`` envelope so the executor's
``_parse_response`` can handle them unchanged.
"""

from __future__ import annotations

import threading
import time
import urllib.parse
from decimal import Decimal
from typing import Any

import httpx
import structlog
from eth_account import Account

from src.common.exchange.base import ExchangeClient

log = structlog.get_logger(__name__)

DEFAULT_BASE_URL = "https://fapi.asterdex.com"
DEFAULT_TIMEOUT = 10.0

_DOMAIN: dict[str, Any] = {
    "name": "AsterSignTransaction",
    "version": "1",
    "chainId": 1666,
    "verifyingContract": "0x0000000000000000000000000000000000000000",
}

_MESSAGE_TYPES: dict[str, Any] = {
    "Message": [{"name": "msg", "type": "string"}],
}


# ---------------------------------------------------------------------------
# Thread-safe microsecond nonce (matches AsterDex Python SDK example)
# ---------------------------------------------------------------------------

class _NonceGen:
    def __init__(self) -> None:
        self._sec = 0
        self._cnt = 0
        self._lock = threading.Lock()

    def next(self) -> int:
        with self._lock:
            now = int(time.time())
            if now == self._sec:
                self._cnt += 1
            else:
                self._sec = now
                self._cnt = 0
            return now * 1_000_000 + self._cnt


# ---------------------------------------------------------------------------
# EIP-712 signing
# ---------------------------------------------------------------------------

def _sign(params: dict[str, Any], private_key: str) -> str:
    """URL-encode *params*, EIP-712-sign the result, return hex signature."""
    signed = Account.sign_typed_data(
        private_key=private_key,
        domain_data=_DOMAIN,
        message_types=_MESSAGE_TYPES,
        message_data={"msg": urllib.parse.urlencode(params)},
    )
    return signed.signature.hex()


# ---------------------------------------------------------------------------
# Mapping helpers
# ---------------------------------------------------------------------------

def _coin_from_symbol(symbol: str) -> str:
    """Strip quote suffix: ``BTCUSDT`` → ``BTC``."""
    for suffix in ("USDT", "BUSD", "USD"):
        if symbol.endswith(suffix):
            return symbol[: -len(suffix)]
    return symbol


def _symbol_from_coin(coin: str) -> str:
    """Reverse: ``BTC`` → ``BTCUSDT``."""
    return f"{coin}USDT"


def _aster_side(hl_side: str) -> str:
    """HL ``"B"`` / ``"A"`` → AsterDex ``"BUY"`` / ``"SELL"``."""
    return "BUY" if hl_side == "B" else "SELL"


def _hl_side(aster_side: str) -> str:
    return "B" if aster_side == "BUY" else "A"


_TIF_MAP = {"Gtc": "GTC", "Ioc": "IOC", "Fok": "FOK", "Alo": "GTX"}


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class AsterDexExchangeClient(ExchangeClient):
    """ExchangeClient adapter for AsterDex V3 REST API."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        signer: str = "",
        private_key: str = "",
        user: str = "",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.signer = signer
        self.private_key = private_key
        self.user = user  # wallet address — overridden per-call when address is passed
        self._nonce = _NonceGen()
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=DEFAULT_TIMEOUT,
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=10),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "TradeCopyBot/1.0",
            },
        )

    # ------------------------------------------------------------------
    # Low-level HTTP helpers
    # ------------------------------------------------------------------

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        resp = await self._http.get(path, params=params or {})
        self._check(resp, path)
        return resp.json()

    async def _get_signed(self, path: str, params: dict[str, Any], user: str = "") -> Any:
        p = dict(params)
        p["nonce"] = str(self._nonce.next())
        p["user"] = user or self.user
        p["signer"] = self.signer
        p["signature"] = _sign(p, self.private_key)
        resp = await self._http.get(path, params=p)
        self._check(resp, path)
        return resp.json()

    async def _post_signed(self, path: str, params: dict[str, Any], user: str = "") -> Any:
        p = dict(params)
        p["nonce"] = str(self._nonce.next())
        p["user"] = user or self.user
        p["signer"] = self.signer
        p["signature"] = _sign(p, self.private_key)
        resp = await self._http.post(path, data=p)
        self._check(resp, path)
        return resp.json()

    async def _delete_signed(self, path: str, params: dict[str, Any], user: str = "") -> Any:
        p = dict(params)
        p["nonce"] = str(self._nonce.next())
        p["user"] = user or self.user
        p["signer"] = self.signer
        p["signature"] = _sign(p, self.private_key)
        resp = await self._http.request("DELETE", path, params=p)
        self._check(resp, path)
        return resp.json()

    @staticmethod
    def _check(resp: httpx.Response, path: str) -> None:
        if resp.is_error:
            try:
                body = resp.json()
            except Exception:
                body = resp.text
            log.error("asterdex_http_error", path=path, status=resp.status_code, body=body)
            resp.raise_for_status()
        # Binance-style API errors arrive as HTTP 200 with {"code": <negative int>}
        try:
            body = resp.json()
            if isinstance(body, dict) and isinstance(body.get("code"), int) and body["code"] < 0:
                log.error("asterdex_api_error", path=path, code=body["code"], msg=body.get("msg"))
                raise RuntimeError(f"AsterDex API error {body['code']}: {body.get('msg')}")
        except RuntimeError:
            raise
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Response normalization
    # ------------------------------------------------------------------

    @staticmethod
    def _norm_position(p: dict[str, Any]) -> dict[str, Any] | None:
        """AsterDex position → HL assetPositions entry (None for flat positions)."""
        try:
            amt = Decimal(str(p.get("positionAmt", "0")))
        except Exception:
            return None
        if amt == 0:
            return None

        symbol = p.get("symbol", "")
        coin = _coin_from_symbol(symbol)
        try:
            lev_val = int(p.get("leverage", "1"))
        except (TypeError, ValueError):
            lev_val = 1
        margin_type = str(p.get("marginType", "cross")).lower()

        return {
            "position": {
                "coin": coin,
                "szi": str(amt),
                "entryPx": str(p.get("entryPrice", "0")),
                "unrealizedPnl": str(p.get("unRealizedProfit", "0")),
                "leverage": {
                    "type": "cross" if margin_type == "cross" else "isolated",
                    "value": lev_val,
                },
                "liquidationPx": str(p.get("liquidationPrice", "0")),
                "positionSide": p.get("positionSide", "BOTH"),
                "marginType": margin_type,
            }
        }

    @staticmethod
    def _norm_order(o: dict[str, Any]) -> dict[str, Any]:
        """AsterDex order → HL open-order dict."""
        symbol = o.get("symbol", "")
        order_type = str(o.get("type", "LIMIT"))
        stop_price = str(o.get("stopPrice", "0"))
        is_trigger = order_type in {
            "STOP", "STOP_MARKET", "TAKE_PROFIT",
            "TAKE_PROFIT_MARKET", "TRAILING_STOP_MARKET",
        }
        tpsl: str | None = None
        if order_type in ("TAKE_PROFIT", "TAKE_PROFIT_MARKET"):
            tpsl = "tp"
        elif order_type in ("STOP", "STOP_MARKET"):
            tpsl = "sl"

        return {
            "oid": o.get("orderId"),
            "coin": _coin_from_symbol(symbol),
            "symbol": symbol,
            "px": str(o.get("price", "0")),
            "sz": str(o.get("origQty", "0")),
            "side": _hl_side(str(o.get("side", "BUY"))),
            "isTrigger": is_trigger,
            "triggerPx": stop_price if is_trigger else None,
            "reduceOnly": bool(o.get("reduceOnly", False)),
            "orderType": order_type,
            "tpsl": tpsl,
            "status": o.get("status"),
            "timeInForce": o.get("timeInForce"),
        }

    @staticmethod
    def _norm_fill(f: dict[str, Any]) -> dict[str, Any]:
        """AsterDex userTrade → HL fill dict."""
        symbol = f.get("symbol", "")
        return {
            "coin": _coin_from_symbol(symbol),
            "symbol": symbol,
            "side": _hl_side(str(f.get("side", "BUY"))),
            "px": str(f.get("price", "0")),
            "sz": str(f.get("qty", "0")),
            "closedPnl": str(f.get("realizedPnl", "0")),
            "fee": str(f.get("commission", "0")),
            "feeToken": f.get("commissionAsset", "USDT"),
            "time": f.get("time"),
            "oid": f.get("orderId"),
            "tid": f.get("id"),
            "positionSide": f.get("positionSide", "BOTH"),
            "maker": f.get("maker", False),
        }

    # ------------------------------------------------------------------
    # Info / read-only
    # ------------------------------------------------------------------

    async def get_clearinghouse_state(self, address: str) -> dict[str, Any]:
        """Account margin summary + open positions.

        Uses ``GET /fapi/v3/account`` (USER_DATA).
        ``address`` is the wallet (user) address; ``self.signer`` and
        ``self.private_key`` provide the agent credentials.
        """
        raw = await self._get_signed("/fapi/v3/account", {}, user=address)

        log.debug(
            "asterdex_account_raw",
            totalMarginBalance=raw.get("totalMarginBalance") if isinstance(raw, dict) else None,
            totalWalletBalance=raw.get("totalWalletBalance") if isinstance(raw, dict) else None,
            availableBalance=raw.get("availableBalance") if isinstance(raw, dict) else None,
        )

        account_value = raw.get("totalMarginBalance") or raw.get("totalWalletBalance") or "0"
        total_margin_used = raw.get("totalInitialMargin", "0")
        available = raw.get("availableBalance", "0")
        unrealized = raw.get("totalUnrealizedProfit", "0")

        asset_positions = []
        for p in raw.get("positions", []):
            norm = self._norm_position(p)
            if norm is not None:
                asset_positions.append(norm)

        return {
            "marginSummary": {
                "accountValue": account_value,
                "totalMarginUsed": total_margin_used,
                "totalRawUsd": available,
                "totalUnrealizedPnl": unrealized,
            },
            "crossMarginSummary": {
                "accountValue": account_value,
                "totalMarginUsed": total_margin_used,
            },
            "withdrawable": available,
            "assetPositions": asset_positions,
        }

    async def get_open_orders(self, address: str) -> list[dict[str, Any]]:
        """All open orders — ``GET /fapi/v3/openOrders`` (USER_DATA)."""
        raw = await self._get_signed("/fapi/v3/openOrders", {}, user=address)
        return [self._norm_order(o) for o in (raw if isinstance(raw, list) else [])]

    async def get_frontend_open_orders(self, address: str) -> list[dict[str, Any]]:
        """Same as ``get_open_orders`` — AsterDex has no separate frontend endpoint."""
        return await self.get_open_orders(address)

    async def get_user_fills_by_time(
        self, address: str, start_time_ms: int
    ) -> list[dict[str, Any]]:
        """Fills since ``start_time_ms``.

        AsterDex ``GET /fapi/v3/userTrades`` requires a ``symbol``, so we
        fetch positions first to determine active symbols, then query each.
        Falls back to ``GET /fapi/v3/income`` (REALIZED_PNL) when no
        positions are open so we never return an empty list due to missing
        symbol.
        """
        # Determine which symbols to query from open positions
        try:
            state = await self.get_clearinghouse_state(address)
            active_symbols: list[str] = [
                _symbol_from_coin(p["position"]["coin"])
                for p in state.get("assetPositions", [])
            ]
        except Exception:
            active_symbols = []

        fills: list[dict[str, Any]] = []

        if active_symbols:
            for symbol in active_symbols:
                try:
                    raw = await self._get_signed(
                        "/fapi/v3/userTrades",
                        {"symbol": symbol, "startTime": start_time_ms, "limit": 1000},
                        user=address,
                    )
                    fills.extend(
                        self._norm_fill(f)
                        for f in (raw if isinstance(raw, list) else [])
                    )
                except Exception as exc:
                    log.warning(
                        "asterdex_fills_error",
                        symbol=symbol,
                        error=str(exc),
                    )
        else:
            # No positions — use income history (no symbol required)
            try:
                raw = await self._get_signed(
                    "/fapi/v3/income",
                    {"startTime": start_time_ms, "limit": 1000},
                    user=address,
                )
                for item in (raw if isinstance(raw, list) else []):
                    if item.get("incomeType") not in ("REALIZED_PNL", "COMMISSION"):
                        continue
                    symbol = item.get("symbol", "")
                    fills.append({
                        "coin": _coin_from_symbol(symbol),
                        "symbol": symbol,
                        "closedPnl": str(item.get("income", "0")),
                        "time": item.get("time"),
                        "tid": item.get("tradeId"),
                        "incomeType": item.get("incomeType"),
                    })
            except Exception as exc:
                log.warning("asterdex_income_error", error=str(exc))

        return fills

    async def get_meta(self) -> dict[str, Any]:
        """Exchange instrument universe — ``GET /fapi/v3/exchangeInfo`` (public).

        Returns ``{universe: [{name, szDecimals, maxLeverage, symbol, pricePrecision}]}``
        matching the HL meta shape used by cache_sync and task_generator.
        """
        raw = await self._get("/fapi/v3/exchangeInfo")
        universe = []
        for sym in raw.get("symbols", []):
            if sym.get("contractType") != "PERPETUAL":
                continue
            if sym.get("status") != "TRADING":
                continue
            coin = _coin_from_symbol(sym["symbol"])
            qty_precision = sym.get("quantityPrecision", 3)
            max_lev = 125
            for f in sym.get("filters", []):
                if f.get("filterType") == "MAX_LEVERAGE":
                    try:
                        max_lev = int(f["maxLeverage"])
                    except (TypeError, ValueError):
                        pass
            universe.append({
                "name": coin,
                "szDecimals": qty_precision,
                "maxLeverage": max_lev,
                "symbol": sym["symbol"],
                "pricePrecision": sym.get("pricePrecision", 2),
            })
        return {"universe": universe}

    # ------------------------------------------------------------------
    # Write endpoints
    # ------------------------------------------------------------------

    async def place_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Place an order on AsterDex.

        ``payload`` must be built with :meth:`build_order_payload`.
        Credentials (``user``, ``signer``, ``private_key``) are overridden
        by the instance's stored values; ``user`` can also be passed in
        payload as ``_user``.
        """
        p = dict(payload)
        user = p.pop("_user", self.user)
        raw = await self._post_signed("/fapi/v3/order", p, user=user)
        return self._norm_order_response(raw)

    async def cancel_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Cancel an order.

        ``payload`` must be built with :meth:`build_cancel_payload`.
        Required fields: ``symbol``, ``orderId`` (or ``origClientOrderId``).
        """
        p = dict(payload)
        user = p.pop("_user", self.user)
        raw = await self._delete_signed("/fapi/v3/order", p, user=user)
        return self._norm_cancel_response(raw)

    async def update_leverage(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Change initial leverage for a symbol.

        ``payload`` must be built with :meth:`build_leverage_payload`.
        Required fields: ``symbol``, ``leverage``.
        """
        p = dict(payload)
        user = p.pop("_user", self.user)
        raw = await self._post_signed("/fapi/v3/leverage", p, user=user)
        # {"leverage": 21, "maxNotionalValue": "1000000", "symbol": "BTCUSDT"}
        return {
            "status": "ok",
            "leverage": raw.get("leverage"),
            "symbol": raw.get("symbol"),
        }

    # ------------------------------------------------------------------
    # Payload builders (called from executor instead of sign_order_action)
    # ------------------------------------------------------------------

    @staticmethod
    def build_order_payload(
        *,
        user: str,
        coin: str,
        side: str,                # "B" or "A"
        size: str,
        price: str,
        order_type: str = "LIMIT",  # LIMIT | MARKET | STOP | STOP_MARKET |
                                    # TAKE_PROFIT | TAKE_PROFIT_MARKET
        time_in_force: str = "GTC",
        reduce_only: bool = False,
        stop_price: str | None = None,
        position_side: str = "BOTH",
        close_position: bool = False,
    ) -> dict[str, Any]:
        """Build an AsterDex order payload dict ready for ``place_order``.

        The ``_user`` key is picked up by ``place_order`` and stripped
        before signing so it never reaches the exchange.
        """
        params: dict[str, Any] = {
            "_user": user,
            "symbol": _symbol_from_coin(coin),
            "side": _aster_side(side),
            "type": order_type,
            "quantity": size,
            "reduceOnly": "true" if reduce_only else "false",
            "positionSide": position_side,
        }
        if order_type == "LIMIT":
            params["price"] = price
            params["timeInForce"] = time_in_force
        if stop_price is not None:
            params["stopPrice"] = stop_price
        if close_position:
            params["closePosition"] = "true"
        return params

    @staticmethod
    def build_cancel_payload(
        *,
        user: str,
        coin: str,
        order_id: int,
    ) -> dict[str, Any]:
        """Build a cancel payload for ``cancel_order``."""
        return {
            "_user": user,
            "symbol": _symbol_from_coin(coin),
            "orderId": order_id,
        }

    @staticmethod
    def build_leverage_payload(
        *,
        user: str,
        coin: str,
        leverage: int,
    ) -> dict[str, Any]:
        """Build a leverage update payload for ``update_leverage``."""
        return {
            "_user": user,
            "symbol": _symbol_from_coin(coin),
            "leverage": leverage,
        }

    # ------------------------------------------------------------------
    # HL-format response normalization for write endpoints
    # ------------------------------------------------------------------

    @staticmethod
    def _norm_order_response(raw: dict[str, Any]) -> dict[str, Any]:
        """Convert AsterDex order response to HL ``/exchange`` envelope."""
        status_raw = raw.get("status", "NEW")
        oid = raw.get("orderId")
        executed_qty = str(raw.get("executedQty", "0"))
        avg_price = str(raw.get("avgPrice", "0"))

        if status_raw == "FILLED":
            return {
                "status": "ok",
                "response": {
                    "type": "order",
                    "data": {
                        "statuses": [
                            {"filled": {"totalSz": executed_qty, "avgPx": avg_price, "oid": oid}}
                        ]
                    },
                },
            }

        if status_raw in ("NEW", "PARTIALLY_FILLED"):
            return {
                "status": "ok",
                "response": {
                    "type": "order",
                    "data": {"statuses": [{"resting": {"oid": oid}}]},
                },
            }

        # Trigger orders accepted but awaiting activation
        if status_raw in ("NEW",) and raw.get("type") in (
            "STOP", "STOP_MARKET", "TAKE_PROFIT", "TAKE_PROFIT_MARKET",
        ):
            return {
                "status": "ok",
                "response": {
                    "type": "order",
                    "data": {"statuses": ["waitingForTrigger"]},
                },
            }

        return {
            "status": "err",
            "response": {"error": f"unexpected order status: {status_raw}", "raw": raw},
        }

    @staticmethod
    def _norm_cancel_response(raw: dict[str, Any]) -> dict[str, Any]:
        status_raw = raw.get("status", "")
        if status_raw == "CANCELED":
            return {"status": "ok"}
        return {
            "status": "err",
            "response": {"error": f"cancel status: {status_raw}", "raw": raw},
        }

    # ------------------------------------------------------------------
    # Additional public helpers
    # ------------------------------------------------------------------

    async def get_account_balance(self, address: str) -> list[dict[str, Any]]:
        """``GET /fapi/v3/balance`` — per-asset wallet balances (USER_DATA)."""
        raw = await self._get_signed("/fapi/v3/balance", {}, user=address)
        return raw if isinstance(raw, list) else []

    async def get_position_info(self, address: str, symbol: str | None = None) -> list[dict[str, Any]]:
        """``GET /fapi/v3/positionRisk`` — detailed position data (USER_DATA)."""
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = symbol
        raw = await self._get_signed("/fapi/v3/positionRisk", params, user=address)
        return raw if isinstance(raw, list) else []

    async def get_income_history(
        self,
        address: str,
        income_type: str | None = None,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """``GET /fapi/v3/income`` — income/PnL history (USER_DATA)."""
        params: dict[str, Any] = {"limit": limit}
        if income_type:
            params["incomeType"] = income_type
        if start_time_ms is not None:
            params["startTime"] = start_time_ms
        if end_time_ms is not None:
            params["endTime"] = end_time_ms
        raw = await self._get_signed("/fapi/v3/income", params, user=address)
        return raw if isinstance(raw, list) else []

    async def get_order(self, address: str, symbol: str, order_id: int) -> dict[str, Any]:
        """``GET /fapi/v3/order`` — query a single order (USER_DATA)."""
        raw = await self._get_signed(
            "/fapi/v3/order",
            {"symbol": symbol, "orderId": order_id},
            user=address,
        )
        return self._norm_order(raw)

    async def cancel_all_orders(self, address: str, symbol: str) -> dict[str, Any]:
        """``DELETE /fapi/v3/allOpenOrders`` — cancel all orders for symbol (TRADE)."""
        raw = await self._delete_signed(
            "/fapi/v3/allOpenOrders",
            {"symbol": symbol},
            user=address,
        )
        return {"status": "ok", "raw": raw}

    async def get_server_time(self) -> int:
        """``GET /fapi/v3/time`` — server time in milliseconds (public)."""
        raw = await self._get("/fapi/v3/time")
        return int(raw.get("serverTime", 0))

    async def change_margin_type(
        self, address: str, symbol: str, margin_type: str
    ) -> dict[str, Any]:
        """``POST /fapi/v3/marginType`` — ISOLATED or CROSSED (TRADE)."""
        p = {"symbol": symbol, "marginType": margin_type.upper()}
        raw = await self._post_signed("/fapi/v3/marginType", p, user=address)
        return {"status": "ok", "raw": raw}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def close(self) -> None:
        await self._http.aclose()
