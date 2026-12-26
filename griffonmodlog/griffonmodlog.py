"""GriffonModLog: a rework of ExtendedModLog.

Adds split log channels (messages / server joins) and permanent named invites
that are tracked so join and leave embeds show where a member came from.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Dict, List, Optional

import discord
from redbot.core import Config, commands, modlog
from redbot.core.bot import Red

from .events import EventMixin
from .settings import (
    DEFAULT_EVENTS,
    EVENT_NAMES,
    JOIN_LOG_EVENTS,
    MESSAGE_LOG_EVENTS,
    default_events,
)
from .util import EVENT_COLORS

GROUP_ALIASES = {
    "messages": MESSAGE_LOG_EVENTS,
    "message": MESSAGE_LOG_EVENTS,
    "message_log": MESSAGE_LOG_EVENTS,
    "message_logs": MESSAGE_LOG_EVENTS,
    "joins": JOIN_LOG_EVENTS,
    "join": JOIN_LOG_EVENTS,
    "join_log": JOIN_LOG_EVENTS,
    "join_logs": JOIN_LOG_EVENTS,
    "server_joins": JOIN_LOG_EVENTS,
    "all": EVENT_NAMES,
}


def expand_events(name: str) -> List[str]:
    key = name.strip().lower()
    if key in GROUP_ALIASES:
        return list(GROUP_ALIASES[key])
    if key in DEFAULT_EVENTS:
        return [key]
    raise commands.BadArgument(
        f"`{name}` is not a known event. Use an event name, `messages`, `joins`, or `all`."
    )


class GriffonModLog(EventMixin, commands.Cog):
    """Log server changes. Rework of ExtendedModLog."""

    __author__ = ["griffon551 (rework of ExtendedModLog by RePulsR and TrustyJAID)"]
    __version__ = "1.0.0"

    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=154457677896, force_registration=True)
        self.config.register_guild(
            events=default_events(),
            named_invites={},
            invite_uses={},
            member_invites={},
            ignored_channels=[],
            ignored_users=[],
        )
        self._ban_cache: Dict[int, List[int]] = {}
        self._allowed_mentions = discord.AllowedMentions.none()
        self._invite_loop.start()

    def format_help_for_context(self, ctx: commands.Context) -> str:
        pre = super().format_help_for_context(ctx)
        return f"{pre}\n\nCog Version: {self.__version__}"

    async def cog_unload(self) -> None:
        self._invite_loop.cancel()

    async def red_delete_data_for_user(self, *, requester, user_id: int) -> None:
        for guild in self.bot.guilds:
            async with self.config.guild(guild).member_invites() as data:
                data.pop(str(user_id), None)

    # ------------------------------------------------------------------
    # Settings helpers
    # ------------------------------------------------------------------
    async def event_settings(self, guild: discord.Guild, event: str) -> dict:
        data = await self.config.guild(guild).events.get_raw(event, default=None)
        merged = copy.deepcopy(DEFAULT_EVENTS[event])
        if isinstance(data, dict):
            merged.update(data)
        return merged

    async def set_event_value(self, guild: discord.Guild, event: str, key: str, value) -> None:
        await self.config.guild(guild).events.set_raw(event, key, value=value)

    async def event_colour(self, guild: discord.Guild, event: str) -> discord.Colour:
        if event in EVENT_COLORS:
            return discord.Colour(EVENT_COLORS[event])
        try:
            if guild.text_channels:
                return await self.bot.get_embed_colour(guild.text_channels[0])
        except Exception:
            pass
        return discord.Colour.blurple()

    async def make_embed(
        self,
        guild: discord.Guild,
        event: str,
        settings: dict,
        title: Optional[str] = None,
        description: Optional[str] = None,
        timestamp: Optional[datetime] = None,
    ) -> discord.Embed:
        colour = settings.get("colour")
        if colour:
            col = discord.Colour(int(colour))
        else:
            col = await self.event_colour(guild, event)
        embed = discord.Embed(
            title=None,
            description=description,
            colour=col,
            timestamp=timestamp or datetime.now(timezone.utc),
        )
        if title:
            emoji = settings.get("emoji") or ""
            embed.set_author(
                name=f"{emoji} {title}".strip(),
                icon_url=guild.icon.url if guild.icon else None,
            )
        return embed

    def _event_channel(self, guild: discord.Guild, settings: dict):
        channel_id = settings.get("channel")
        if not channel_id:
            return None
        return guild.get_channel(int(channel_id))

    async def send_log(
        self,
        guild: discord.Guild,
        event: str,
        settings: dict,
        embed: Optional[discord.Embed] = None,
        text: str = "",
    ) -> None:
        if not settings.get("enabled"):
            return
        channel = self._event_channel(guild, settings)
        if channel is None:
            try:
                channel = await modlog.get_modlog_channel(guild)
            except RuntimeError:
                return
        if not isinstance(channel, discord.TextChannel):
            return
        perms = channel.permissions_for(guild.me)
        if not perms.send_messages:
            return
        try:
            if embed is not None and settings.get("embed", True) and perms.embed_links:
                await channel.send(embed=embed, allowed_mentions=self._allowed_mentions)
            elif text:
                await channel.send(text[:2000], allowed_mentions=self._allowed_mentions)
            elif embed is not None:
                await channel.send(embed.description or "", allowed_mentions=self._allowed_mentions)
        except (discord.Forbidden, discord.HTTPException):
            pass

    async def find_audit(
        self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: Optional[int] = None,
        channel_id: Optional[int] = None,
        minutes: int = 2,
    ):
        """Return the newest matching audit log entry within `minutes`, or None."""
        if guild.me is None or not guild.me.guild_permissions.view_audit_log:
            return None
        cutoff = datetime.now(timezone.utc).timestamp() - minutes * 60
        try:
            async for entry in guild.audit_logs(limit=10, action=action):
                if entry.created_at.timestamp() < cutoff:
                    continue
                if channel_id is not None and action is discord.AuditLogAction.message_delete:
                    extra = getattr(entry, "extra", None)
                    extra_channel = getattr(extra, "channel", None)
                    if extra_channel is None or extra_channel.id != channel_id:
                        continue
                    return entry
                if target_id is None or getattr(entry.target, "id", None) == target_id:
                    return entry
        except (discord.Forbidden, discord.HTTPException):
            return None
        return None

    async def is_ignored_user(self, guild: discord.Guild, user) -> bool:
        if user is None:
            return False
        return user.id in await self.config.guild(guild).ignored_users()

    async def is_ignored_channel(self, guild: discord.Guild, channel) -> bool:
        if channel is None:
            return False
        ignored = await self.config.guild(guild).ignored_channels()
        ids = {getattr(channel, "id", channel)}
        parent = getattr(channel, "parent_id", None)
        if parent:
            ids.add(parent)
        return bool(ids & set(ignored))

    def _fmt(self, dt: Optional[datetime], style: str = "R") -> str:
        if not dt:
            return "Unknown"
        return discord.utils.format_dt(dt, style)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    @commands.group(name="gmodlog", aliases=["griffonmodlog"], invoke_without_command=True)
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def _gmodlog(self, ctx: commands.Context) -> None:
        """Show or change GriffonModLog settings for this server."""
        await ctx.send(await self._settings_text(ctx.guild))

    async def _settings_text(self, guild: discord.Guild) -> str:
        events = await self.config.guild(guild).events()
        lines = ["**GriffonModLog settings**"]
        for event in EVENT_NAMES:
            ev = events.get(event, {})
            state = "on" if ev.get("enabled") else "off"
            channel_id = ev.get("channel")
            ch = guild.get_channel(int(channel_id)) if channel_id else None
            channel = ch.mention if ch else "core modlog"
            lines.append(f"`{event}`: {state} -> {channel}")
        named = await self.config.guild(guild).named_invites()
        lines.append(f"Named invites: {len(named)}")
        return "\n".join(lines)[:2000]

    @_gmodlog.command(name="settings")
    async def settings_cmd(self, ctx: commands.Context) -> None:
        """Show current log channels and toggles."""
        await ctx.send(await self._settings_text(ctx.guild))

    @_gmodlog.command(name="setchannel")
    async def setchannel(self, ctx: commands.Context, event: str, channel: discord.TextChannel) -> None:
        """Set the log channel for an event or group and turn it on.

        Groups: `messages` (message_edit, message_delete, thread_change, thread_delete)
        and `joins` (user_join, user_left, invite_created, invite_deleted).
        """
        events = expand_events(event)
        for ev in events:
            await self.set_event_value(ctx.guild, ev, "channel", channel.id)
            await self.set_event_value(ctx.guild, ev, "enabled", True)
        await ctx.send(f"Set {', '.join(f'`{e}`' for e in events)} to log in {channel.mention} and turned them on.")

    @_gmodlog.command(name="toggle")
    async def toggle(self, ctx: commands.Context, event: str, enabled: Optional[bool] = None) -> None:
        """Turn an event or group on or off. Leave out true/false to flip it."""
        events = expand_events(event)
        result = []
        for ev in events:
            settings = await self.event_settings(ctx.guild, ev)
            new_state = (not settings.get("enabled")) if enabled is None else enabled
            await self.set_event_value(ctx.guild, ev, "enabled", new_state)
            result.append(f"`{ev}`: {'on' if new_state else 'off'}")
        await ctx.send("\n".join(result))

    @_gmodlog.command(name="embeds")
    async def embeds_cmd(self, ctx: commands.Context, event: str, enabled: Optional[bool] = None) -> None:
        """Use embeds (true) or plain text (false) for an event or group."""
        events = expand_events(event)
        new_state = enabled
        for ev in events:
            settings = await self.event_settings(ctx.guild, ev)
            new_state = (not settings.get("embed", True)) if enabled is None else enabled
            await self.set_event_value(ctx.guild, ev, "embed", new_state)
        await ctx.send(f"Embeds set to {'on' if new_state else 'off'} for {', '.join(events)}.")

    @_gmodlog.command(name="bots")
    async def bots_cmd(self, ctx: commands.Context, event: str, enabled: Optional[bool] = None) -> None:
        """Include bot activity for message_edit, message_delete, user_change or voice_change."""
        if event not in ("message_edit", "message_delete", "user_change", "voice_change"):
            raise commands.BadArgument("`event` must be message_edit, message_delete, user_change or voice_change.")
        settings = await self.event_settings(ctx.guild, event)
        new_state = (not settings.get("bots", False)) if enabled is None else enabled
        await self.set_event_value(ctx.guild, event, "bots", new_state)
        await ctx.send(f"`{event}` bot logging is now {'on' if new_state else 'off'}.")

    @_gmodlog.command(name="commandlevel")
    async def commandlevel(self, ctx: commands.Context, *levels: str) -> None:
        """Set which command privilege levels commands_used logs, for example: MOD ADMIN."""
        valid = {"NONE", "USER", "MOD", "ADMIN", "GUILD_OWNER", "BOT_OWNER"}
        parsed = [level.strip().upper() for level in levels]
        if not parsed or any(level not in valid for level in parsed):
            raise commands.BadArgument(f"Choose from: {', '.join(sorted(valid))}.")
        await self.set_event_value(ctx.guild, "commands_used", "privs", parsed)
        await ctx.send(f"commands_used will log: {', '.join(parsed)}.")

    @_gmodlog.group(name="ignore")
    async def ignore(self, ctx: commands.Context) -> None:
        """Ignore channels or users in logs."""

    @ignore.command(name="channel")
    async def ignore_channel(self, ctx: commands.Context, channel: discord.abc.GuildChannel) -> None:
        async with self.config.guild(ctx.guild).ignored_channels() as ignored:
            if channel.id in ignored:
                return await ctx.send("That channel is already ignored.")
            ignored.append(channel.id)
        await ctx.send(f"Ignoring {channel.mention}.")

    @ignore.command(name="user")
    async def ignore_user(self, ctx: commands.Context, user: discord.Member) -> None:
        async with self.config.guild(ctx.guild).ignored_users() as ignored:
            if user.id in ignored:
                return await ctx.send("That user is already ignored.")
            ignored.append(user.id)
        await ctx.send(f"Ignoring {user}.")

    @_gmodlog.group(name="unignore")
    async def unignore(self, ctx: commands.Context) -> None:
        """Remove a channel or user from the ignore list."""

    @unignore.command(name="channel")
    async def unignore_channel(self, ctx: commands.Context, channel: discord.abc.GuildChannel) -> None:
        async with self.config.guild(ctx.guild).ignored_channels() as ignored:
            if channel.id not in ignored:
                return await ctx.send("That channel is not ignored.")
            ignored.remove(channel.id)
        await ctx.send(f"No longer ignoring {channel.mention}.")

    @unignore.command(name="user")
    async def unignore_user(self, ctx: commands.Context, user: discord.Member) -> None:
        async with self.config.guild(ctx.guild).ignored_users() as ignored:
            if user.id not in ignored:
                return await ctx.send("That user is not ignored.")
            ignored.remove(user.id)
        await ctx.send(f"No longer ignoring {user}.")

    # ------------------------------------------------------------------
    # Named invites
    # ------------------------------------------------------------------
    @_gmodlog.group(name="invites", invoke_without_command=True)
    async def invites(self, ctx: commands.Context) -> None:
        """Manage permanent named invites used to track where members join from."""
        await ctx.send_help(ctx.command)

    @invites.command(name="add")
    async def invites_add(self, ctx: commands.Context, channel: discord.TextChannel, *, name: str) -> None:
        """Create a permanent invite to a channel and give it a name."""
        name = name.strip()
        if not name or len(name) > 80:
            raise commands.BadArgument("Give the invite a name of 1 to 80 characters.")
        named = await self.config.guild(ctx.guild).named_invites()
        if any(info.get("name", "").lower() == name.lower() for info in named.values()):
            raise commands.BadArgument(f"A named invite called `{name}` already exists.")
        await self._ensure_snapshot(ctx.guild)
        try:
            invite = await channel.create_invite(
                max_age=0, max_uses=0, unique=True, reason=f"Named invite '{name}' created by {ctx.author}"
            )
        except discord.Forbidden:
            return await ctx.send("I need the Manage Server permission to create invites.")
        except discord.HTTPException as exc:
            return await ctx.send(f"Discord did not create the invite: {exc}")
        entry = {
            "name": name,
            "url": invite.url,
            "channel_id": channel.id,
            "inviter_id": ctx.author.id,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        async with self.config.guild(ctx.guild).named_invites() as data:
            data[invite.code] = entry
        async with self.config.guild(ctx.guild).invite_uses() as uses:
            uses[invite.code] = invite.uses or 0
        await ctx.send(f"Created permanent invite **{name}** for {channel.mention}: {invite.url}")

    @invites.command(name="list")
    async def invites_list(self, ctx: commands.Context, channel: Optional[discord.TextChannel] = None) -> None:
        """List named invites, optionally only for one channel."""
        named = await self.config.guild(ctx.guild).named_invites()
        uses = await self.config.guild(ctx.guild).invite_uses()
        rows = []
        for code, info in sorted(named.items(), key=lambda item: item[1].get("name", "").lower()):
            if channel is not None and int(info.get("channel_id", 0)) != channel.id:
                continue
            ch = ctx.guild.get_channel(int(info.get("channel_id", 0)))
            ch_text = ch.mention if ch else "deleted channel"
            inviter = ctx.guild.get_member(int(info.get("inviter_id", 0)))
            inviter_text = str(inviter) if inviter else "unknown"
            rows.append(
                f"**{info.get('name', 'Unnamed')}** (`{code}`) - {info.get('url', '')}\n"
                f"  channel: {ch_text}, created by: {inviter_text}, uses: {uses.get(code, 0)}"
            )
        if not rows:
            return await ctx.send("No named invites yet. Use `invites add <channel> <name>`.")
        await ctx.send("\n".join(rows)[:2000])

    async def _find_named(self, guild: discord.Guild, query: str):
        named = await self.config.guild(guild).named_invites()
        if query in named:
            return query, named[query]
        for code, info in named.items():
            if info.get("name", "").lower() == query.lower():
                return code, info
        return None, None

    @invites.command(name="remove")
    async def invites_remove(self, ctx: commands.Context, *, name_or_code: str) -> None:
        """Stop tracking a named invite. The Discord invite stays active."""
        code, info = await self._find_named(ctx.guild, name_or_code.strip())
        if code is None:
            raise commands.BadArgument("No named invite has that name or code.")
        async with self.config.guild(ctx.guild).named_invites() as data:
            data.pop(code, None)
        await ctx.send(f"Stopped tracking **{info.get('name')}** (`{code}`). The invite itself still works.")

    @invites.command(name="revoke")
    async def invites_revoke(self, ctx: commands.Context, *, name_or_code: str) -> None:
        """Delete a named invite on Discord and stop tracking it."""
        code, info = await self._find_named(ctx.guild, name_or_code.strip())
        if code is None:
            raise commands.BadArgument("No named invite has that name or code.")
        try:
            invite = await self.bot.fetch_invite(code)
            await invite.delete(reason=f"Named invite '{info.get('name')}' revoked by {ctx.author}")
        except discord.NotFound:
            pass
        except (discord.Forbidden, discord.HTTPException) as exc:
            return await ctx.send(f"Could not delete the invite on Discord: {exc}")
        async with self.config.guild(ctx.guild).named_invites() as data:
            data.pop(code, None)
        async with self.config.guild(ctx.guild).invite_uses() as uses:
            uses.pop(code, None)
        await ctx.send(f"Revoked **{info.get('name')}** (`{code}`).")
