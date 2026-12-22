"""API client + gateway tests against an in-process mock of Joystick (OAuth, REST, ActionCable)."""

import asyncio
import base64
import json
import time
import unittest

import aiohttp
from aiohttp import web

import stubs

stubs.install()

from joystickroles.api import (  # noqa: E402
    APIError,
    AuthError,
    Installation,
    Tokens,
    exchange_code,
)
from joystickroles.gateway import GatewayClient  # noqa: E402

REDIRECT = "https://localhost/callback"
IDENT = json.dumps({"channel": "GatewayChannel", "event_version": "v2"}, separators=(",", ":"))


def event(etype, data, eid="1"):
    return {
        "identifier": IDENT,
        "message": {"v": 2, "type": etype, "id": eid, "channel_id": "chan", "occurred_at": "2026-12-17T00:00:00Z", "text": "", "data": data},
    }


class MockJoystick:
    def __init__(self):
        self.access, self.refresh_tok, self.n = "acc0", "ref0", 0
        self.refresh_calls = 0
        self.valid_codes = {"goodcode"}
        self.subscribers = [f"user{i}" for i in range(250)]
        self.fail_page = None
        self.always_4401 = False
        self.cable_connections = 0
        self.scripts = {}  # connection index -> async fn(ws)
        self.subprotocols_seen = []

    # ---- helpers
    def _issue(self):
        self.n += 1
        self.access, self.refresh_tok = f"acc{self.n}", f"ref{self.n}"
        return web.json_response(
            {"access_token": self.access, "token_type": "Bearer", "expires_in": 864000, "refresh_token": self.refresh_tok}
        )

    # ---- handlers
    async def token(self, req):
        expected = "Basic " + base64.b64encode(b"cid:secret").decode()
        if req.headers.get("Authorization") != expected:
            return web.json_response({"error": "invalid_client"}, status=401)
        form = await req.post()
        if form.get("grant_type") == "authorization_code":
            if form.get("code") not in self.valid_codes or form.get("redirect_uri") != REDIRECT:
                return web.json_response({"error": "invalid_grant"}, status=400)
            self.valid_codes.discard(form["code"])
            return self._issue()
        if form.get("grant_type") == "refresh_token":
            self.refresh_calls += 1
            await asyncio.sleep(0.05)  # widen the race window for the concurrency test
            if form.get("refresh_token") != self.refresh_tok:
                # Joystick revokes everything if an old refresh token is replayed.
                self.access = self.refresh_tok = "revoked"
                return web.json_response({"error": "invalid_grant"}, status=400)
            return self._issue()
        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    def _authed(self, req):
        return req.headers.get("Authorization") == f"Bearer {self.access}"

    async def identity(self, req):
        if not self._authed(req):
            return web.json_response({"error": "unauthorized"}, status=401)
        return web.json_response({"channel_id": "chan", "username": "streamer", "live": False})

    async def subs(self, req):
        if not self._authed(req):
            return web.json_response({"error": "unauthorized"}, status=401)
        page, per = int(req.query["page"]), int(req.query["per_page"])
        if self.fail_page == page:
            return web.json_response({"error": "boom"}, status=500)
        chunk = self.subscribers[(page - 1) * per : page * per]
        total_pages = max(1, -(-len(self.subscribers) // per))
        return web.json_response(
            {
                "items": [{"username": u} for u in chunk],
                "pagination": {"next_page": page + 1 if page < total_pages else None, "total_items": len(self.subscribers), "total_pages": total_pages},
            }
        )

    async def cable(self, req):
        self.cable_connections += 1
        idx = self.cable_connections
        ws = web.WebSocketResponse(protocols=("actioncable-v1-json",))
        await ws.prepare(req)
        self.subprotocols_seen.append(ws.ws_protocol)
        if self.always_4401 or req.query.get("token") != self.access:
            await ws.close(code=4401)
            return ws
        await ws.send_json({"type": "welcome"})
        sub = await ws.receive_json()
        assert sub["command"] == "subscribe" and json.loads(sub["identifier"])["event_version"] == "v2", sub
        await ws.send_json({"type": "confirm_subscription", "identifier": sub["identifier"]})
        await ws.send_json({"type": "ping", "message": int(time.time())})
        script = self.scripts.get(idx)
        if script:
            await script(ws)
        else:
            await ws.send_json(event("subscribed", {"username": "Bob", "tier": "Gold"}, eid=f"e{idx}"))
            async for _ in ws:
                pass
        return ws

    async def start(self):
        app = web.Application()
        app.router.add_post("/api/oauth/token", self.token)
        app.router.add_get("/api/v1/me/identity", self.identity)
        app.router.add_get("/api/v1/subscribers", self.subs)
        app.router.add_get("/cable", self.cable)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        self.ws_url = f"ws://127.0.0.1:{port}/cable"

    async def stop(self):
        await self.runner.cleanup()


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.srv = MockJoystick()
        await self.srv.start()
        self.session = aiohttp.ClientSession()
        self.saved = []

    async def asyncTearDown(self):
        await self.session.close()
        await self.srv.stop()

    def installation(self, access="acc0", refresh="ref0", expires_in=864000):
        async def on_update(tokens):
            self.saved.append(tokens)

        return Installation(
            self.session, "cid", "secret", Tokens(access, refresh, time.time() + expires_in), on_update=on_update, base=self.srv.base
        )

    async def wait_for(self, predicate, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return
            await asyncio.sleep(0.02)
        self.fail("timed out waiting for condition")


class OAuthTests(Base):
    async def test_exchange_code(self):
        tokens = await exchange_code(self.session, "cid", "secret", "goodcode", REDIRECT, base=self.srv.base)
        self.assertEqual((tokens.access_token, tokens.refresh_token), ("acc1", "ref1"))
        self.assertGreater(tokens.expires_at, time.time() + 800000)

    async def test_exchange_code_is_single_use_and_checks_secret(self):
        await exchange_code(self.session, "cid", "secret", "goodcode", REDIRECT, base=self.srv.base)
        with self.assertRaises(AuthError):
            await exchange_code(self.session, "cid", "secret", "goodcode", REDIRECT, base=self.srv.base)
        with self.assertRaises(AuthError):
            await exchange_code(self.session, "cid", "WRONG", "goodcode", REDIRECT, base=self.srv.base)

    async def test_refresh_rotates_and_persists(self):
        inst = self.installation(expires_in=60)  # inside the refresh margin
        await inst.identity()
        self.assertEqual(self.srv.refresh_calls, 1)
        self.assertEqual(inst.tokens.refresh_token, "ref1")
        self.assertEqual([t.refresh_token for t in self.saved], ["ref1"])

    async def test_concurrent_401s_refresh_only_once(self):
        # Server-side access token changed under us: every call 401s, all at once.
        self.srv.access = "something-else"
        self.srv.refresh_tok = "ref0"
        inst = self.installation(access="acc0")
        results = await asyncio.gather(*[inst.identity() for _ in range(6)])
        self.assertTrue(all(r["username"] == "streamer" for r in results))
        self.assertEqual(self.srv.refresh_calls, 1, "a second refresh would replay a rotated token and revoke everything")

    async def test_replayed_old_refresh_token_is_auth_error(self):
        inst = self.installation(expires_in=60)
        await inst.refresh()  # rotates ref0 -> ref1
        stale = self.installation(access="acc0", refresh="ref0", expires_in=60)
        with self.assertRaises(AuthError):
            await stale.refresh()

    async def test_persist_failure_does_not_swap_tokens(self):
        async def boom(tokens):
            raise RuntimeError("disk full")

        inst = Installation(self.session, "cid", "secret", Tokens("acc0", "ref0", time.time() + 10), on_update=boom, base=self.srv.base)
        with self.assertRaises(RuntimeError):
            await inst.refresh()
        self.assertEqual(inst.tokens.refresh_token, "ref0")


class SubscriberListTests(Base):
    async def test_paginates_all_pages(self):
        names = await self.installation().list_subscribers()
        self.assertEqual(len(names), 250)
        self.assertIn("user249", names)

    async def test_failure_mid_pagination_raises_instead_of_returning_partial(self):
        self.srv.fail_page = 2
        with self.assertRaises(APIError):
            await self.installation().list_subscribers()

    async def test_empty_list(self):
        self.srv.subscribers = []
        self.assertEqual(await self.installation().list_subscribers(), set())


class GatewayTests(Base):
    def make_gateway(self, inst, events, states=None, **kw):
        async def on_event(env):
            events.append(env)

        gw = GatewayClient(self.session, inst, on_event, url=self.srv.ws_url, on_state=(states.append if states is not None else None), **kw)
        return gw, asyncio.create_task(gw.run())

    async def shutdown(self, gw, task):
        await gw.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_connects_subscribes_and_delivers_v2_events(self):
        events, states = [], []
        gw, task = self.make_gateway(self.installation(), events, states)
        await self.wait_for(lambda: events)
        self.assertEqual(events[0]["type"], "subscribed")
        self.assertEqual(events[0]["data"]["tier"], "Gold")
        self.assertIn("subscribed", states)
        self.assertEqual(self.srv.subprotocols_seen[0], "actioncable-v1-json")
        await self.shutdown(gw, task)

    async def test_4401_triggers_refresh_then_reconnect(self):
        self.srv.access = "acc-new-server-side"  # server rotated; client still has acc0
        self.srv.refresh_tok = "ref0"
        events = []
        inst = self.installation(access="acc0")
        gw, task = self.make_gateway(inst, events)
        await self.wait_for(lambda: events)
        self.assertEqual(self.srv.refresh_calls, 1)
        self.assertEqual(inst.tokens.refresh_token, "ref1")
        await self.shutdown(gw, task)

    async def test_reconnects_after_server_drops_and_keeps_delivering(self):
        async def drop(ws):
            await ws.send_json(event("subscribed", {"username": "first"}, "a"))
            await ws.close()

        self.srv.scripts[1] = drop
        events = []
        gw, task = self.make_gateway(self.installation(), events)
        await self.wait_for(lambda: len(events) >= 2)
        self.assertEqual([e["id"] for e in events][0], "a")
        self.assertGreaterEqual(self.srv.cable_connections, 2)
        await self.shutdown(gw, task)

    async def test_silent_connection_is_treated_as_dead(self):
        async def silent(ws):
            await asyncio.sleep(30)

        self.srv.scripts[1] = silent
        events = []
        gw, task = self.make_gateway(self.installation(), events, stale_after=0.5)
        await self.wait_for(lambda: events, timeout=10)
        self.assertGreaterEqual(self.srv.cable_connections, 2)
        await self.shutdown(gw, task)

    async def test_unrecoverable_auth_stops_with_auth_failed(self):
        states = []
        inst = self.installation(access="bad", refresh="not-the-refresh-token")
        gw, task = self.make_gateway(inst, [], states)
        await asyncio.wait_for(task, timeout=8)  # run() returns by itself
        self.assertEqual(gw.state, "auth_failed")
        self.assertIn("auth_failed", states)

    async def test_gives_up_after_repeated_4401_even_if_refresh_works(self):
        self.srv.always_4401 = True
        states = []
        gw, task = self.make_gateway(self.installation(), [], states)
        await asyncio.wait_for(task, timeout=10)
        self.assertEqual(gw.state, "auth_failed")
        self.assertEqual(self.srv.cable_connections, 3)

    async def test_handler_exception_does_not_kill_the_connection(self):
        got = []

        async def on_event(env):
            got.append(env["id"])
            if env["id"] == "boom":
                raise ValueError("handler bug")

        async def script(ws):
            await ws.send_json(event("subscribed", {}, "boom"))
            await ws.send_json(event("subscribed", {}, "after"))
            async for _ in ws:
                pass

        self.srv.scripts[1] = script
        gw = GatewayClient(self.session, self.installation(), on_event, url=self.srv.ws_url)
        task = asyncio.create_task(gw.run())
        await self.wait_for(lambda: got == ["boom", "after"])
        self.assertEqual(self.srv.cable_connections, 1)
        await self.shutdown(gw, task)

    async def test_v1_and_garbage_frames_are_ignored(self):
        async def script(ws):
            await ws.send_str("not json")
            await ws.send_json({"identifier": IDENT, "message": {"event": "ChatMessage", "text": "legacy"}})
            await ws.send_json(event("subscribed", {}, "ok"))
            async for _ in ws:
                pass

        self.srv.scripts[1] = script
        events = []
        gw, task = self.make_gateway(self.installation(), events)
        await self.wait_for(lambda: events)
        self.assertEqual([e["id"] for e in events], ["ok"])
        await self.shutdown(gw, task)


if __name__ == "__main__":
    unittest.main()
