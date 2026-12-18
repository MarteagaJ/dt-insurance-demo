"""Feature-flag client (docs/ARCHITECTURE.md §5.2): background poller with a fail-open cache."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, Optional

import httpx

from . import config
from .telemetry import suppressed

log = logging.getLogger("claims.flags")


class FlagClient:
    def __init__(self, base_url: str, interval: float) -> None:
        self.base_url = base_url.rstrip("/")
        self.interval = max(interval, 0.5)
        self._flags: Dict[str, Dict[str, Any]] = {}
        self._task: Optional[asyncio.Task] = None
        self._reachable: Optional[bool] = None

    # -- public API ---------------------------------------------------------------------------
    def get(self, key: str) -> Optional[Dict[str, Any]]:
        """Return the flag dict if it is enabled, else None (fail open)."""
        flag = self._flags.get(key)
        if flag and flag.get("enabled"):
            return flag
        return None

    def param(self, key: str, name: str, default: float) -> float:
        flag = self.get(key) or {}
        try:
            return float((flag.get("params") or {}).get(name, default))
        except (TypeError, ValueError):
            return default

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._flags)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    # -- internals ----------------------------------------------------------------------------
    async def _run(self) -> None:
        async with httpx.AsyncClient(timeout=3.0) as client:
            while True:
                await self.poll_once(client)
                await asyncio.sleep(self.interval)

    async def poll_once(self, client: httpx.AsyncClient) -> None:
        try:
            with suppressed():
                resp = await client.get(self.base_url + "/api/flags")
            resp.raise_for_status()
            body = resp.json()
            items = body.get("flags", []) if isinstance(body, dict) else body
            new_flags = {f["key"]: f for f in items if isinstance(f, dict) and "key" in f}
            if self._reachable is not True:
                log.info("feature flag service reachable at %s (%d flags)", self.base_url, len(new_flags))
            self._reachable = True
        except Exception as exc:  # noqa: BLE001 - fail open on any error
            if self._reachable is not False:
                log.warning("feature flag service unreachable (%s); treating all flags as disabled", exc)
            self._reachable = False
            new_flags = {}
        self._apply(new_flags)

    def _apply(self, new_flags: Dict[str, Dict[str, Any]]) -> None:
        for key in set(self._flags) | set(new_flags):
            old, new = self._flags.get(key) or {}, new_flags.get(key) or {}
            old_state = (bool(old.get("enabled")), old.get("params") or {})
            new_state = (bool(new.get("enabled")), new.get("params") or {})
            enabled_changed = old_state[0] != new_state[0]
            params_changed = new_state[0] and old_state[1] != new_state[1]
            if enabled_changed or params_changed:
                log.info(
                    "feature flag %s changed: enabled=%s params=%s",
                    key,
                    json.dumps(new_state[0]),
                    json.dumps(new_state[1], sort_keys=True),
                    extra={"feature_flag.key": key, "feature_flag.enabled": new_state[0]},
                )
        self._flags = new_flags


flags = FlagClient(config.FLAG_SERVICE_URL, config.FLAG_POLL_INTERVAL_SECONDS)
