"""Joystick WebSocket gateway client (Rails ActionCable, `actioncable-v1-json`).

Subscribes with `event_version: v2` and hands each v2 envelope to `on_event`.
Reconnects forever with backoff, treats silence as a dead connection, and on an
auth failure (close code 4401 / "unauthorized") refreshes the token once before
retrying; repeated auth failures stop the client with state "auth_failed".
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Any, Awaitable, Callable, Dict, Optional

import aiohttp

from .api import AuthError, Installation

log = logging.getLogger("red.joystickroles.gateway")

GATEWAY_URL = "wss://api.joystick.tv/cable"
SUBPROTOCOL = "actioncable-v1-json"
SUBSCRIBE_IDENTIFIER = json.dumps({"channel": "GatewayChannel", "event_version": "v2"}, separators=(",", ":"))
UNAUTHORIZED_CLOSE_CODE = 4401
MAX_CONSECUTIVE_AUTH_FAILURES = 3


class Unauthorized(Exception):
    pass


class GatewayClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        installation: Installation,
        on_event: Callable[[Dict[str, Any]], Awaitable[None]],
        *,
        url: str = GATEWAY_URL,
        on_state: Optional[Callable[[str], None]] = None,
        stale_after: float = 30.0,
        max_backoff: float = 60.0,
    ):
        self._session = session
        self._installation = installation
        self._on_event = on_event
        self._on_state = on_state
        self._url = url
        self._stale_after = stale_after
        self._max_backoff = max_backoff
        self._stopping = False
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._queue: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue(maxsize=1000)
        self._last_token: Optional[str] = None
        self._confirmed = False
        self.state = "idle"

    # ------------------------------------------------------------------ public

    async def run(self) -> None:
        """Run until stop() is called, the task is cancelled, or auth is unrecoverable."""
        worker = asyncio.create_task(self._worker())
        backoff = 1.0
        auth_failures = 0
        try:
            while not self._stopping:
                self._confirmed = False
                try:
                    await self._connect_once()
                except Unauthorized:
                    auth_failures += 1
                    self._set_state("unauthorized")
                    if auth_failures >= MAX_CONSECUTIVE_AUTH_FAILURES:
                        log.error("Gateway rejected the token %d times in a row; giving up", auth_failures)
                        self._set_state("auth_failed")
                        return
                    try:
                        await self._installation.refresh(stale_token=self._last_token)
                    except AuthError:
                        log.error("Token refresh was rejected; the streamer must re-authorise")
                        self._set_state("auth_failed")
                        return
                    except Exception as exc:
                        log.warning("Token refresh failed (will retry): %s", exc)
                    await asyncio.sleep(1.0)
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning("Gateway connection lost: %r", exc)

                if self._confirmed:
                    auth_failures = 0
                    backoff = 1.0
                if self._stopping:
                    break
                self._set_state("disconnected")
                await asyncio.sleep(backoff + random.uniform(0, backoff / 2))
                backoff = min(backoff * 2, self._max_backoff)
        finally:
            worker.cancel()
            self._set_state("stopped" if self.state != "auth_failed" else "auth_failed")

    async def stop(self) -> None:
        self._stopping = True
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()

    # ------------------------------------------------------------------ internals

    def _set_state(self, state: str) -> None:
        self.state = state
        if self._on_state:
            try:
                self._on_state(state)
            except Exception:
                log.exception("on_state callback failed")

    async def _connect_once(self) -> None:
        token = await self._installation.access_token()
        self._last_token = token
        self._set_state("connecting")
        try:
            ws = await self._session.ws_connect(
                f"{self._url}?token={token}",
                protocols=(SUBPROTOCOL,),
                heartbeat=None,
            )
        except aiohttp.WSServerHandshakeError as exc:
            if exc.status in (401, 403):
                raise Unauthorized() from exc
            raise
        self._ws = ws
        try:
            await ws.send_json({"command": "subscribe", "identifier": SUBSCRIBE_IDENTIFIER})
            while True:
                # ActionCable pings every few seconds, so a long silence means a dead socket.
                msg = await ws.receive(timeout=self._stale_after)
                if msg.type == aiohttp.WSMsgType.TEXT:
                    self._handle_frame(msg.data)
                elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                    code = msg.data if isinstance(msg.data, int) else ws.close_code
                    if code == UNAUTHORIZED_CLOSE_CODE:
                        raise Unauthorized()
                    return
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    raise ws.exception() or RuntimeError("websocket error")
        finally:
            self._ws = None
            if not ws.closed:
                await ws.close()

    def _handle_frame(self, raw: str) -> None:
        try:
            frame = json.loads(raw)
        except ValueError:
            return
        if not isinstance(frame, dict):
            return

        ftype = frame.get("type")
        if ftype in ("welcome", "ping"):
            return
        if ftype == "confirm_subscription":
            self._confirmed = True
            self._set_state("subscribed")
            return
        if ftype == "reject_subscription":
            raise RuntimeError("Gateway rejected the subscription")
        if ftype == "disconnect":
            if frame.get("reason") == "unauthorized":
                raise Unauthorized()
            raise RuntimeError(f"Gateway asked us to disconnect: {frame.get('reason')}")

        envelope = frame.get("message")
        if isinstance(envelope, dict) and envelope.get("v") == 2:
            try:
                self._queue.put_nowait(envelope)
            except asyncio.QueueFull:
                log.warning("Event queue full; dropping %s event", envelope.get("type"))

    async def _worker(self) -> None:
        """Handle events off the socket loop so slow Discord calls never stall pings."""
        while True:
            envelope = await self._queue.get()
            try:
                await self._on_event(envelope)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Error handling %s event", envelope.get("type"))
