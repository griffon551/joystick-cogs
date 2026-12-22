"""JoystickRoles: give Discord roles to Joystick.tv subscribers, per subscription tier."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
import traceback
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional

import aiohttp
import discord
from redbot.core import Config, commands
from redbot.core.bot import Red
from redbot.core.utils.chat_formatting import box, humanize_list, inline, pagify

from .api import (
    AuthError,
    Installation,
    JoystickError,
    Tokens,
    build_authorize_url,
    exchange_code,
    revoke,
)
from .gateway import GatewayClient
from .util import (
    LINK_TTL_SECONDS,
    extract_tier,
    extract_username,
    merge_subscribers,
    new_link_code,
    normalize_tier,
    normalize_username,
    parse_auth_input,
    parse_link_command,
    plan_roles,
)

log = logging.getLogger("red.joystickroles")

RECONCILE_EVERY_SECONDS = 1800
RECONCILE_MIN_GAP_SECONDS = 30
AUTH_STATE_TTL_SECONDS = 900
DEBUG_EVENTS_KEPT = 20
DEFAULT_REDIRECT_URI = "https://localhost/callback"


@dataclass
class PendingLink:
    guild_id: int
    user_id: int
    expires: float


@dataclass
class GuildRuntime:
    """Live connection state for one guild's Joystick installation."""

    guild_id: int
    installation: Installation
    channel_id: str
    gateway: Optional[GatewayClient] = None
    tasks: List["asyncio.Task[Any]"] = field(default_factory=list)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    state: str = "starting"
    last_reconcile: Optional[float] = None
    last_reconcile_note: str = "never"


