"""Drive the cog's event handling, linking and role syncing with fake Discord objects."""

import asyncio
import time
import unittest
from types import SimpleNamespace

import stubs

stubs.install()

from joystickroles.api import JoystickError  # noqa: E402
from joystickroles.joystickroles import JoystickRoles, PendingLink  # noqa: E402

GOLD, SILVER, DEFAULT, OTHER = 10, 20, 30, 99


class FakeRole:
    def __init__(self, rid, assignable=True, name=None):
        self.id, self._assignable = rid, assignable
        self.name = name or f"role-{rid}"

    def is_assignable(self):
        return self._assignable


class FakeMember:
    def __init__(self, uid, roles):
        self.id, self.roles = uid, list(roles)
        self.display_name = f"member-{uid}"

    async def add_roles(self, *roles, reason=None):
        self.roles.extend(r for r in roles if r not in self.roles)

    async def remove_roles(self, *roles, reason=None):
        self.roles = [r for r in self.roles if r not in roles]

    @property
    def role_ids(self):
        return {r.id for r in self.roles}


class FakeGuild:
    def __init__(self, gid, roles):
        self.id, self.name = gid, "Test Guild"
        self.roles = {r.id: r for r in roles}
        self.members = {}
        self.me = SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=True))

    def get_role(self, rid):
        return self.roles.get(rid)

    def get_member(self, uid):
        return self.members.get(uid)


class FakeUser:
    def __init__(self):
        self.dms = []

    async def send(self, text):
        self.dms.append(text)


class FakeLogChannel:
    def __init__(self):
        self.messages = []

    async def send(self, text, **kwargs):
        self.messages.append(text)


class FakeBot:
    def __init__(self, guild):
        self.guild, self.users, self.channels = guild, {}, {}

    def get_guild(self, gid):
        return self.guild if gid == self.guild.id else None

    def get_user(self, uid):
        return self.users.get(uid)

    def get_channel(self, cid):
        return self.channels.get(cid)


class FakeInstallation:
    def __init__(self):
        self.subscribers = set()
        self.error = None
        self.chats = []

    async def list_subscribers(self):
        if self.error:
            raise self.error
        return set(self.subscribers)

    async def send_chat(self, text):
        self.chats.append(text)


def chat_event(username, text="hi", subscriber=False, subscription=None):
    return {
        "v": 2,
        "type": "new_message",
        "id": "m",
        "text": text,
        "data": {"author": {"username": username, "badges": {"subscriber": subscriber}}, "text": text, "subscription": subscription},
    }


class CogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        roles = [
            FakeRole(GOLD, name="Gold"),
            FakeRole(SILVER, name="Silver"),
            FakeRole(DEFAULT, name="Subscriber"),
            FakeRole(OTHER, name="Other"),
        ]
        self.guild = FakeGuild(1, roles)
        self.bot = FakeBot(self.guild)
        self.cog = JoystickRoles(self.bot)
        self.conf = self.cog.config.guild_from_id(1)
        await self.conf.tier_roles.set({"gold": GOLD, "silver": SILVER})
        await self.conf.default_role.set(DEFAULT)
        self.inst = FakeInstallation()
        self.cog._runtimes[1] = SimpleNamespace(
            guild_id=1, installation=self.inst, wake=asyncio.Event(), state="subscribed", last_reconcile=None, last_reconcile_note="never"
        )
        self.log = FakeLogChannel()
        self.bot.channels[777] = self.log
        await self.conf.log_channel.set(777)
        self.alice = FakeMember(111, [self.guild.roles[OTHER]])
        self.guild.members[111] = self.alice
        await self.link(111, "alice")

    async def link(self, uid, username):
        async with self.conf.links() as links:
            links[str(uid)] = username
        await self.cog._reload_index(1)

    async def event(self, etype, data):
        await self.cog._on_event(1, {"type": etype, "data": data})

    # ------------------------------------------------------------------ tiers

    async def test_subscribed_event_grants_tier_role_and_keeps_unrelated_roles(self):
        await self.event("subscribed", {"username": "Alice", "tier": "Gold"})
        self.assertEqual(self.alice.role_ids, {OTHER, GOLD})
        self.assertEqual((await self.conf.subs())["alice"]["tier"], "gold")
        self.assertEqual(await self.conf.seen_tiers(), ["gold"])

    async def test_upgrade_swaps_tier_roles(self):
        await self.event("subscribed", {"username": "alice", "tier": "silver"})
        self.assertEqual(self.alice.role_ids, {OTHER, SILVER})
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.assertEqual(self.alice.role_ids, {OTHER, GOLD})

    async def test_unmapped_tier_falls_back_to_default_and_is_listed_as_seen(self):
        await self.event("subscribed", {"username": "alice", "tier": "platinum"})
        self.assertEqual(self.alice.role_ids, {OTHER, DEFAULT})
        self.assertIn("platinum", await self.conf.seen_tiers())

    async def test_subscribed_event_without_tier_gets_default_role(self):
        await self.event("subscribed", {"username": "alice"})
        self.assertEqual(self.alice.role_ids, {OTHER, DEFAULT})

    async def test_subscribed_event_without_username_requests_a_reconcile(self):
        await self.event("subscribed", {"weird": "payload"})
        self.assertTrue(self.cog._runtimes[1].wake.is_set())
        self.assertEqual(self.alice.role_ids, {OTHER})

    async def test_tier_from_chat_subscription_field_updates_roles(self):
        await self.event("subscribed", {"username": "alice", "tier": "silver"})
        await self.cog._on_event(1, chat_event("alice", subscriber=True, subscription={"tier": "Gold"}))
        self.assertEqual(self.alice.role_ids, {OTHER, GOLD})

    async def test_chat_from_non_subscriber_changes_nothing(self):
        await self.cog._on_event(1, chat_event("alice", subscriber=False))
        self.assertEqual(self.alice.role_ids, {OTHER})
        self.assertEqual(await self.conf.subs(), {})

    async def test_repeated_chat_lines_do_not_rewrite_state(self):
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        before = await self.conf.subs()
        for _ in range(5):
            await self.cog._on_event(1, chat_event("alice", subscriber=True, subscription={"tier": "gold"}))
        self.assertEqual(await self.conf.subs(), before)

    # ------------------------------------------------------------------ linking

    async def test_link_flow_end_to_end(self):
        bob = FakeMember(222, [])
        self.guild.members[222] = bob
        user = FakeUser()
        self.bot.users[222] = user
        await self.event("subscribed", {"username": "bobby", "tier": "gold"})  # sub known before linking
        self.cog._pending_links["ABCD-2345"] = PendingLink(1, 222, time.time() + 60)

        await self.cog._on_event(1, chat_event("Bobby", text="!link abcd-2345"))

        self.assertEqual((await self.conf.links())["222"], "bobby")
        self.assertEqual(bob.role_ids, {GOLD})
        self.assertTrue(any("linked" in c for c in self.inst.chats))
        self.assertTrue(user.dms and "bobby" in user.dms[0])
        self.assertNotIn("ABCD-2345", self.cog._pending_links, "codes are single use")

    async def test_linking_a_subscriber_we_missed_checks_joystick_and_applies_role(self):
        bob = FakeMember(222, [])
        self.guild.members[222] = bob
        self.inst.subscribers = {"bobby"}  # real subscriber, but no event was ever seen
        self.cog._pending_links["FRSH-CHK2"] = PendingLink(1, 222, time.time() + 60)
        await self.cog._on_event(1, chat_event("bobby", text="!link FRSH-CHK2"))
        self.assertEqual(bob.role_ids, {DEFAULT})

    async def test_linking_a_known_subscriber_makes_no_extra_request(self):
        bob = FakeMember(222, [])
        self.guild.members[222] = bob
        await self.event("subscribed", {"username": "bobby", "tier": "gold"})
        calls = []
        real = self.inst.list_subscribers

        async def counting():
            calls.append(1)
            return await real()

        self.inst.list_subscribers = counting
        self.cog._pending_links["KNWN-SUB2"] = PendingLink(1, 222, time.time() + 60)
        await self.cog._on_event(1, chat_event("bobby", text="!link KNWN-SUB2"))
        self.assertEqual(bob.role_ids, {GOLD})
        self.assertEqual(calls, [])

    async def test_linking_a_non_subscriber_gets_no_role(self):
        bob = FakeMember(222, [])
        self.guild.members[222] = bob
        self.cog._pending_links["NONS-UB22"] = PendingLink(1, 222, time.time() + 60)
        await self.cog._on_event(1, chat_event("bobby", text="!link NONS-UB22"))
        self.assertEqual(bob.role_ids, set())

    async def test_unknown_expired_or_wrong_guild_codes_are_ignored_silently(self):
        self.cog._pending_links["OLDC-ODE2"] = PendingLink(1, 222, time.time() - 1)
        self.cog._pending_links["OTHR-GLD2"] = PendingLink(2, 222, time.time() + 60)
        for code in ("OLDC-ODE2", "OTHR-GLD2", "NOPE-NOPE"):
            await self.cog._on_event(1, chat_event("mallory", text=f"!link {code}"))
        self.assertNotIn("222", await self.conf.links())
        self.assertEqual(self.inst.chats, [])

    async def test_joystick_account_cannot_be_linked_to_two_discord_users(self):
        self.cog._pending_links["STEA-LME2"] = PendingLink(1, 333, time.time() + 60)
        await self.cog._on_event(1, chat_event("alice", text="!link STEA-LME2"))  # alice already linked to 111
        links = await self.conf.links()
        self.assertEqual(links, {"111": "alice"})
        self.assertTrue(any("already linked" in c for c in self.inst.chats))

    async def test_chat_replies_can_be_disabled(self):
        await self.conf.chat_replies.set(False)
        self.cog._pending_links["QUIE-TTT2"] = PendingLink(1, 222, time.time() + 60)
        await self.cog._on_event(1, chat_event("bobby", text="!link QUIE-TTT2"))
        self.assertEqual(self.inst.chats, [])
        self.assertEqual((await self.conf.links())["222"], "bobby")

    async def test_member_joining_later_gets_roles(self):
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        rejoined = FakeMember(111, [])
        self.guild.members[111] = rejoined
        rejoined.guild = self.guild
        await self.cog.on_member_join(rejoined)
        self.assertEqual(rejoined.role_ids, {GOLD})

    async def test_unlink_removes_managed_roles_only(self):
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        await self.cog._unlink(self.guild, self.alice)
        self.assertEqual(self.alice.role_ids, {OTHER})
        self.assertEqual(await self.conf.links(), {})
        self.assertNotIn("alice", self.cog._link_index[1])

    # ------------------------------------------------------------------ reconcile

    async def test_reconcile_removes_roles_of_expired_subscribers(self):
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.assertIn(GOLD, self.alice.role_ids)
        self.inst.subscribers = {"someone_else"}
        note = await self.cog._reconcile(1)
        self.assertEqual(self.alice.role_ids, {OTHER})
        self.assertNotIn("alice", await self.conf.subs())
        self.assertIn("ok", note)

    async def test_reconcile_keeps_known_tier_for_active_subscribers(self):
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.inst.subscribers = {"alice"}
        await self.cog._reconcile(1)
        self.assertEqual(self.alice.role_ids, {OTHER, GOLD})

    async def test_reconcile_gives_default_role_to_subscriber_we_missed(self):
        self.inst.subscribers = {"alice"}
        await self.cog._reconcile(1)
        self.assertEqual(self.alice.role_ids, {OTHER, DEFAULT})

    async def test_reconcile_failure_never_strips_roles(self):
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.inst.error = JoystickError("network down")
        note = await self.cog._reconcile(1)
        self.assertIn("failed", note)
        self.assertEqual(self.alice.role_ids, {OTHER, GOLD})

    async def test_empty_subscriber_list_is_not_trusted_unless_forced(self):
        async with self.conf.subs() as subs:
            subs.update({n: {"tier": "gold", "ts": 1} for n in ("alice", "x", "y", "z")})
        await self.cog._apply_username(1, "alice")
        self.assertIn(GOLD, self.alice.role_ids)

        self.inst.subscribers = set()
        note = await self.cog._reconcile(1)
        self.assertIn("skipped", note)
        self.assertIn(GOLD, self.alice.role_ids)

        note = await self.cog._reconcile(1, force=True)
        self.assertNotIn(GOLD, self.alice.role_ids)

    async def test_roles_above_the_bot_are_skipped_not_crashed_on(self):
        self.guild.roles[GOLD]._assignable = False
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.assertEqual(self.alice.role_ids, {OTHER})

    async def test_missing_manage_roles_permission_is_handled(self):
        self.guild.me.guild_permissions.manage_roles = False
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.assertEqual(self.alice.role_ids, {OTHER})

    async def test_deleted_mapped_role_is_skipped(self):
        del self.guild.roles[GOLD]
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.assertEqual(self.alice.role_ids, {OTHER})

    async def test_delete_user_data_removes_link(self):
        await self.cog.red_delete_data_for_user(requester="user", user_id=111)
        self.assertEqual(await self.conf.links(), {})
        self.assertEqual(self.cog._link_index[1], {})

    async def test_debug_capture_is_bounded(self):
        for i in range(50):
            await self.event("subscribed", {"username": f"u{i}", "tier": "gold"})
        self.assertLessEqual(len(self.cog._debug[1]), 20)

    # ------------------------------------------------------------------ log channel

    async def test_log_channel_reports_new_subscriber_and_count(self):
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.assertTrue(any("Subscriber count: 0 -> 1" in m and "alice" in m for m in self.log.messages), self.log.messages)

    async def test_log_channel_reports_role_additions_and_removals(self):
        await self.event("subscribed", {"username": "alice", "tier": "silver"})
        self.assertTrue(any("added Silver" in m and "alice" in m for m in self.log.messages), self.log.messages)
        self.log.messages.clear()
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.assertTrue(any("added Gold" in m and "removed Silver" in m for m in self.log.messages), self.log.messages)

    async def test_log_channel_reports_expired_subscriber(self):
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.log.messages.clear()
        self.inst.subscribers = set()
        await self.cog._reconcile(1, force=True)
        self.assertTrue(any("Subscriber count: 1 -> 0" in m and "alice" in m for m in self.log.messages), self.log.messages)
        self.assertTrue(any("removed Gold" in m for m in self.log.messages), self.log.messages)

    async def test_log_channel_reports_roles_removed_on_unlink(self):
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.log.messages.clear()
        await self.cog._unlink(self.guild, self.alice)
        self.assertTrue(any("removed Gold" in m for m in self.log.messages), self.log.messages)

    async def test_no_log_channel_means_no_messages(self):
        await self.conf.log_channel.set(None)
        await self.event("subscribed", {"username": "alice", "tier": "gold"})
        self.assertEqual(self.log.messages, [])


if __name__ == "__main__":
    unittest.main()
