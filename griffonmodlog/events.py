"""Event listeners for GriffonModLog."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Optional

import discord
from discord.ext import tasks
from red_commons.logging import getLogger
from redbot.core import commands

from .util import format_duration, invite_deltas, pick_used_invite

logger = getLogger("red.griffonmodlog")

KICK_ACTION = getattr(discord.AuditLogAction, "kick", None) or getattr(discord.AuditLogAction, "member_kick")


def _ts(dt: Optional[datetime], style: str = "R") -> str:
    if not dt:
        return "Unknown"
    return discord.utils.format_dt(dt, style)


class EventMixin:
    """All log listeners. Mixed into GriffonModLog before commands.Cog."""

    # ------------------------------------------------------------------
    # Invite snapshot and join matching
    # ------------------------------------------------------------------
    async def _ensure_snapshot(self, guild: discord.Guild) -> dict:
        """Seed the invite use snapshot if it is still empty."""
        uses = dict(await self.config.guild(guild).invite_uses())
        if uses or guild.me is None or not guild.me.guild_permissions.manage_guild:
            return uses
        try:
            invites = await guild.invites()
        except (discord.Forbidden, discord.HTTPException):
            return uses
        if invites:
            snapshot = {inv.code: inv.uses or 0 for inv in invites}
            async with self.config.guild(guild).invite_uses() as data:
                data.clear()
                data.update(snapshot)
            return snapshot
        return uses

    async def refresh_invite_snapshot(self, guild: discord.Guild) -> None:
        if guild.me is None or not guild.me.guild_permissions.manage_guild:
            return
        try:
            invites = await guild.invites()
        except (discord.Forbidden, discord.HTTPException):
            return
        snapshot = {inv.code: inv.uses or 0 for inv in invites}
        async with self.config.guild(guild).invite_uses() as data:
            data.clear()
            data.update(snapshot)

    async def _match_join_invite(self, guild: discord.Guild, member: discord.Member) -> dict:
        """Find which invite the member used, save the join record, return its info."""
        matched = None
        me = guild.me
        if me is not None and me.guild_permissions.manage_guild:
            await self._ensure_snapshot(guild)
            try:
                current = await guild.invites()
            except (discord.Forbidden, discord.HTTPException):
                current = []
            old = dict(await self.config.guild(guild).invite_uses())
            named = await self.config.guild(guild).named_invites()
            deltas = invite_deltas(old, [(inv.code, inv.uses or 0) for inv in current])
            code = pick_used_invite(deltas, named.keys())
            if code:
                matched = next((inv for inv in current if inv.code == code), None)
            if current or not old:
                async with self.config.guild(guild).invite_uses() as uses:
                    uses.clear()
                    uses.update({inv.code: inv.uses or 0 for inv in current})
        else:
            named = await self.config.guild(guild).named_invites()

        inviter = matched.inviter if matched is not None else None
        if inviter is None and me is not None and me.guild_permissions.view_audit_log:
            action = None
            if member.bot:
                action = discord.AuditLogAction.bot_add
            if action is not None:
                entry = await self.find_audit(guild, action, member.id)
                if entry:
                    inviter = entry.user

        info = {
            "invite_code": matched.code if matched else None,
            "invite_url": matched.url if matched else None,
            "invite_name": None,
            "inviter_id": inviter.id if inviter else None,
            "inviter_name": str(inviter) if inviter else None,
        }
        if matched is not None:
            named_info = named.get(matched.code)
            if named_info:
                info["invite_name"] = named_info.get("name")
                if inviter is None and named_info.get("inviter_id"):
                    creator = guild.get_member(int(named_info["inviter_id"]))
                    if creator is not None:
                        info["inviter_id"] = creator.id
                        info["inviter_name"] = str(creator)

        joined = member.joined_at or datetime.now(timezone.utc)
        record = dict(info)
        record["joined_at"] = joined.isoformat()
        async with self.config.guild(guild).member_invites() as data:
            data[str(member.id)] = record
        return info

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        guild = member.guild
        try:
            info = await self._match_join_invite(guild, member)
        except Exception:
            logger.exception("Could not match invite for %s in %s", member, guild)
            info = {"invite_code": None, "invite_url": None, "invite_name": None,
                    "inviter_id": None, "inviter_name": None}
        settings = await self.event_settings(guild, "user_join")
        if not settings.get("enabled"):
            return
        if await self.is_ignored_user(guild, member):
            return
        joined = member.joined_at or datetime.now(timezone.utc)
        embed = await self.make_embed(
            guild, "user_join", settings,
            title=f"{member} joined the server", timestamp=joined,
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Joined", value=member.mention)
        embed.add_field(name="Username", value=str(member))
        embed.add_field(name="User ID", value=f"`{member.id}`")
        embed.add_field(
            name="Account Created",
            value=f"{_ts(member.created_at, 'D')} ({_ts(member.created_at, 'R')})",
        )
        embed.add_field(name="Invited By", value=info["inviter_name"] or "Unknown")
        embed.add_field(name="Invite Link", value=info["invite_url"] or "Unknown")
        invite_name = info["invite_name"] or ("Unnamed invite" if info["invite_url"] else "Unknown")
        embed.add_field(name="Invite Name", value=invite_name)
        text = (
            f"{settings.get('emoji', '')} **{member}** (`{member.id}`) joined. "
            f"Invite: {info['invite_url'] or 'Unknown'} ({invite_name}), "
            f"invited by {info['inviter_name'] or 'Unknown'}."
        )
        await self.send_log(guild, "user_join", settings, embed, text)

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, member: discord.User) -> None:
        self._ban_cache.setdefault(guild.id, []).append(member.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        guild = member.guild
        await asyncio.sleep(3)
        banned = member.id in self._ban_cache.get(guild.id, [])
        if banned:
            if guild.id in self._ban_cache:
                try:
                    self._ban_cache[guild.id].remove(member.id)
                except ValueError:
                    pass
            async with self.config.guild(guild).member_invites() as data:
                data.pop(str(member.id), None)
            return
        async with self.config.guild(guild).member_invites() as data:
            record = data.pop(str(member.id), None)
        settings = await self.event_settings(guild, "user_left")
        if not settings.get("enabled"):
            return
        if await self.is_ignored_user(guild, member):
            return
        now = datetime.now(timezone.utc)
        joined_dt = None
        if record and record.get("joined_at"):
            try:
                joined_dt = datetime.fromisoformat(record["joined_at"])
            except ValueError:
                joined_dt = None
        if joined_dt is None:
            joined_dt = member.joined_at
        if joined_dt is not None and joined_dt.tzinfo is None:
            joined_dt = joined_dt.replace(tzinfo=timezone.utc)
        duration = format_duration((now - joined_dt).total_seconds()) if joined_dt else "Unknown"
        kick_entry = await self.find_audit(guild, KICK_ACTION, member.id)

        embed = await self.make_embed(guild, "user_left", settings, title=f"{member} left the server", timestamp=now)
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Left", value=member.mention)
        embed.add_field(name="Username", value=str(member))
        embed.add_field(name="User ID", value=f"`{member.id}`")
        embed.add_field(name="Joined", value=_ts(joined_dt, "D") if joined_dt else "Unknown")
        embed.add_field(name="Time in Server", value=duration)
        invite_url = record.get("invite_url") if record else None
        invite_name = record.get("invite_name") if record else None
        if not invite_name:
            invite_name = "Unnamed invite" if invite_url else "Unknown"
        embed.add_field(name="Invite Link", value=invite_url or "Unknown")
        embed.add_field(name="Invite Name", value=invite_name)
        embed.add_field(name="Invited By", value=(record or {}).get("inviter_name") or "Unknown")
        if kick_entry is not None and kick_entry.user:
            embed.add_field(name="Kicked By", value=kick_entry.user.mention)
            if kick_entry.reason:
                embed.add_field(name="Reason", value=kick_entry.reason[:1024])
        text = (
            f"{settings.get('emoji', '')} **{member}** (`{member.id}`) left. "
            f"Time in server: {duration}. Invite: {invite_url or 'Unknown'} ({invite_name})."
        )
        if kick_entry is not None and kick_entry.user:
            text += f" Kicked by {kick_entry.user}."
        await self.send_log(guild, "user_left", settings, embed, text)

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        if invite.guild is None:
            return
        guild = invite.guild if isinstance(invite.guild, discord.Guild) else self.bot.get_guild(invite.guild.id)
        if guild is None:
            return
        async with self.config.guild(guild).invite_uses() as uses:
            uses.setdefault(invite.code, invite.uses or 0)
        settings = await self.event_settings(guild, "invite_created")
        if not settings.get("enabled"):
            return
        channel = getattr(invite, "channel", None)
        embed = await self.make_embed(
            guild, "invite_created", settings,
            title="Invite created", timestamp=invite.created_at or datetime.now(timezone.utc),
        )
        embed.add_field(name="Code", value=f"`{invite.code}`")
        embed.add_field(name="Link", value=invite.url)
        embed.add_field(name="Channel", value=channel.mention if channel else "Unknown")
        embed.add_field(name="Inviter", value=str(invite.inviter) if invite.inviter else "Unknown")
        embed.add_field(name="Max Uses", value=str(invite.max_uses) if invite.max_uses else "Unlimited")
        embed.add_field(
            name="Max Age",
            value=format_duration(invite.max_age) if invite.max_age else "Never expires",
        )
        embed.add_field(name="Temporary", value="Yes" if invite.temporary else "No")
        text = f"Invite created: {invite.url} by {invite.inviter or 'Unknown'} in {channel.mention if channel else 'unknown channel'}."
        await self.send_log(guild, "invite_created", settings, embed, text)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        if invite.guild is None:
            return
        guild = invite.guild if isinstance(invite.guild, discord.Guild) else self.bot.get_guild(invite.guild.id)
        if guild is None:
            return
        async with self.config.guild(guild).invite_uses() as uses:
            uses.pop(invite.code, None)
        async with self.config.guild(guild).named_invites() as named:
            named_info = named.pop(invite.code, None)
        settings = await self.event_settings(guild, "invite_deleted")
        if not settings.get("enabled"):
            return
        channel = getattr(invite, "channel", None)
        name = named_info.get("name") if named_info else None
        title = f"Invite deleted: {name}" if name else "Invite deleted"
        embed = await self.make_embed(guild, "invite_deleted", settings, title=title)
        embed.add_field(name="Code", value=f"`{invite.code}`")
        embed.add_field(name="Invite Name", value=name or "Not a named invite")
        embed.add_field(name="Channel", value=channel.mention if channel else "Unknown")
        embed.add_field(name="Inviter", value=str(invite.inviter) if invite.inviter else "Unknown")
        embed.add_field(name="Uses", value=str(invite.uses or 0))
        text = f"Invite deleted: {invite.code}" + (f" ({name})" if name else "") + "."
        await self.send_log(guild, "invite_deleted", settings, embed, text)

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        guild = before.guild
        if guild is None or isinstance(before.channel, (discord.DMChannel, discord.GroupChannel)):
            return
        settings = await self.event_settings(guild, "message_edit")
        if not settings.get("enabled"):
            return
        if before.author.bot and not settings.get("bots"):
            return
        if before.content == after.content:
            return
        if await self.is_ignored_user(guild, before.author):
            return
        if await self.is_ignored_channel(guild, before.channel):
            return
        embed = await self.make_embed(
            guild, "message_edit", settings,
            title="Message edited", timestamp=after.edited_at or datetime.now(timezone.utc),
        )
        embed.add_field(name="Author", value=f"{before.author.mention} ({before.author})")
        embed.add_field(name="Channel", value=before.channel.mention)
        embed.add_field(name="Message", value=f"[Jump to message]({after.jump_url})")
        embed.add_field(name="Before", value=(before.content or "(empty)")[:1024], inline=False)
        embed.add_field(name="After", value=(after.content or "(empty)")[:1024], inline=False)
        text = (
            f"**{before.author}** edited a message in {before.channel.mention}: "
            f"{before.content[:400]!r} -> {after.content[:400]!r} {after.jump_url}"
        )
        await self.send_log(guild, "message_edit", settings, embed, text)

    async def _log_message_delete(
        self,
        guild: discord.Guild,
        channel_id: int,
        message: Optional[discord.Message],
        check_audit: bool = True,
    ) -> None:
        settings = await self.event_settings(guild, "message_delete")
        if not settings.get("enabled"):
            return
        if message is None and settings.get("cached_only", False):
            return
        msg_channel = message.channel if message is not None else guild.get_channel(channel_id)
        if await self.is_ignored_channel(guild, msg_channel):
            return
        author = message.author if message is not None else None
        if author is not None:
            if author.bot and not settings.get("bots"):
                return
            if await self.is_ignored_user(guild, author):
                return
            if settings.get("ignore_commands"):
                try:
                    ctx = await self.bot.get_context(message)
                    if ctx.valid:
                        return
                except Exception:
                    pass
        entry = None
        if check_audit:
            entry = await self.find_audit(
                guild, discord.AuditLogAction.message_delete, channel_id=channel_id
            )
        embed = await self.make_embed(guild, "message_delete", settings, title="Message deleted")
        if author is not None:
            embed.add_field(name="Author", value=f"{author.mention} ({author})")
        else:
            embed.add_field(name="Author", value="Unknown (message was not cached)")
        embed.add_field(name="Channel", value=msg_channel.mention if msg_channel else f"`{channel_id}`")
        if message is not None:
            embed.add_field(name="Sent", value=_ts(message.created_at, "f"))
            embed.add_field(name="Content", value=(message.content or "(no text)")[:1024], inline=False)
        if entry is not None and entry.user:
            embed.add_field(name="Deleted By", value=entry.user.mention)
            if entry.reason:
                embed.add_field(name="Reason", value=entry.reason[:1024])
        author_text = f"**{author}**" if author else "an unknown user"
        content_text = f": {message.content[:500]!r}" if message is not None and message.content else ""
        text = f"{settings.get('emoji', '')} {author_text} message deleted in {msg_channel.mention if msg_channel else channel_id}{content_text}"
        await self.send_log(guild, "message_delete", settings, embed, text)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        await self._log_message_delete(guild, payload.channel_id, payload.cached_message)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        settings = await self.event_settings(guild, "message_delete")
        if not settings.get("enabled") or not settings.get("bulk_enabled", True):
            return
        msg_channel = guild.get_channel(payload.channel_id)
        if await self.is_ignored_channel(guild, msg_channel):
            return
        embed = await self.make_embed(guild, "message_delete", settings, title="Bulk message delete")
        embed.add_field(name="Channel", value=msg_channel.mention if msg_channel else f"`{payload.channel_id}`")
        embed.add_field(name="Messages Deleted", value=str(len(payload.message_ids)))
        text = f"{settings.get('emoji', '')} {len(payload.message_ids)} messages deleted in {msg_channel.mention if msg_channel else payload.channel_id}."
        await self.send_log(guild, "message_delete", settings, embed, text)
        if settings.get("bulk_individual"):
            for message in payload.cached_messages:
                await self._log_message_delete(guild, payload.channel_id, message, check_audit=False)

    # ------------------------------------------------------------------
    # Threads
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread) -> None:
        guild = thread.guild
        settings = await self.event_settings(guild, "thread_create")
        if not settings.get("enabled") or await self.is_ignored_channel(guild, thread):
            return
        entry = await self.find_audit(guild, discord.AuditLogAction.thread_create, thread.id)
        owner = thread.owner
        embed = await self.make_embed(guild, "thread_create", settings, title="Thread created", timestamp=thread.created_at)
        embed.add_field(name="Thread", value=thread.mention)
        embed.add_field(name="Name", value=thread.name)
        embed.add_field(name="Parent", value=thread.parent.mention if thread.parent else "Unknown")
        embed.add_field(name="Owner", value=str(owner) if owner else "Unknown")
        if entry is not None:
            embed.add_field(name="Created By", value=str(entry.user) if entry.user else "Unknown")
        await self.send_log(guild, "thread_create", settings, embed, f"Thread created: {thread.mention} ({thread.name}).")

    @commands.Cog.listener()
    async def on_thread_update(self, before: discord.Thread, after: discord.Thread) -> None:
        guild = before.guild
        settings = await self.event_settings(guild, "thread_change")
        if not settings.get("enabled") or await self.is_ignored_channel(guild, before):
            return
        changes = []
        if before.name != after.name:
            changes.append(f"**Name:** {before.name} -> {after.name}")
        if before.archived != after.archived:
            changes.append(f"**Archived:** {before.archived} -> {after.archived}")
        if before.locked != after.locked:
            changes.append(f"**Locked:** {before.locked} -> {after.locked}")
        if before.slowmode_delay != after.slowmode_delay:
            changes.append(f"**Slowmode:** {before.slowmode_delay}s -> {after.slowmode_delay}s")
        if before.auto_archive_duration != after.auto_archive_duration:
            changes.append(
                f"**Auto archive:** {before.auto_archive_duration} -> {after.auto_archive_duration} minutes"
            )
        if not changes:
            return
        embed = await self.make_embed(guild, "thread_change", settings, title="Thread updated")
        embed.add_field(name="Thread", value=after.mention)
        embed.add_field(name="Changes", value="\n".join(changes)[:1024], inline=False)
        await self.send_log(guild, "thread_change", settings, embed, f"Thread {after.mention} updated: " + "; ".join(changes))

    @commands.Cog.listener()
    async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent) -> None:
        guild = self.bot.get_guild(payload.guild_id) if payload.guild_id else None
        if guild is None:
            return
        settings = await self.event_settings(guild, "thread_delete")
        if not settings.get("enabled"):
            return
        parent = guild.get_channel(payload.parent_id) if payload.parent_id else None
        if await self.is_ignored_channel(guild, parent):
            return
        embed = await self.make_embed(guild, "thread_delete", settings, title="Thread deleted")
        embed.add_field(name="Thread ID", value=f"`{payload.thread_id}`")
        embed.add_field(name="Parent", value=parent.mention if parent else f"`{payload.parent_id}`")
        thread_type = getattr(payload, "thread_type", None)
        if thread_type is not None:
            embed.add_field(name="Type", value=str(getattr(thread_type, "name", thread_type)).replace("_", " ").title())
        await self.send_log(guild, "thread_delete", settings, embed, f"Thread `{payload.thread_id}` deleted in {parent.mention if parent else payload.parent_id}.")

    # ------------------------------------------------------------------
    # Members
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        guild = before.guild
        settings = await self.event_settings(guild, "user_change")
        if not settings.get("enabled"):
            return
        if after.bot and not settings.get("bots", True):
            return
        if await self.is_ignored_user(guild, after):
            return
        changes = []
        perp = None
        if settings.get("nicknames", True) and before.nick != after.nick:
            changes.append(f"**Nickname:** {before.nick or before.name} -> {after.nick or after.name}")
            entry = await self.find_audit(guild, discord.AuditLogAction.member_update, after.id)
            if entry:
                perp = entry.user
        if settings.get("roles", True):
            added = [r for r in after.roles if r not in before.roles]
            removed = [r for r in before.roles if r not in after.roles]
            if added:
                changes.append("**Roles added:** " + ", ".join(r.mention for r in added))
            if removed:
                changes.append("**Roles removed:** " + ", ".join(r.mention for r in removed))
            if added or removed:
                entry = await self.find_audit(guild, discord.AuditLogAction.member_role_update, after.id)
                if entry:
                    perp = entry.user
        if settings.get("timeout", True) and before.timed_out_until != after.timed_out_until:
            until = after.timed_out_until
            changes.append("**Timeout:** " + (f"until {_ts(until, 'f')}" if until else "removed"))
            entry = await self.find_audit(guild, discord.AuditLogAction.member_update, after.id)
            if entry:
                perp = entry.user
        if settings.get("flags", True) and before.flags != after.flags:
            flags = [k.replace("_", " ").title() for k, v in dict(before.flags ^ after.flags).items() if v]
            changes.append("**Flags changed:** " + ", ".join(flags))
        if settings.get("boost", True) and before.premium_since != after.premium_since:
            changes.append("**Server boost:** " + ("started" if after.premium_since else "ended"))
        if not changes:
            return
        embed = await self.make_embed(guild, "user_change", settings, title="Member updated")
        embed.set_thumbnail(url=after.display_avatar.url)
        embed.add_field(name="Member", value=f"{after.mention} ({after})")
        embed.add_field(name="Changes", value="\n".join(changes)[:1024], inline=False)
        if perp:
            embed.add_field(name="Updated By", value=perp.mention)
        await self.send_log(guild, "user_change", settings, embed, f"**{after}** updated: " + "; ".join(changes))

    # ------------------------------------------------------------------
    # Roles
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role) -> None:
        guild = role.guild
        settings = await self.event_settings(guild, "role_create")
        if not settings.get("enabled"):
            return
        embed = await self.make_embed(guild, "role_create", settings, title="Role created")
        embed.add_field(name="Role", value=role.mention)
        embed.add_field(name="Role ID", value=f"`{role.id}`")
        embed.add_field(name="Colour", value=str(role.colour))
        await self.send_log(guild, "role_create", settings, embed, f"Role created: {role.mention} (`{role.id}`).")

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        guild = role.guild
        settings = await self.event_settings(guild, "role_delete")
        if not settings.get("enabled"):
            return
        embed = await self.make_embed(guild, "role_delete", settings, title="Role deleted")
        embed.add_field(name="Role", value=role.name)
        embed.add_field(name="Role ID", value=f"`{role.id}`")
        await self.send_log(guild, "role_delete", settings, embed, f"Role deleted: **{role.name}** (`{role.id}`).")

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role) -> None:
        guild = before.guild
        settings = await self.event_settings(guild, "role_change")
        if not settings.get("enabled"):
            return
        changes = []
        if before.name != after.name:
            changes.append(f"**Name:** {before.name} -> {after.name}")
        if before.colour != after.colour:
            changes.append(f"**Colour:** {before.colour} -> {after.colour}")
        if before.hoist != after.hoist:
            changes.append(f"**Shown separately:** {before.hoist} -> {after.hoist}")
        if before.mentionable != after.mentionable:
            changes.append(f"**Mentionable:** {before.mentionable} -> {after.mentionable}")
        if before.position != after.position:
            changes.append(f"**Position:** {before.position} -> {after.position}")
        if before.permissions != after.permissions:
            changed = [k.replace("_", " ").title() for k, v in after.permissions if v != getattr(before.permissions, k, None)]
            changes.append("**Permissions changed:** " + (", ".join(changed)[:800] or "see role settings"))
        if not changes:
            return
        entry = await self.find_audit(guild, discord.AuditLogAction.role_update, after.id)
        embed = await self.make_embed(guild, "role_change", settings, title="Role updated")
        embed.add_field(name="Role", value=after.mention)
        embed.add_field(name="Changes", value="\n".join(changes)[:1024], inline=False)
        if entry is not None and entry.user:
            embed.add_field(name="Updated By", value=entry.user.mention)
            if entry.reason:
                embed.add_field(name="Reason", value=entry.reason[:1024])
        await self.send_log(guild, "role_change", settings, embed, f"Role {after.mention} updated: " + "; ".join(changes))

    # ------------------------------------------------------------------
    # Channels
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        guild = channel.guild
        settings = await self.event_settings(guild, "channel_create")
        if not settings.get("enabled") or await self.is_ignored_channel(guild, channel):
            return
        embed = await self.make_embed(guild, "channel_create", settings, title="Channel created")
        embed.add_field(name="Channel", value=channel.mention)
        embed.add_field(name="Name", value=channel.name)
        embed.add_field(name="Channel ID", value=f"`{channel.id}`")
        embed.add_field(name="Type", value=str(channel.type).replace("_", " ").title())
        if getattr(channel, "category", None):
            embed.add_field(name="Category", value=channel.category.name)
        await self.send_log(guild, "channel_create", settings, embed, f"Channel created: {channel.mention} ({channel.name}).")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        guild = channel.guild
        settings = await self.event_settings(guild, "channel_delete")
        if not settings.get("enabled") or await self.is_ignored_channel(guild, channel):
            return
        embed = await self.make_embed(guild, "channel_delete", settings, title="Channel deleted")
        embed.add_field(name="Channel", value=channel.name)
        embed.add_field(name="Channel ID", value=f"`{channel.id}`")
        embed.add_field(name="Type", value=str(channel.type).replace("_", " ").title())
        await self.send_log(guild, "channel_delete", settings, embed, f"Channel deleted: **{channel.name}** (`{channel.id}`).")

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel) -> None:
        guild = before.guild
        settings = await self.event_settings(guild, "channel_change")
        if not settings.get("enabled") or await self.is_ignored_channel(guild, before):
            return
        changes = []
        for attr, label in (
            ("name", "Name"),
            ("topic", "Topic"),
            ("nsfw", "NSFW"),
            ("slowmode_delay", "Slowmode"),
            ("bitrate", "Bitrate"),
            ("user_limit", "User limit"),
            ("position", "Position"),
        ):
            old = getattr(before, attr, None)
            new = getattr(after, attr, None)
            if old != new:
                if attr == "slowmode_delay":
                    changes.append(f"**{label}:** {old}s -> {new}s")
                else:
                    changes.append(f"**{label}:** {old} -> {new}")
        if getattr(before, "category_id", None) != getattr(after, "category_id", None):
            old_cat = before.category.name if getattr(before, "category", None) else "None"
            new_cat = after.category.name if getattr(after, "category", None) else "None"
            changes.append(f"**Category:** {old_cat} -> {new_cat}")
        if getattr(before, "overwrites", {}) != getattr(after, "overwrites", {}):
            changes.append("**Permissions:** overwrites changed")
        if not changes:
            return
        entry = await self.find_audit(guild, discord.AuditLogAction.channel_update, after.id)
        embed = await self.make_embed(guild, "channel_change", settings, title="Channel updated")
        embed.add_field(name="Channel", value=after.mention)
        embed.add_field(name="Changes", value="\n".join(changes)[:1024], inline=False)
        if entry is not None and entry.user:
            embed.add_field(name="Updated By", value=entry.user.mention)
            if entry.reason:
                embed.add_field(name="Reason", value=entry.reason[:1024])
        await self.send_log(guild, "channel_change", settings, embed, f"Channel {after.mention} updated: " + "; ".join(changes))

    # ------------------------------------------------------------------
    # Server, emojis, stickers
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_guild_update(self, before: discord.Guild, after: discord.Guild) -> None:
        guild = after
        settings = await self.event_settings(guild, "guild_change")
        if not settings.get("enabled"):
            return
        changes = []
        if before.name != after.name:
            changes.append(f"**Name:** {before.name} -> {after.name}")
        if before.icon != after.icon:
            changes.append("**Icon:** changed")
        if before.verification_level != after.verification_level:
            changes.append(f"**Verification level:** {before.verification_level} -> {after.verification_level}")
        if getattr(before, "afk_timeout", None) != getattr(after, "afk_timeout", None):
            changes.append(f"**AFK timeout:** {before.afk_timeout}s -> {after.afk_timeout}s")
        if not changes:
            return
        entry = await self.find_audit(guild, discord.AuditLogAction.guild_update, guild.id)
        embed = await self.make_embed(guild, "guild_change", settings, title="Server updated")
        embed.add_field(name="Changes", value="\n".join(changes)[:1024], inline=False)
        if entry is not None and entry.user:
            embed.add_field(name="Updated By", value=entry.user.mention)
        await self.send_log(guild, "guild_change", settings, embed, "Server updated: " + "; ".join(changes))

    @commands.Cog.listener()
    async def on_guild_emojis_update(self, guild: discord.Guild, before, after) -> None:
        settings = await self.event_settings(guild, "emoji_change")
        if not settings.get("enabled"):
            return
        before_map = {e.id: e for e in before}
        after_map = {e.id: e for e in after}
        lines = []
        for eid, emoji in after_map.items():
            if eid not in before_map:
                lines.append(f"**Added:** {emoji} `:{emoji.name}:`")
            elif before_map[eid].name != emoji.name:
                lines.append(f"**Renamed:** `:{before_map[eid].name}:` -> `:{emoji.name}:`")
            elif getattr(before_map[eid], "roles", None) != getattr(emoji, "roles", None):
                lines.append(f"**Role limits changed:** {emoji} `:{emoji.name}:`")
        for eid, emoji in before_map.items():
            if eid not in after_map:
                lines.append(f"**Removed:** `:{emoji.name}:`")
        if not lines:
            return
        embed = await self.make_embed(guild, "emoji_change", settings, title="Emojis updated")
        embed.add_field(name="Changes", value="\n".join(lines)[:1024], inline=False)
        await self.send_log(guild, "emoji_change", settings, embed, "Emojis updated: " + "; ".join(lines))

    @commands.Cog.listener()
    async def on_guild_stickers_update(self, guild: discord.Guild, before, after) -> None:
        settings = await self.event_settings(guild, "stickers_change")
        if not settings.get("enabled"):
            return
        before_map = {s.id: s for s in before}
        after_map = {s.id: s for s in after}
        lines = []
        for sid, sticker in after_map.items():
            if sid not in before_map:
                lines.append(f"**Added:** {sticker.name}")
            elif before_map[sid].name != sticker.name:
                lines.append(f"**Renamed:** {before_map[sid].name} -> {sticker.name}")
            elif getattr(before_map[sid], "description", None) != getattr(sticker, "description", None):
                lines.append(f"**Description changed:** {sticker.name}")
        for sid, sticker in before_map.items():
            if sid not in after_map:
                lines.append(f"**Removed:** {sticker.name}")
        if not lines:
            return
        embed = await self.make_embed(guild, "stickers_change", settings, title="Stickers updated")
        embed.add_field(name="Changes", value="\n".join(lines)[:1024], inline=False)
        await self.send_log(guild, "stickers_change", settings, embed, "Stickers updated: " + "; ".join(lines))

    # ------------------------------------------------------------------
    # Voice
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
        guild = member.guild
        settings = await self.event_settings(guild, "voice_change")
        if not settings.get("enabled"):
            return
        if member.bot and not settings.get("bots", False):
            return
        if await self.is_ignored_user(guild, member):
            return
        changes = []
        if before.channel is None and after.channel is not None:
            changes.append(f"Joined {after.channel.mention}")
        elif before.channel is not None and after.channel is None:
            changes.append(f"Left {before.channel.mention}")
        elif before.channel != after.channel:
            changes.append(f"Moved {before.channel.mention} -> {after.channel.mention}")
        if before.mute != after.mute:
            changes.append("Server muted" if after.mute else "Server unmuted")
        if before.deaf != after.deaf:
            changes.append("Server deafened" if after.deaf else "Server undeafened")
        if before.self_mute != after.self_mute:
            changes.append("Self muted" if after.self_mute else "Self unmuted")
        if before.self_deaf != after.self_deaf:
            changes.append("Self deafened" if after.self_deaf else "Self undeafened")
        if before.self_stream != after.self_stream:
            changes.append("Started streaming" if after.self_stream else "Stopped streaming")
        if not changes:
            return
        embed = await self.make_embed(guild, "voice_change", settings, title="Voice state updated")
        embed.add_field(name="Member", value=f"{member.mention} ({member})")
        embed.add_field(name="Changes", value=", ".join(changes)[:1024], inline=False)
        await self.send_log(guild, "voice_change", settings, embed, f"**{member}** voice: " + ", ".join(changes))

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_command(self, ctx: commands.Context) -> None:
        guild = ctx.guild
        if guild is None:
            return
        settings = await self.event_settings(guild, "commands_used")
        if not settings.get("enabled"):
            return
        if await self.is_ignored_channel(guild, ctx.channel):
            return
        level = getattr(getattr(ctx.command, "requires", None), "privilege_level", None)
        level_name = getattr(level, "name", "NONE").upper() if level is not None else "NONE"
        allowed = [str(p).upper() for p in settings.get("privs", [])]
        if level_name not in allowed:
            return
        embed = await self.make_embed(guild, "commands_used", settings, title="Command used")
        embed.add_field(name="User", value=f"{ctx.author.mention} ({ctx.author})")
        embed.add_field(name="Command", value=f"`{ctx.command.qualified_name}`")
        embed.add_field(name="Channel", value=ctx.channel.mention if ctx.channel else "Unknown")
        embed.add_field(name="Level", value=level_name)
        if getattr(ctx.message, "jump_url", None):
            embed.add_field(name="Message", value=f"[Jump]({ctx.message.jump_url})")
        await self.send_log(guild, "commands_used", settings, embed, f"**{ctx.author}** ran `{ctx.command.qualified_name}` in {ctx.channel.mention if ctx.channel else 'unknown channel'}.")

    # ------------------------------------------------------------------
    # Background snapshot refresh
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in self.bot.guilds:
            try:
                await self._ensure_snapshot(guild)
            except Exception:
                logger.exception("Snapshot seed failed for %s", guild)

    @tasks.loop(seconds=300)
    async def _invite_loop(self) -> None:
        for guild in self.bot.guilds:
            try:
                await self._ensure_snapshot(guild)
                await self.refresh_invite_snapshot(guild)
            except Exception:
                logger.exception("Invite snapshot refresh failed for %s", guild)

    @_invite_loop.before_loop
    async def _before_invite_loop(self) -> None:
        await self.bot.wait_until_red_ready()

    @_invite_loop.error
    async def _invite_loop_error(self, error: Exception) -> None:
        logger.exception("Invite snapshot loop failed", exc_info=error)
