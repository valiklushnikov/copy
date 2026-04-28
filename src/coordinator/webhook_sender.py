"""Per-box webhook fan-out with event batching.

Boxes (B2B customers) subscribe to coordinator events by registering a
webhook URL and an API token. The coordinator buffers events in memory
and flushes them every ``flush_interval`` seconds — one POST per box
per flush, containing every event that piled up for that box since
the last tick.

Event types currently emitted:

* ``trade`` — a follower's copy order filled.
* ``error`` — a follower's copy order failed.
* ``key_expiring`` — a follower's agent key is about to expire.
* ``subscription_expiring`` — a follower's subscription is close to its
  end.

Delivery is best-effort: a failed POST is logged, not retried. Boxes
are expected to reconcile via the pull-based sync endpoint if they
miss events.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import orjson
import structlog

log = structlog.get_logger(__name__)

DEFAULT_FLUSH_INTERVAL = 5  # seconds
HTTP_TIMEOUT_S = 10


@dataclass
class WebhookEvent:
    """A single event queued for delivery to one box."""

    box_id: int
    event_type: str  # "trade" | "error" | "key_expiring" | "subscription_expiring"
    data: dict[str, Any] = field(default_factory=dict)


class WebhookSender:
    """Buffers events per box and POSTs them as batches on an interval."""

    def __init__(self, flush_interval: int = DEFAULT_FLUSH_INTERVAL) -> None:
        self.flush_interval = flush_interval
        self._buffers: dict[int, list[WebhookEvent]] = {}
        self._box_configs: dict[int, dict[str, str]] = {}
        self.running = False
        self._http_client: httpx.AsyncClient | None = None

    # ------------------------------------------------------------------
    # Box registration
    # ------------------------------------------------------------------

    def register_box(self, box_id: int, url: str | None, token: str) -> None:
        """Register a box for webhook delivery.

        Does nothing if ``url`` is falsy — boxes without a configured
        webhook silently drop events.
        """
        if not url:
            return
        self._box_configs[box_id] = {"url": url, "token": token}

    def unregister_box(self, box_id: int) -> None:
        """Stop delivering events to ``box_id`` and drop any buffered ones."""
        self._box_configs.pop(box_id, None)
        self._buffers.pop(box_id, None)

    # ------------------------------------------------------------------
    # Producer API (non-blocking)
    # ------------------------------------------------------------------

    def push_event(self, event: WebhookEvent) -> None:
        """Append ``event`` to its box's buffer (no-op if unregistered)."""
        if event.box_id not in self._box_configs:
            return
        self._buffers.setdefault(event.box_id, []).append(event)

    def push_trade(
        self,
        box_id: int,
        terminal_id: int,
        coin: str,
        direction: str,
        size: str,
        price: str,
        master_price: str,
        status: str,
        slippage_bps: float | None = None,
        error_code: str | None = None,
    ) -> None:
        """Convenience wrapper for trade / error events."""
        self.push_event(
            WebhookEvent(
                box_id=box_id,
                event_type="trade" if status == "filled" else "error",
                data={
                    "terminal_id": terminal_id,
                    "coin": coin,
                    "direction": direction,
                    "size": size,
                    "price": price,
                    "master_price": master_price,
                    "status": status,
                    "slippage_bps": slippage_bps,
                    "error_code": error_code,
                },
            )
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Run the flush loop until :meth:`stop` is called."""
        self.running = True
        self._http_client = httpx.AsyncClient(timeout=HTTP_TIMEOUT_S)
        log.info("webhook_sender_starting", interval=self.flush_interval)

        while self.running:
            try:
                await asyncio.sleep(self.flush_interval)
                if self.running:
                    await self.flush_all()
            except Exception as exc:  # noqa: BLE001 — keep the loop alive
                log.error("webhook_flush_error", error=str(exc))

    async def stop(self) -> None:
        """Stop the loop and drain any buffered events."""
        self.running = False
        await self.flush_all()
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    # ------------------------------------------------------------------
    # Flush
    # ------------------------------------------------------------------

    async def flush_all(self) -> None:
        """POST every box's buffered events in parallel."""
        if not self._buffers:
            return

        # Snapshot and clear so producers can keep enqueueing during the flush.
        to_send = self._buffers
        self._buffers = {}

        tasks = [
            self._send_to_box(box_id, events)
            for box_id, events in to_send.items()
            if events and box_id in self._box_configs
        ]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _send_to_box(
        self, box_id: int, events: list[WebhookEvent]
    ) -> None:
        """POST a single batch to one box."""
        config = self._box_configs.get(box_id)
        if config is None or self._http_client is None:
            return

        payload = orjson.dumps(
            {
                "events": [
                    {"type": e.event_type, "data": e.data} for e in events
                ],
                "timestamp": int(time.time()),
                "count": len(events),
            }
        )

        try:
            response = await self._http_client.post(
                config["url"],
                content=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {config['token']}",
                },
            )
            log.info(
                "webhook_sent",
                box_id=box_id,
                events=len(events),
                status=response.status_code,
            )
        except Exception as exc:  # noqa: BLE001 — best-effort delivery
            log.error(
                "webhook_send_error",
                box_id=box_id,
                events=len(events),
                error=str(exc),
            )
