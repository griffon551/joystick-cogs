"""Joystick OAuth + REST client (confidential client, one installation per streamer).

Important Joystick behaviour this module is built around:
* Refresh tokens ROTATE. Using an old one revokes every token for the installation, so
  refreshes are serialised behind a lock and the new pair is persisted (via `on_update`)
  before it is used anywhere.
* All API traffic goes to api.joystick.tv; only the consent screen is on joystick.tv.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional, Set
from urllib.parse import urlencode

import aiohttp

from .util import normalize_username

log = logging.getLogger("red.joystickroles.api")

API_BASE = "https://api.joystick.tv"
AUTHORIZE_URL = "https://joystick.tv/api/oauth/authorize"
# chat:write is only used for the optional "linked!" reply in chat.
DEFAULT_SCOPES = "identity:read stream:read chat:read chat:write subscribers:read"
REFRESH_MARGIN_SECONDS = 3600
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=20)


class JoystickError(Exception):
    """Base class for anything that goes wrong talking to Joystick."""


class AuthError(JoystickError):
    """Tokens are no longer usable; the streamer has to authorise the bot again."""


class APIError(JoystickError):
    def __init__(self, status: int, body: Any):
        super().__init__(f"Joystick API returned HTTP {status}: {str(body)[:200]}")
        self.status = status
        self.body = body


@dataclass
class Tokens:
    access_token: str
    refresh_token: str
    expires_at: float  # unix seconds

    def to_dict(self) -> Dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Tokens":
        return cls(
            access_token=data["access_token"],
            refresh_token=data["refresh_token"],
            expires_at=float(data.get("expires_at", 0)),
        )


def build_authorize_url(client_id: str, redirect_uri: str, state: str, scope: str = DEFAULT_SCOPES) -> str:
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "scope": scope,
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )
    return f"{AUTHORIZE_URL}?{query}"


def _basic_auth_header(client_id: str, client_secret: str) -> Dict[str, str]:
    # Built by hand: aiohttp.BasicAuth is deprecated in new aiohttp, encode_basic_auth is missing in old.
    raw = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {raw}"}


async def _read_body(resp: aiohttp.ClientResponse) -> Any:
    try:
        return await resp.json(content_type=None)
    except Exception:
        return await resp.text()


async def _token_request(
    session: aiohttp.ClientSession,
    base: str,
    client_id: str,
    client_secret: str,
    form: Dict[str, str],
) -> Tokens:
    try:
        async with session.post(
            f"{base}/api/oauth/token",
            data=form,
            headers={"Accept": "application/json", **_basic_auth_header(client_id, client_secret)},
            timeout=HTTP_TIMEOUT,
        ) as resp:
            body = await _read_body(resp)
            status = resp.status
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise JoystickError(f"Could not reach Joystick: {exc}") from exc

    if status in (400, 401):
        raise AuthError(f"Joystick rejected the credentials/grant: {str(body)[:200]}")
    if status != 200 or not isinstance(body, dict) or "access_token" not in body or "refresh_token" not in body:
        raise APIError(status, body)
    return Tokens(
        access_token=body["access_token"],
        refresh_token=body["refresh_token"],
        expires_at=time.time() + float(body.get("expires_in", 0)),
    )


async def exchange_code(
    session: aiohttp.ClientSession,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    *,
    base: str = API_BASE,
) -> Tokens:
    return await _token_request(
        session,
        base,
        client_id,
        client_secret,
        {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
    )


async def revoke(
    session: aiohttp.ClientSession,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    *,
    base: str = API_BASE,
) -> None:
    """Best effort; Joystick always answers 200, so failures are only logged."""
    try:
        async with session.post(
            f"{base}/api/oauth/revoke",
            data={"token": refresh_token},
            headers=_basic_auth_header(client_id, client_secret),
            timeout=HTTP_TIMEOUT,
        ):
            pass
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        log.warning("Token revoke failed: %s", exc)


class Installation:
    """One streamer's grant to the bot: holds tokens, refreshes them, makes REST calls."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        client_id: str,
        client_secret: str,
        tokens: Tokens,
        *,
        on_update: Optional[Callable[[Tokens], Awaitable[None]]] = None,
        base: str = API_BASE,
    ):
        self._session = session
        self._client_id = client_id
        self._client_secret = client_secret
        self.tokens = tokens
        self._on_update = on_update
        self._base = base
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ tokens

    def _needs_refresh(self) -> bool:
        return self.tokens.expires_at - time.time() < REFRESH_MARGIN_SECONDS

    async def access_token(self) -> str:
        if self._needs_refresh():
            await self.refresh()
        return self.tokens.access_token

    async def refresh(self, *, stale_token: Optional[str] = None) -> None:
        """Rotate tokens. Safe to call concurrently: only one refresh actually happens.

        `stale_token` is the access token that just failed; if someone else already
        replaced it while we waited for the lock, there is nothing left to do.
        """
        async with self._lock:
            if stale_token is not None:
                if self.tokens.access_token != stale_token:
                    return
            elif not self._needs_refresh():
                return
            new = await _token_request(
                self._session,
                self._base,
                self._client_id,
                self._client_secret,
                {"grant_type": "refresh_token", "refresh_token": self.tokens.refresh_token},
            )
            # Persist BEFORE exposing: if we crash right now the stored refresh token must
            # already be the new one, because the old one is dead.
            if self._on_update:
                await self._on_update(new)
            self.tokens = new

    # ------------------------------------------------------------------ REST

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Any:
        url = f"{self._base}/api/v1{path}"
        for attempt in (1, 2):
            token = await self.access_token()
            try:
                async with self._session.request(
                    method,
                    url,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    params=params,
                    json=json_body,
                    timeout=HTTP_TIMEOUT,
                ) as resp:
                    status = resp.status
                    body = await _read_body(resp)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise JoystickError(f"Could not reach Joystick: {exc}") from exc

            if status == 401:
                if attempt == 1:
                    await self.refresh(stale_token=token)
                    continue
                raise AuthError("Joystick still answers 401 after refreshing the token")
            if status >= 400:
                raise APIError(status, body)
            return body
        raise AuthError("unreachable")  # pragma: no cover

    async def identity(self) -> Dict[str, Any]:
        """{channel_id, username, nickname, photo_url, live} (needs identity:read)."""
        return await self.request("GET", "/me/identity")

    async def list_subscribers(self, *, max_pages: int = 500) -> Set[str]:
        """Every current subscriber username (needs subscribers:read).

        Raises on ANY failure, including mid-pagination, so callers never act on a
        partial list (a partial list would look like mass expiry).
        """
        usernames: Set[str] = set()
        page = 1
        while page <= max_pages:
            body = await self.request("GET", "/subscribers", params={"page": page, "per_page": 100})
            if not isinstance(body, dict) or not isinstance(body.get("items"), list):
                raise APIError(200, f"Unexpected /subscribers payload: {str(body)[:200]}")
            for item in body["items"]:
                name = normalize_username(item.get("username") if isinstance(item, dict) else None)
                if name:
                    usernames.add(name)
            pagination = body.get("pagination") or {}
            total_pages = pagination.get("total_pages")
            if isinstance(total_pages, int):
                if page >= total_pages:
                    break
            elif not pagination.get("next_page"):
                break
            page += 1
        else:
            raise APIError(200, f"More than {max_pages} subscriber pages; refusing to continue")
        return usernames

    async def send_chat(self, text: str) -> None:
        """Post in the streamer's chat (needs chat:write)."""
        await self.request("POST", "/chat/messages", json_body={"text": text})
