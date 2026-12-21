"""Dynatrace business events (docs/ARCHITECTURE.md §6.5): async, fire-and-forget CloudEvents."""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Set

import httpx

from . import config
from .telemetry import suppressed

log = logging.getLogger("claims.bizevents")

SOURCE = "lakeside-mutual/" + config.SERVICE_NAME
CLAIM_SUBMITTED = "com.lakesidemutual.claim.submitted"
CLAIM_DECIDED = "com.lakesidemutual.claim.decided"


class BizEventSender:
    def __init__(self) -> None:
        self.enabled = config.BIZEVENTS_ENABLED and bool(config.DT_ENV_URL and config.DT_API_TOKEN)
        self.url = config.DT_ENV_URL + "/api/v2/bizevents/ingest"
        self._client: Optional[httpx.AsyncClient] = None
        self._pending: Set[asyncio.Task] = set()
        self._failures = 0

    def describe(self) -> str:
        return "enabled (%s)" % self.url if self.enabled else "disabled"

    def send(self, event_type: str, data: Dict[str, Any]) -> None:
        """Schedule a send; never raises and never blocks the request."""
        if not self.enabled:
            return
        event = {
            "specversion": "1.0",
            "source": SOURCE,
            "type": event_type,
            "id": str(uuid.uuid4()),
            "time": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "data": data,
        }
        try:
            task = asyncio.get_running_loop().create_task(self._post([event]))
        except RuntimeError:
            return
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _post(self, batch) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=5.0)
        try:
            with suppressed():
                resp = await self._client.post(
                    self.url,
                    json=batch,
                    headers={
                        "Authorization": config.dt_auth_header(config.DT_API_TOKEN),
                        "Content-Type": "application/cloudevent-batch+json",
                    },
                )
            if resp.status_code >= 300:
                self._log_failure("HTTP %d: %s" % (resp.status_code, resp.text[:200]))
            else:
                self._failures = 0
        except Exception as exc:  # noqa: BLE001
            self._log_failure(repr(exc))

    def _log_failure(self, reason: str) -> None:
        self._failures += 1
        # Log the first failure and then every 50th to avoid flooding.
        if self._failures == 1 or self._failures % 50 == 0:
            log.warning("bizevent send failed (%d consecutive): %s", self._failures, reason)

    async def close(self) -> None:
        if self._pending:
            await asyncio.wait(list(self._pending), timeout=3)
        if self._client is not None:
            await self._client.aclose()


bizevents = BizEventSender()