class JoystickRoles(commands.Cog):
    """Assign Discord roles to Joystick.tv subscribers, based on their subscription tier."""

    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=0x4A535252, force_registration=True)
        self.config.register_global(client_id=None, client_secret=None, redirect_uri=DEFAULT_REDIRECT_URI)
        self.config.register_guild(
            # Must default to a dict, not None: Red's Config.all() crashes when saved data is a dict
            # but the registered default is None. Empty dict = not connected.
            installation={},  # {access_token, refresh_token, expires_at}
            channel_id=None,
            channel_name=None,
            tier_roles={},  # normalised tier -> role id
            default_role=None,  # role for subscribers whose tier is unknown/unmapped
            base_role=None,  # role given to EVERY subscriber, in addition to their tier role
            links={},  # discord user id (str) -> joystick username
            subs={},  # joystick username -> {"tier": str|None, "ts": int}
            seen_tiers=[],  # every tier value observed, to help the admin map them
            chat_replies=True,
            log_channel=None,  # channel id for subscriber count and role change notices
        )
        self.session: Optional[aiohttp.ClientSession] = None
        self._runtimes: Dict[int, GuildRuntime] = {}
        self._link_index: Dict[int, Dict[str, int]] = {}  # guild -> username -> discord id
        self._pending_links: Dict[str, PendingLink] = {}  # code -> pending
        self._pending_auth: Dict[tuple, tuple] = {}  # (guild, user) -> (state, expires)
        self._seen_cache: Dict[tuple, Optional[str]] = {}  # (guild, username) -> last recorded tier
        self._debug: Dict[int, Deque[str]] = {}
        self._reconcile_locks: Dict[int, asyncio.Lock] = {}
        self._startup_task: Optional["asyncio.Task[Any]"] = None

    # ================================================================== lifecycle

    async def cog_load(self) -> None:
        self.session = aiohttp.ClientSession()
        self._startup_task = asyncio.create_task(self._startup())

    async def cog_unload(self) -> None:
        if self._startup_task:
            self._startup_task.cancel()
        for guild_id in list(self._runtimes):
            await self._stop_runtime(guild_id)
        if self.session:
            await self.session.close()

    async def red_delete_data_for_user(self, *, requester: str, user_id: int) -> None:
        for guild_id in await self.config.all_guilds():
            async with self.config.guild_from_id(guild_id).links() as links:
                links.pop(str(user_id), None)
            await self._reload_index(guild_id)

    async def _startup(self) -> None:
        await self.bot.wait_until_red_ready()
        for guild_id, data in (await self.config.all_guilds()).items():
            await self._reload_index(guild_id)
            if data.get("installation") and self.bot.get_guild(guild_id):
                await self._start_runtime(guild_id)

    # ================================================================== runtime

    async def _start_runtime(self, guild_id: int) -> bool:
        await self._stop_runtime(guild_id)
        creds = await self.config.all()
        data = await self.config.guild_from_id(guild_id).all()
        if not (creds["client_id"] and creds["client_secret"] and data["installation"] and data["channel_id"]):
            return False

        async def save_tokens(tokens: Tokens) -> None:
            await self.config.guild_from_id(guild_id).installation.set(tokens.to_dict())

        installation = Installation(
            self.session,
            creds["client_id"],
            creds["client_secret"],
            Tokens.from_dict(data["installation"]),
            on_update=save_tokens,
        )
        runtime = GuildRuntime(guild_id=guild_id, installation=installation, channel_id=data["channel_id"])

        def on_state(state: str) -> None:
            runtime.state = state
            if state == "subscribed":
                runtime.wake.set()  # catch up on anything missed while disconnected

        async def on_event(envelope: Dict[str, Any]) -> None:
            await self._on_event(guild_id, envelope)

        runtime.gateway = GatewayClient(self.session, installation, on_event, on_state=on_state)
        runtime.tasks = [
            asyncio.create_task(runtime.gateway.run(), name=f"joystickroles-gw-{guild_id}"),
            asyncio.create_task(self._reconcile_loop(runtime), name=f"joystickroles-rec-{guild_id}"),
        ]
        self._runtimes[guild_id] = runtime
        return True

    async def _stop_runtime(self, guild_id: int) -> None:
        runtime = self._runtimes.pop(guild_id, None)
        if not runtime:
            return
        if runtime.gateway:
            await runtime.gateway.stop()
        for task in runtime.tasks:
            task.cancel()
        await asyncio.gather(*runtime.tasks, return_exceptions=True)

    async def _reload_index(self, guild_id: int) -> None:
        links = await self.config.guild_from_id(guild_id).links()
        self._link_index[guild_id] = {name: int(uid) for uid, name in links.items()}

    # ================================================================== gateway events

    async def _on_event(self, guild_id: int, envelope: Dict[str, Any]) -> None:
        etype = envelope.get("type")
        data = envelope.get("data")
        data = data if isinstance(data, dict) else {}

        if etype == "subscribed":
            self._capture(guild_id, envelope)
            username = extract_username(data)
            if username:
                await self._record_sub(guild_id, username, extract_tier(data))
            else:
                log.warning("'subscribed' event had no recognisable username; see `joystick debug`")
                self._wake(guild_id)
            return

        if etype == "new_message":
            author = data.get("author") if isinstance(data.get("author"), dict) else {}
            username = normalize_username(author.get("username"))
            if not username:
                return

            code = parse_link_command(data.get("text") or envelope.get("text"))
            if code:
                await self._complete_link(guild_id, username, code)
                return

            badges = author.get("badges") if isinstance(author.get("badges"), dict) else {}
            if badges.get("subscriber"):
                tier = extract_tier(data.get("subscription"))
                if data.get("subscription") is not None:
                    self._capture(guild_id, envelope)
                if tier is not None or username in self._link_index.get(guild_id, {}):
                    await self._record_sub(guild_id, username, tier)

    def _capture(self, guild_id: int, envelope: Dict[str, Any]) -> None:
        """Keep a few raw subscription-related payloads so tier fields can be inspected."""
        buffer = self._debug.setdefault(guild_id, deque(maxlen=DEBUG_EVENTS_KEPT))
        buffer.append(json.dumps(envelope, indent=1, default=str))

    def _wake(self, guild_id: int) -> None:
        runtime = self._runtimes.get(guild_id)
        if runtime:
            runtime.wake.set()

    async def _record_sub(self, guild_id: int, username: str, tier: Optional[str]) -> None:
        """Remember that `username` is subscribed (with `tier` if known), then update their roles."""
        key = (guild_id, username)
        if key in self._seen_cache and (tier is None or self._seen_cache[key] == tier):
            return  # nothing new; avoid touching config/Discord on every chat line
        conf = self.config.guild_from_id(guild_id)
        async with conf.subs() as subs:
            before = len(subs)
            is_new = username not in subs
            entry = subs.get(username) or {"tier": None, "ts": int(time.time())}
            if tier is not None:
                entry["tier"] = tier
            subs[username] = entry
            effective = entry["tier"]
            after = len(subs)
        if tier is not None:
            async with conf.seen_tiers() as seen:
                if tier not in seen:
                    seen.append(tier)
        self._seen_cache[key] = effective
        if is_new:
            tier_note = f" (tier {effective})" if effective else ""
            await self._log_event(guild_id, f"Subscriber count: {before} -> {after}. New subscriber: **{username}**{tier_note}.")
        await self._apply_username(guild_id, username)

    # ================================================================== role syncing

    async def _apply_username(self, guild_id: int, username: str) -> None:
        discord_id = self._link_index.get(guild_id, {}).get(username)
        guild = self.bot.get_guild(guild_id)
        if not discord_id or not guild:
            return
        member = guild.get_member(discord_id)
        if member:
            await self._sync_member(guild, member, username)

    async def _sync_member(self, guild: discord.Guild, member: discord.Member, username: str) -> None:
        conf = self.config.guild(guild)
        subs = await conf.subs()
        tier_roles = await conf.tier_roles()
        default_role = await conf.default_role()
        base_role = await conf.base_role()
        entry = subs.get(username)

        plan = plan_roles(
            is_subscriber=entry is not None,
            tier=entry.get("tier") if entry else None,
            tier_roles=tier_roles,
            default_role=default_role,
            base_role=base_role,
            current_role_ids=[r.id for r in member.roles],
        )
        if not plan.add and not plan.remove:
            return
        if not guild.me.guild_permissions.manage_roles:
            log.warning("Missing Manage Roles in guild %s; cannot update %s", guild.id, member)
            return

        to_add = [r for r in (guild.get_role(i) for i in plan.add) if r and r.is_assignable()]
        to_remove = [r for r in (guild.get_role(i) for i in plan.remove) if r and r.is_assignable()]
        skipped = (len(plan.add) - len(to_add)) + (len(plan.remove) - len(to_remove))
        if skipped:
            log.warning(
                "Guild %s: %d role(s) are missing or above the bot's top role; move the bot's role higher",
                guild.id,
                skipped,
            )
        try:
            if to_add:
                await member.add_roles(*to_add, reason="Joystick subscription")
            if to_remove:
                await member.remove_roles(*to_remove, reason="Joystick subscription changed or ended")
        except discord.HTTPException as exc:
            log.warning("Could not update roles for %s in %s: %s", member, guild.id, exc)
            return
        await self._log_role_change(guild.id, member, username, to_add, to_remove)

    async def _sync_all_linked(self, guild_id: int) -> None:
        guild = self.bot.get_guild(guild_id)
        if not guild:
            return
        for username, discord_id in list(self._link_index.get(guild_id, {}).items()):
            member = guild.get_member(discord_id)
            if member:
                await self._sync_member(guild, member, username)

    async def _reconcile(self, guild_id: int, *, force: bool = False) -> str:
        """Serialise reconciles per guild so a link-triggered check can't race the periodic one."""
        lock = self._reconcile_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            return await self._reconcile_locked(guild_id, force=force)

    async def _reconcile_locked(self, guild_id: int, *, force: bool = False) -> str:
        """Compare against Joystick's real subscriber list: removes expired subs, adds missed ones."""
        runtime = self._runtimes.get(guild_id)
        if not runtime:
            return "not connected"
        try:
            current = await runtime.installation.list_subscribers()
        except AuthError:
            runtime.last_reconcile_note = "failed: Joystick authorisation expired, run `joystick connect` again"
            return runtime.last_reconcile_note
        except JoystickError as exc:
            log.warning("Reconcile failed for guild %s: %s", guild_id, exc)
            runtime.last_reconcile_note = f"failed: {exc}"
            return runtime.last_reconcile_note

        conf = self.config.guild_from_id(guild_id)
        async with conf.subs() as subs:
            if not current and len(subs) >= 3 and not force:
                # An empty list after we knew several subscribers is far more likely an API
                # hiccup than everyone leaving at once. Don't strip roles over it.
                note = "skipped: Joystick returned 0 subscribers (use `joystick sync` to force)"
                log.warning("Guild %s: %s", guild_id, note)
                runtime.last_reconcile_note = note
                return note
            before = len(subs)
            new_state, added, expired = merge_subscribers(subs, current, int(time.time()))
            subs.clear()
            subs.update(new_state)
        for name in expired:
            self._seen_cache.pop((guild_id, name), None)
        if before != len(new_state):
            parts = [f"Subscriber count: {before} -> {len(new_state)}."]
            if added:
                parts.append("Added: " + humanize_list(sorted(added)) + ".")
            if expired:
                parts.append("Expired: " + humanize_list(sorted(expired)) + ".")
            await self._log_event(guild_id, " ".join(parts))

        await self._sync_all_linked(guild_id)
        runtime.last_reconcile = time.time()
        runtime.last_reconcile_note = f"ok: {len(current)} subscribers, +{len(added)} / -{len(expired)}"
        return runtime.last_reconcile_note

    async def _reconcile_loop(self, runtime: GuildRuntime) -> None:
        try:
            while True:
                try:
                    await asyncio.wait_for(runtime.wake.wait(), timeout=RECONCILE_EVERY_SECONDS)
                except asyncio.TimeoutError:
                    pass
                runtime.wake.clear()
                try:
                    await self._reconcile(runtime.guild_id)
                except Exception:
                    log.exception("Unexpected reconcile error in guild %s", runtime.guild_id)
                await asyncio.sleep(RECONCILE_MIN_GAP_SECONDS)
        except asyncio.CancelledError:
            raise

    # ================================================================== logging

    async def _log_event(self, guild_id: int, text: str) -> None:
        """Post a notice to the guild's log channel, if one is set."""
        channel_id = await self.config.guild_from_id(guild_id).log_channel()
        if not channel_id:
            return
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            log.warning("Guild %s: log channel %s was not found", guild_id, channel_id)
            return
        try:
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            log.warning("Could not post to log channel in guild %s: %s", guild_id, exc)

    async def _log_role_change(
        self,
        guild_id: int,
        member: discord.Member,
        username: Optional[str],
        added: List[discord.Role],
        removed: List[discord.Role],
    ) -> None:
        if not added and not removed:
            return
        parts = []
        if added:
            parts.append("added " + humanize_list([r.name for r in added]))
        if removed:
            parts.append("removed " + humanize_list([r.name for r in removed]))
        who = f"**{username}**" if username else "Unlinked member"
        name = getattr(member, "display_name", None) or str(member.id)
        await self._log_event(guild_id, f"Roles for {who} ({name}, <@{member.id}>): " + "; ".join(parts) + ".")

    # ================================================================== linking

    async def _complete_link(self, guild_id: int, username: str, code: str) -> None:
        pending = self._pending_links.get(code)
        now = time.time()
        if not pending or pending.guild_id != guild_id or pending.expires < now:
            if pending and pending.expires < now:
                self._pending_links.pop(code, None)
            return  # silently ignore: stray text in chat shouldn't produce replies
        self._pending_links.pop(code, None)

        conf = self.config.guild_from_id(guild_id)
        runtime = self._runtimes.get(guild_id)
        async with conf.links() as links:
            owner = next((uid for uid, name in links.items() if name == username), None)
            if owner is not None and owner != str(pending.user_id):
                await self._chat_reply(runtime, guild_id, f"@{username} that account is already linked to another Discord user.")
                return
            links[str(pending.user_id)] = username
        await self._reload_index(guild_id)
        await self._chat_reply(runtime, guild_id, f"@{username} linked! Check your Discord for confirmation.")

        user = self.bot.get_user(pending.user_id)
        guild = self.bot.get_guild(guild_id)
        if user:
            try:
                await user.send(
                    f"Linked your Discord account to Joystick user **{username}** in **{guild.name if guild else guild_id}**. "
                    "If that wasn't you, use `joystick unlink` and tell the server admins."
                )
            except discord.HTTPException:
                pass
        # If we don't already know this person as a subscriber, ask Joystick right now so a
        # subscriber we missed gets their role immediately instead of at the next scheduled sync.
        # (Known subscribers are already handled from our cache, so they cost no request.)
        if username not in await conf.subs():
            await self._reconcile(guild_id)
        await self._apply_username(guild_id, username)

    async def _chat_reply(self, runtime: Optional[GuildRuntime], guild_id: int, text: str) -> None:
        if not runtime or not await self.config.guild_from_id(guild_id).chat_replies():
            return
        try:
            await runtime.installation.send_chat(text)
        except JoystickError as exc:
            log.info("Could not post chat reply (is chat:write granted?): %s", exc)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        for username, discord_id in self._link_index.get(member.guild.id, {}).items():
            if discord_id == member.id:
                await self._sync_member(member.guild, member, username)
                break

    # ================================================================== commands: bot owner

    @commands.group(name="joystickset")
    @commands.is_owner()
    async def joystickset(self, ctx: commands.Context) -> None:
        """Bot-owner setup for the Joystick application shared by every server."""

    @joystickset.command(name="app")
    async def joystickset_app(
        self,
        ctx: commands.Context,
        client_id: str,
        client_secret: str,
        redirect_uri: str = DEFAULT_REDIRECT_URI,
    ) -> None:
        """Store your Joystick bot's Client ID, Client Secret and redirect URI.

        Create the bot (type: confidential) at joystick.tv, and register the redirect URI there
        exactly as given here. The default is `https://localhost/callback`.
        Your message is deleted right away because it contains the secret.
        """
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
        await self.config.client_id.set(client_id)
        await self.config.client_secret.set(client_secret)
        await self.config.redirect_uri.set(redirect_uri)
        await ctx.send(
            f"Saved. Redirect URI is {inline(redirect_uri)}; it must match the one registered on Joystick exactly. "
            "(I tried to delete your message since it held the secret; if it's still there, delete it yourself.)"
        )

    # ================================================================== commands: admins

    @commands.group(name="joystick")
    @commands.guild_only()
    async def joystick(self, ctx: commands.Context) -> None:
        """Joystick.tv subscriber roles."""

    @joystick.command(name="connect")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_connect(self, ctx: commands.Context) -> None:
        """Start authorising the bot for your Joystick channel (run this as the streamer)."""
        creds = await self.config.all()
        if not (creds["client_id"] and creds["client_secret"]):
            await ctx.send("The bot owner hasn't set the Joystick app yet (`joystickset app`).")
            return
        state = secrets.token_urlsafe(16)
        self._pending_auth[(ctx.guild.id, ctx.author.id)] = (state, time.time() + AUTH_STATE_TTL_SECONDS)
        url = build_authorize_url(creds["client_id"], creds["redirect_uri"], state)
        await ctx.send(
            "1. Open this link while logged in to Joystick as the streamer, and approve:\n"
            f"<{url}>\n"
            "2. You'll be redirected to an address that probably shows an error page; that's expected. "
            "Copy the **whole address** from your browser's address bar.\n"
            f"3. Run `{ctx.clean_prefix}joystick authcode <that address>` (I'll delete your message).\n"
            "The link is valid for 15 minutes."
        )

    @joystick.command(name="authcode")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_authcode(self, ctx: commands.Context, *, address_or_code: str) -> None:
        """Finish authorising: paste the redirected address (or just its code=... value)."""
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
        code, state = parse_auth_input(address_or_code)
        if not code:
            await ctx.send("I couldn't find a `code` in that. Paste the full address from the address bar.")
            return
        pending = self._pending_auth.get((ctx.guild.id, ctx.author.id))
        if state is not None and (not pending or pending[0] != state or pending[1] < time.time()):
            await ctx.send(f"That authorisation link is unknown or expired. Run `{ctx.clean_prefix}joystick connect` again.")
            return
        self._pending_auth.pop((ctx.guild.id, ctx.author.id), None)

        creds = await self.config.all()
        try:
            tokens = await exchange_code(self.session, creds["client_id"], creds["client_secret"], code, creds["redirect_uri"])
            installation = Installation(self.session, creds["client_id"], creds["client_secret"], tokens)
            identity = await installation.identity()
            if not isinstance(identity, dict):
                raise JoystickError(f"Unexpected identity response: {str(identity)[:200]}")

            conf = self.config.guild(ctx.guild)
            # Save installation.tokens, not `tokens`: they differ if a refresh happened just now.
            await conf.installation.set(installation.tokens.to_dict())
            await conf.channel_id.set(identity.get("channel_id"))
            await conf.channel_name.set(identity.get("username"))
            await self._start_runtime(ctx.guild.id)
        except AuthError:
            await ctx.send("Joystick rejected that code (codes expire after 10 minutes and work once). Run `joystick connect` again.")
            return
        except JoystickError as exc:
            await ctx.send(f"Couldn't finish connecting: {exc}")
            return
        except Exception as exc:
            log.exception("joystick authcode failed")
            frames = traceback.extract_tb(exc.__traceback__)[-4:]
            where = "\n".join(f"{os.path.basename(f.filename)}:{f.lineno} in {f.name}: {f.line}" for f in reversed(frames))
            await ctx.send(
                f"Couldn't finish connecting ({type(exc).__name__}: {exc}). The full details are in the bot's log.\n"
                + box(where)
            )
            return

        await ctx.send(
            f"Connected to Joystick channel **{identity.get('username')}**. "
            f"Next: map tiers to roles with `{ctx.clean_prefix}joystick tier set`, then members run `{ctx.clean_prefix}joystick link`."
        )

    @joystick.command(name="disconnect")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_disconnect(self, ctx: commands.Context) -> None:
        """Disconnect from Joystick and revoke the bot's access. Links and tier mappings are kept."""
        conf = self.config.guild(ctx.guild)
        installation = await conf.installation()
        await self._stop_runtime(ctx.guild.id)
        creds = await self.config.all()
        if installation and creds["client_id"]:
            await revoke(self.session, creds["client_id"], creds["client_secret"], installation["refresh_token"])
        await conf.installation.set({})
        await conf.channel_id.set(None)
        await conf.channel_name.set(None)
        await ctx.send("Disconnected. Existing roles are untouched until you reconnect.")

    @joystick.command(name="status")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_status(self, ctx: commands.Context) -> None:
        """Show connection state, link counts and the last sync result."""
        data = await self.config.guild(ctx.guild).all()
        runtime = self._runtimes.get(ctx.guild.id)
        lines = [
            f"Channel: {data['channel_name'] or 'not connected'}",
            f"Gateway: {runtime.state if runtime else 'not running'}",
            f"Last sync: {runtime.last_reconcile_note if runtime else 'n/a'}",
            f"Linked members: {len(data['links'])}",
            f"Known subscribers: {len(data['subs'])}",
        ]

        def role_label(role_id: Optional[int]) -> str:
            if not role_id:
                return "none"
            role = ctx.guild.get_role(role_id)
            if role is None:
                return f"(deleted role {role_id})"
            return role.name if role.is_assignable() else f"{role.name}  (!) I can't assign this role"

        lines.append("")
        lines.append(f"Base role (all subscribers): {role_label(data['base_role'])}")
        lines.append(f"Default role (unknown tier): {role_label(data['default_role'])}")
        if data["tier_roles"]:
            lines.append("Tier roles:")
            for tier, role_id in sorted(data["tier_roles"].items()):
                lines.append(f"  {tier} -> {role_label(role_id)}")
        else:
            lines.append("Tier roles: none set")
        log_channel = ctx.guild.get_channel(data["log_channel"]) if data["log_channel"] else None
        lines.append(f"Log channel: {log_channel.mention if log_channel else ('(missing channel)' if data['log_channel'] else 'none')}")
        if runtime and runtime.state == "auth_failed":
            lines.append(f"!! Authorisation lost. Run `{ctx.clean_prefix}joystick connect` again.")
        await ctx.send(box("\n".join(lines)), allowed_mentions=discord.AllowedMentions.none())

    @joystick.command(name="sync")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_sync(self, ctx: commands.Context) -> None:
        """Re-check every subscriber against Joystick now and fix roles."""
        async with ctx.typing():
            note = await self._reconcile(ctx.guild.id, force=True)
        await ctx.send(f"Sync {note}")

    @joystick.command(name="debug")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_debug(self, ctx: commands.Context) -> None:
        """Show raw recent subscription payloads (to see the exact tier field Joystick sends)."""
        buffer = self._debug.get(ctx.guild.id)
        if not buffer:
            await ctx.send("Nothing captured yet. Subscription events and chat lines from subscribers appear here.")
            return
        for page in pagify("\n\n".join(buffer), delims=["\n"], page_length=1800):
            await ctx.send(box(page, lang="json"))

    @joystick.command(name="logchannel")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_logchannel(self, ctx: commands.Context, channel: Optional[discord.TextChannel] = None) -> None:
        """Set the channel for subscriber count and role change notices. Omit the channel to turn them off."""
        if channel is not None and not channel.permissions_for(ctx.guild.me).send_messages:
            await ctx.send(f"I can't post in {channel.mention}. Give me Send Messages there first.", allowed_mentions=discord.AllowedMentions.none())
            return
        await self.config.guild(ctx.guild).log_channel.set(channel.id if channel else None)
        await ctx.send(
            f"Subscriber and role changes will be posted in {channel.mention}." if channel
            else "Change notices turned off.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @joystick.command(name="replies")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_replies(self, ctx: commands.Context, on_or_off: bool) -> None:
        """Turn the bot's 'linked!' replies in Joystick chat on or off."""
        await self.config.guild(ctx.guild).chat_replies.set(on_or_off)
        await ctx.send(f"Chat replies are now {'on' if on_or_off else 'off'}.")

    @joystick.command(name="unlinkuser")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_unlinkuser(self, ctx: commands.Context, member: discord.Member) -> None:
        """Remove a member's link and take their managed roles away."""
        await self._unlink(ctx.guild, member)
        await ctx.send(f"Unlinked {member.display_name}.")

    # ---------------------------------------------------------------- tiers

    @joystick.group(name="tier")
    @commands.admin_or_permissions(manage_guild=True)
    async def joystick_tier(self, ctx: commands.Context) -> None:
        """Map subscription tiers to Discord roles."""

    @joystick_tier.command(name="set")
    async def tier_set(self, ctx: commands.Context, tier: str, role: discord.Role) -> None:
        """Give `role` to subscribers of `tier`. Quote multi-word tiers: set "Tier 2" @Gold"""
        key = normalize_tier(tier)
        if not key:
            await ctx.send("That tier name is empty.")
            return
        async with self.config.guild(ctx.guild).tier_roles() as mapping:
            mapping[key] = role.id
        await self._after_mapping_change(ctx, role)
        await ctx.send(f"Tier {inline(key)} now gives {role.mention}.", allowed_mentions=discord.AllowedMentions.none())

    @joystick_tier.command(name="remove")
    async def tier_remove(self, ctx: commands.Context, tier: str) -> None:
        """Remove a tier mapping."""
        key = normalize_tier(tier)
        async with self.config.guild(ctx.guild).tier_roles() as mapping:
            removed = mapping.pop(key, None) if key else None
        await ctx.send("Removed." if removed else "That tier wasn't mapped.")
        self._wake(ctx.guild.id)

    @joystick_tier.command(name="default")
    async def tier_default(self, ctx: commands.Context, role: Optional[discord.Role] = None) -> None:
        """Role for subscribers whose tier is unknown or unmapped. Omit the role to clear it."""
        await self.config.guild(ctx.guild).default_role.set(role.id if role else None)
        if role:
            await self._after_mapping_change(ctx, role)
        await ctx.send(
            f"Default subscriber role: {role.mention}." if role else "Default subscriber role cleared.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @joystick_tier.command(name="base")
    async def tier_base(self, ctx: commands.Context, role: Optional[discord.Role] = None) -> None:
        """Role given to EVERY subscriber, on top of their tier role. Omit the role to clear it."""
        await self.config.guild(ctx.guild).base_role.set(role.id if role else None)
        if role:
            await self._after_mapping_change(ctx, role)
        await ctx.send(
            f"Every subscriber now gets {role.mention}." if role else "Base subscriber role cleared.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @joystick_tier.command(name="list")
    async def tier_list(self, ctx: commands.Context) -> None:
        """Show mappings, the default role, and tiers seen but not yet mapped."""
        data = await self.config.guild(ctx.guild).all()
        lines = []
        for tier, role_id in sorted(data["tier_roles"].items()):
            role = ctx.guild.get_role(role_id)
            lines.append(f"{inline(tier)} -> {role.mention if role else f'(deleted role {role_id})'}")
        default = ctx.guild.get_role(data["default_role"]) if data["default_role"] else None
        base = ctx.guild.get_role(data["base_role"]) if data["base_role"] else None
        lines.append(f"Base (all subscribers): {base.mention if base else 'none'}")
        lines.append(f"Default (unknown tier): {default.mention if default else 'none'}")
        unmapped = [t for t in data["seen_tiers"] if t not in data["tier_roles"]]
        if unmapped:
            lines.append(f"Seen but unmapped: {humanize_list([inline(t) for t in unmapped])}")
        await ctx.send("\n".join(lines) or "No tiers mapped yet.", allowed_mentions=discord.AllowedMentions.none())

    async def _after_mapping_change(self, ctx: commands.Context, role: discord.Role) -> None:
        if not role.is_assignable():
            await ctx.send(
                f"Warning: I can't assign {role.mention} (it's managed, or above my highest role). "
                "Drag my role above it in Server Settings > Roles.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        self._wake(ctx.guild.id)

    # ================================================================== commands: members

    @joystick.command(name="link")
    async def joystick_link(self, ctx: commands.Context) -> None:
        """Link your Discord account to your Joystick username (proved by typing a code in chat)."""
        runtime = self._runtimes.get(ctx.guild.id)
        if not runtime:
            await ctx.send("This server isn't connected to a Joystick channel yet.")
            return
        for old_code, pending in list(self._pending_links.items()):
            if pending.guild_id == ctx.guild.id and pending.user_id == ctx.author.id:
                del self._pending_links[old_code]
        code = new_link_code()
        self._pending_links[code] = PendingLink(ctx.guild.id, ctx.author.id, time.time() + LINK_TTL_SECONDS)
        channel_name = await self.config.guild(ctx.guild).channel_name()
        try:
            await ctx.author.send(
                f"To link your Joystick account, type this in **{channel_name}**'s Joystick chat "
                f"while logged in as yourself (valid {LINK_TTL_SECONDS // 60} minutes):\n`!link {code}`"
            )
        except discord.HTTPException:
            self._pending_links.pop(code, None)
            await ctx.send("I couldn't DM you. Enable DMs from server members and try again.")
            return
        await ctx.send("Check your DMs for your link code.")

    @joystick.command(name="unlink")
    async def joystick_unlink(self, ctx: commands.Context) -> None:
        """Remove your Joystick link and the roles it gave you."""
        await self._unlink(ctx.guild, ctx.author)
        await ctx.send("Unlinked.")

    @joystick.command(name="whoami")
    async def joystick_whoami(self, ctx: commands.Context) -> None:
        """Show which Joystick account you're linked to here."""
        links = await self.config.guild(ctx.guild).links()
        name = links.get(str(ctx.author.id))
        await ctx.send(f"Linked to Joystick user **{name}**." if name else "You aren't linked.")

    async def _unlink(self, guild: discord.Guild, member: discord.Member) -> None:
        async with self.config.guild(guild).links() as links:
            username = links.pop(str(member.id), None)
        await self._reload_index(guild.id)
        if username:
            self._seen_cache.pop((guild.id, username), None)
        # Take managed roles away: treat as "not a subscriber" by passing a name with no sub entry.
        conf = self.config.guild(guild)
        plan = plan_roles(
            is_subscriber=False,
            tier=None,
            tier_roles=await conf.tier_roles(),
            default_role=await conf.default_role(),
            base_role=await conf.base_role(),
            current_role_ids=[r.id for r in member.roles],
        )
        roles = [r for r in (guild.get_role(i) for i in plan.remove) if r and r.is_assignable()]
        if roles:
            try:
                await member.remove_roles(*roles, reason="Joystick link removed")
            except discord.HTTPException as exc:
                log.warning("Could not remove roles on unlink: %s", exc)
                return
            await self._log_role_change(guild.id, member, username, [], roles)
