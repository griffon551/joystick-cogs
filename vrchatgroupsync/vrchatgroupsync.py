from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

import aiohttp
import discord
from redbot.core import Config, commands

log = logging.getLogger("red.vrchatgroupsync")

API_BASE = "https://api.vrchat.cloud/api/1"
USER_AGENT = "Redbot-VRChatGroupSync/1.0 (Discord bot)"
CODE_PREFIX = "VRCSYNC-"
PENDING_SECONDS = 900
AUTH_ALERT_COOLDOWN_SECONDS = 3600
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class VRChatError(Exception):
    """Base error for VRChat API failures."""


class VRChatAuthError(VRChatError):
    """The service account is not logged in or the credentials are bad."""


class VRChatMemberNotFound(VRChatError):
    """The linked VRChat user is not a member of the group."""


class VRChatClient:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self.cookies: Dict[str, str] = {}

    @staticmethod
    def _cookie_header(cookies: Dict[str, str]) -> str:
        return "; ".join(f"{name}={value}" for name, value in cookies.items())

    @staticmethod
    def _api_message(data: Any) -> str:
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict) and error.get("message"):
                return str(error["message"])
            if isinstance(error, str):
                return error
            if data.get("message"):
                return str(data["message"])
        return ""

    def _api_error(self, status: int, data: Any, fallback: str) -> VRChatError:
        message = self._api_message(data) or fallback
        if status == 401:
            return VRChatAuthError(
                "The VRChat service account is not logged in. A bot owner must run the login command again."
            )
        if status == 403:
            return VRChatError(
                f"VRChat denied the request ({message}). Make sure the service account is in the group "
                "and has the Assign Roles permission."
            )
        if status == 404:
            return VRChatError(f"VRChat could not find that item ({message}).")
        return VRChatError(f"VRChat API error (HTTP {status}): {message}")

    @staticmethod
    def _merge_cookies(target: Dict[str, str], new_cookies: Dict[str, str]) -> None:
        for name, value in new_cookies.items():
            if value:
                target[name] = value

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, str]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        cookies: Optional[Dict[str, str]] = None,
        basic_auth: Optional[aiohttp.BasicAuth] = None,
    ) -> Tuple[int, Any, Dict[str, str]]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        active_cookies = self.cookies if cookies is None else cookies
        if active_cookies:
            headers["Cookie"] = self._cookie_header(active_cookies)

        async with self.session.request(
            method,
            API_BASE + path,
            headers=headers,
            params=params,
            json=json_body,
            auth=basic_auth,
        ) as response:
            text = await response.text()
            data: Any = None
            if text:
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    data = None
            new_cookies = {name: morsel.value for name, morsel in response.cookies.items()}
            return response.status, data, new_cookies

    async def login_start(
        self, username: str, password: str
    ) -> Tuple[str, Dict[str, str], List[str]]:
        cookies: Dict[str, str] = {}
        status, data, new_cookies = await self._request(
            "GET",
            "/auth/user",
            cookies=cookies,
            basic_auth=aiohttp.BasicAuth(username, password),
        )
        self._merge_cookies(cookies, new_cookies)
        if status == 401:
            raise VRChatAuthError("Wrong VRChat username or password.")
        if status != 200:
            error = self._api_error(status, data, "Login failed")
            raise error

        if isinstance(data, dict) and data.get("id"):
            self.cookies = cookies
            return "ok", cookies, []

        methods: List[str] = []
        if isinstance(data, dict):
            for method in data.get("requiresTwoFactorAuth") or []:
                methods.append(str(method).lower())
        self.cookies = cookies
        return "2fa", cookies, methods or ["totp"]

    async def verify_2fa(
        self, cookies: Dict[str, str], methods: List[str], code: str
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        cookies = dict(cookies)
        endpoints: List[str] = []
        if any("email" in method for method in methods):
            endpoints.append("/auth/twofactorauth/emailotp/verify")
        if any(method == "totp" for method in methods):
            endpoints.append("/auth/twofactorauth/totp/verify")
        if any(method == "otp" for method in methods):
            endpoints.append("/auth/twofactorauth/otp/verify")
        if not endpoints:
            endpoints = [
                "/auth/twofactorauth/totp/verify",
                "/auth/twofactorauth/emailotp/verify",
            ]

        last_error = ""
        for path in endpoints:
            status, data, new_cookies = await self._request(
                "POST", path, cookies=cookies, json_body={"code": code}
            )
            self._merge_cookies(cookies, new_cookies)
            if status == 200 and isinstance(data, dict) and data.get("verified"):
                self.cookies = cookies
                status2, user, new_cookies2 = await self._request(
                    "GET", "/auth/user", cookies=cookies
                )
                self._merge_cookies(cookies, new_cookies2)
                self.cookies = cookies
                if status2 == 200 and isinstance(user, dict) and user.get("id"):
                    return user, cookies
                raise VRChatAuthError(
                    "The two-factor code was accepted, but the login did not finish. Run login again."
                )
            last_error = self._api_message(data) or f"HTTP {status}"

        raise VRChatAuthError(f"VRChat did not accept the two-factor code: {last_error}")

    async def get_auth_user(self) -> Dict[str, Any]:
        status, data, new_cookies = await self._request("GET", "/auth/user")
        self._merge_cookies(self.cookies, new_cookies)
        if status == 200 and isinstance(data, dict) and data.get("id"):
            return data
        raise self._api_error(status, data, "Could not read the VRChat service account.")

    async def get_user(self, user_id: str) -> Dict[str, Any]:
        status, data, new_cookies = await self._request(
            "GET", f"/users/{quote(user_id, safe='')}"
        )
        self._merge_cookies(self.cookies, new_cookies)
        if status == 404:
            raise VRChatError("That VRChat user ID was not found.")
        if status != 200 or not isinstance(data, dict) or not data.get("id"):
            raise self._api_error(status, data, "Could not load the VRChat user.")
        return data

    async def get_public_profile(self, user_id: str) -> Dict[str, Any]:
        status, data, new_cookies = await self._request(
            "GET", f"/profile/{quote(user_id, safe='')}"
        )
        self._merge_cookies(self.cookies, new_cookies)
        if status == 404:
            raise VRChatError("That VRChat user ID was not found.")
        if status != 200 or not isinstance(data, dict) or not data.get("id"):
            raise self._api_error(status, data, "Could not load the VRChat profile.")
        return data

    async def get_group_roles(self, group_id: str) -> List[Dict[str, Any]]:
        status, data, new_cookies = await self._request(
            "GET",
            f"/groups/{quote(group_id, safe='')}",
            params={"includeRoles": "true"},
        )
        self._merge_cookies(self.cookies, new_cookies)
        if status != 200 or not isinstance(data, dict):
            raise self._api_error(status, data, "Could not load the VRChat group.")
        roles = data.get("roles") or []
        return roles if isinstance(roles, list) else []

    async def get_member_roles(self, group_id: str, user_id: str) -> Optional[Set[str]]:
        status, data, new_cookies = await self._request(
            "GET",
            f"/groups/{quote(group_id, safe='')}/members/{quote(user_id, safe='')}",
        )
        self._merge_cookies(self.cookies, new_cookies)
        if status == 403:
            raise self._api_error(
                403, data, "Could not read the VRChat group member."
            )
        if status == 404:
            raise VRChatMemberNotFound("User is not a member of this VRChat group.")
        if status != 200:
            raise self._api_error(status, data, "Could not load the VRChat group member.")
        if not isinstance(data, dict) or not data.get("userId"):
            raise VRChatMemberNotFound("User is not a member of this VRChat group.")
        role_ids = data.get("roleIds") or []
        return {str(role_id) for role_id in role_ids}

    async def change_member_role(
        self, group_id: str, user_id: str, role_id: str, *, add: bool
    ) -> Any:
        method = "PUT" if add else "DELETE"
        path = (
            f"/groups/{quote(group_id, safe='')}/members/{quote(user_id, safe='')}"
            f"/roles/{quote(role_id, safe='')}"
        )
        status, data, new_cookies = await self._request(method, path)
        self._merge_cookies(self.cookies, new_cookies)
        if status == 404:
            raise VRChatMemberNotFound(
                "User is not a member of this VRChat group, or the group role does not exist."
            )
        if status != 200:
            raise self._api_error(status, data, "Could not change the VRChat group role.")
        return data

    @staticmethod
    def _role_ids_from_response(data: Any) -> Optional[Set[str]]:
        """Read role IDs from a role change response, if VRChat returned them."""
        items: Any = None
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            for key in ("roleIds", "roles"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
        if items is None:
            return None
        role_ids: Set[str] = set()
        for item in items:
            if isinstance(item, dict):
                if item.get("id") is not None:
                    role_ids.add(str(item["id"]))
            elif item is not None:
                role_ids.add(str(item))
        return role_ids


class SetAccountModal(discord.ui.Modal, title="VRChat service account"):
    username = discord.ui.TextInput(
        label="VRChat username or email",
        max_length=100,
    )
    password = discord.ui.TextInput(
        label="VRChat password",
        max_length=200,
    )

    def __init__(self, cog: "VRChatGroupSync", source_message: Optional[discord.Message]):
        super().__init__()
        self.cog = cog
        self.source_message = source_message

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.cog.bot.is_owner(interaction.user):
            await interaction.response.send_message(
                "Only the bot owner can set the VRChat service account.", ephemeral=True
            )
            return
        username = str(self.username.value or "").strip()
        password = str(self.password.value or "")
        if not username or not password:
            await interaction.response.send_message(
                "Username and password cannot be empty.", ephemeral=True
            )
            return

        await self.cog.set_service_account(username, password)
        await interaction.response.send_message(
            "Saved the VRChat service account. Run `login` in a DM with the bot to sign in. "
            "Use a dedicated VRChat account and give it the Assign Roles permission in your group.",
            ephemeral=True,
        )
        if self.source_message is not None:
            try:
                await self.source_message.delete()
            except (discord.Forbidden, discord.HTTPException):
                pass


class SetAccountView(discord.ui.View):
    def __init__(self, cog: "VRChatGroupSync"):
        super().__init__(timeout=300)
        self.cog = cog

    @discord.ui.button(label="Set VRChat account", style=discord.ButtonStyle.primary)
    async def open_form(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not await self.cog.bot.is_owner(interaction.user):
            await interaction.response.send_message(
                "Only the bot owner can set the VRChat service account.", ephemeral=True
            )
            return
        await interaction.response.send_modal(
            SetAccountModal(self.cog, interaction.message)
        )


class LinkConfirmView(discord.ui.View):
    def __init__(self, cog: "VRChatGroupSync"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Verify profile code",
        style=discord.ButtonStyle.success,
        custom_id="vrchatgroupsync:verify_link",
    )
    async def verify(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog._handle_link_button(interaction)


class VRChatGroupSync(commands.Cog):
    """Link Discord users to VRChat and sync Discord roles to VRChat group roles."""

    __version__ = "1.0.0"

    def __init__(self, bot):
        self.bot = bot
        self.config = Config.get_conf(
            self, identifier=736201944, force_registration=True
        )
        self.config.register_global(
            service_username=None,
            service_password=None,
            service_user_id=None,
            service_display_name=None,
            cookies={},
            twofa_methods=[],
            links={},
            pending={},
            auth_alert_last=0,
        )
        self.config.register_guild(mappings=[], log_channel_id=None, age_role_id=None)
        self.session: Optional[aiohttp.ClientSession] = None
        self.client: Optional[VRChatClient] = None
        self._auth_alert_lock = asyncio.Lock()
        self._link_view = LinkConfirmView(self)
        if not self.bot.intents.members:
            log.warning(
                "Members intent is disabled; automatic VRChat role sync on member role changes will not work."
            )

    async def cog_load(self) -> None:
        self.bot.add_view(self._link_view)

    async def cog_unload(self) -> None:
        if not self._link_view.is_finished():
            self._link_view.stop()
        if self.session is not None and not self.session.closed:
            await self.session.close()

    # ------------------------------------------------------------------ helpers

    def _get_client(self) -> VRChatClient:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
            self.client = VRChatClient(self.session)
        if self.client is None:
            self.client = VRChatClient(self.session)
        return self.client

    async def _require_login(self) -> VRChatClient:
        cookies = await self.config.cookies()
        service_user_id = await self.config.service_user_id()
        if not cookies or not service_user_id:
            raise VRChatAuthError(
                "The VRChat service account is not logged in. A bot owner must run the login command first."
            )
        client = self._get_client()
        client.cookies = dict(cookies)
        return client

    async def _persist_cookies(self) -> None:
        if self.client is not None:
            await self.config.cookies.set(dict(self.client.cookies))

    async def _notify_owner_auth_failure(self, exc: Exception) -> None:
        """DM the bot owners about an expired VRChat session, at most once per cooldown."""
        async with self._auth_alert_lock:
            now = time.time()
            last = await self.config.auth_alert_last()
            if now - float(last or 0) < AUTH_ALERT_COOLDOWN_SECONDS:
                return
            await self.config.auth_alert_last.set(now)

            text = (
                "VRChat role sync stopped because the service account is not logged in "
                "or its session expired.\n"
                f"Details: {exc}\n"
                "Run `vrchatsync login` to sign in again. Then run `vrchatsync sync` in "
                "each server to apply roles missed while the bot was offline."
            )
            owner_ids: Set[int] = set()
            try:
                app = await self.bot.application_info()
                if app.team:
                    for member in app.team.members:
                        if not getattr(member, "bot", False):
                            owner_ids.add(member.id)
                elif app.owner:
                    owner_ids.add(app.owner.id)
            except (discord.Forbidden, discord.HTTPException, AttributeError):
                pass
            for owner_id in getattr(self.bot, "owner_ids", set()) or set():
                owner_ids.add(int(owner_id))
            if not owner_ids:
                log.warning(
                    "Could not find a bot owner to alert about the VRChat login failure."
                )
                return
            for owner_id in owner_ids:
                user = self.bot.get_user(owner_id)
                if user is None:
                    try:
                        user = await self.bot.fetch_user(owner_id)
                    except (discord.Forbidden, discord.HTTPException):
                        log.warning(
                            "Could not fetch bot owner %s for the VRChat login alert.",
                            owner_id,
                        )
                        continue
                try:
                    await user.send(text)
                except (discord.Forbidden, discord.HTTPException) as send_exc:
                    log.warning(
                        "Could not DM bot owner %s about the VRChat login failure: %s",
                        owner_id,
                        send_exc,
                    )

    async def set_service_account(self, username: str, password: str) -> None:
        await self.config.service_username.set(username)
        await self.config.service_password.set(password)
        await self.config.cookies.set({})
        await self.config.twofa_methods.set([])
        await self.config.service_user_id.set(None)
        await self.config.service_display_name.set(None)

    async def _vr_get_user(self, user_id: str) -> Dict[str, Any]:
        client = await self._require_login()
        try:
            return await client.get_user(user_id)
        finally:
            await self._persist_cookies()

    async def _vr_get_public_profile(self, user_id: str) -> Dict[str, Any]:
        client = await self._require_login()
        try:
            return await client.get_public_profile(user_id)
        finally:
            await self._persist_cookies()

    async def _vr_get_group_roles(self, group_id: str) -> List[Dict[str, Any]]:
        client = await self._require_login()
        try:
            return await client.get_group_roles(group_id)
        finally:
            await self._persist_cookies()

    async def _vr_get_member_roles(self, group_id: str, user_id: str) -> Set[str]:
        client = await self._require_login()
        try:
            roles = await client.get_member_roles(group_id, user_id)
        finally:
            await self._persist_cookies()
        if roles is None:
            raise VRChatMemberNotFound("User is not a member of this VRChat group.")
        return roles

    async def _vr_change_role(
        self, group_id: str, user_id: str, role_id: str, *, add: bool
    ) -> Optional[bool]:
        """Change a VRChat role and return whether the response confirms the change."""
        client = await self._require_login()
        try:
            data = await client.change_member_role(
                group_id, user_id, role_id, add=add
            )
        finally:
            await self._persist_cookies()
        role_ids = VRChatClient._role_ids_from_response(data)
        if role_ids is None:
            return None
        return (role_id in role_ids) if add else (role_id not in role_ids)

    @staticmethod
    def _age_info(user: Dict[str, Any]) -> Dict[str, Any]:
        """Read the VRChat Verified 18+ badge status from a user object."""
        raw_status = user.get("ageVerificationStatus")
        status = str(raw_status) if raw_status is not None else ""
        return {
            "is_18plus": status.strip().lower() == "18+",
            "status": status,
            "age_verified_flag": bool(user.get("ageVerified")),
            "checked_at": int(time.time()),
        }

    async def _sync_member(
        self,
        member: discord.Member,
        *,
        mappings: Optional[List[Dict[str, Any]]] = None,
        reason: str = "sync",
        manage_age_role: bool = True,
    ) -> Dict[str, Any]:
        """Bring managed VRChat group roles and the Discord 18+ role in line with the member's account."""
        result: Dict[str, Any] = {
            "added": [],
            "removed": [],
            "errors": [],
            "discord_role": None,
        }
        if mappings is None:
            mappings = await self.config.guild(member.guild).mappings()
        age_role_id = await self.config.guild(member.guild).age_role_id()
        if not mappings and not age_role_id:
            return result

        links = await self.config.links()
        link = links.get(str(member.id))
        if not link:
            return result
        vr_user_id = str(link["vrchat_id"])
        discord_role_ids = {role.id for role in member.roles}

        needs_age = bool(age_role_id) or any(
            isinstance(mapping, dict) and mapping.get("require_18plus")
            for mapping in mappings
        )
        age_known = False
        is_18plus = False
        age = link.get("age") if isinstance(link.get("age"), dict) else {}
        if needs_age:
            try:
                user = await self._vr_get_user(vr_user_id)
            except VRChatAuthError:
                raise
            except VRChatError as exc:
                result["errors"].append(
                    f"Could not check the VRChat 18+ badge: {exc}"
                )
            else:
                age = self._age_info(user)
                age_known = True
                is_18plus = bool(age["is_18plus"])
                link["age"] = age
                links[str(member.id)] = link
                await self.config.links.set(links)
        else:
            is_18plus = bool(age.get("is_18plus")) if age else False
            age_known = bool(age)

        if age_role_id and manage_age_role:
            await self._sync_discord_age_role(
                member,
                int(age_role_id),
                age_known=age_known,
                is_18plus=is_18plus,
                result=result,
            )

        desired_by_group: Dict[str, Set[str]] = {}
        managed_by_group: Dict[str, Set[str]] = {}
        for mapping in mappings:
            try:
                discord_role_id = int(mapping["discord_role_id"])
                group_id = str(mapping["group_id"])
                role_id = str(mapping["role_id"])
            except (KeyError, TypeError, ValueError):
                continue
            requires_18plus = bool(mapping.get("require_18plus", False))
            if requires_18plus and not age_known:
                continue
            managed_by_group.setdefault(group_id, set()).add(role_id)
            if discord_role_id in discord_role_ids:
                if not requires_18plus or is_18plus:
                    desired_by_group.setdefault(group_id, set()).add(role_id)

        for group_id in sorted(managed_by_group):
            managed = managed_by_group[group_id]
            desired = desired_by_group.get(group_id, set())
            try:
                current = await self._vr_get_member_roles(group_id, vr_user_id)
            except VRChatAuthError:
                raise
            except VRChatMemberNotFound:
                if desired:
                    result["errors"].append(
                        f"Group `{group_id}`: the user is not a member of this VRChat group."
                    )
                continue
            except VRChatError as exc:
                result["errors"].append(f"Group `{group_id}`: {exc}")
                continue

            to_add = sorted(desired - current)
            to_remove = sorted((managed & current) - desired)

            for role_id in to_add:
                try:
                    confirmed = await self._vr_change_role(
                        group_id, vr_user_id, role_id, add=True
                    )
                    result["added"].append(
                        {
                            "group_id": group_id,
                            "role_id": role_id,
                            "confirmed": confirmed,
                        }
                    )
                except VRChatAuthError:
                    raise
                except VRChatError as exc:
                    result["errors"].append(
                        f"Group `{group_id}` role `{role_id}`: {exc}"
                    )

            for role_id in to_remove:
                try:
                    confirmed = await self._vr_change_role(
                        group_id, vr_user_id, role_id, add=False
                    )
                    result["removed"].append(
                        {
                            "group_id": group_id,
                            "role_id": role_id,
                            "confirmed": confirmed,
                        }
                    )
                except VRChatAuthError:
                    raise
                except VRChatError as exc:
                    result["errors"].append(
                        f"Group `{group_id}` role `{role_id}`: {exc}"
                    )

        if (
            result["added"]
            or result["removed"]
            or result["errors"]
            or result.get("discord_role")
        ):
            log.info(
                "Synced roles for Discord user %s (%s): added=%s removed=%s discord_role=%s errors=%s",
                member.id,
                reason,
                [f"{e['group_id']}/{e['role_id']}" for e in result["added"]],
                [f"{e['group_id']}/{e['role_id']}" for e in result["removed"]],
                result.get("discord_role"),
                result["errors"],
            )
            await self._log_role_sync(member, result)
        return result

    async def _sync_discord_age_role(
        self,
        member: discord.Member,
        role_id: int,
        *,
        age_known: bool,
        is_18plus: bool,
        result: Dict[str, Any],
    ) -> None:
        """Give or remove the Discord 18+ role based on the VRChat Verified 18+ badge."""
        if not age_known:
            return
        role = member.guild.get_role(role_id)
        if role is None:
            result["errors"].append(
                "The configured Discord 18+ role no longer exists. An admin must run `setagerole` again."
            )
            return
        me = member.guild.me
        if (
            not me.guild_permissions.manage_roles
            or role.position >= me.top_role.position
        ):
            result["errors"].append(
                f"Cannot manage Discord role {role.mention}. Give the bot Manage Roles "
                "and move its role above that role."
            )
            return
        has_role = role in member.roles
        try:
            if is_18plus and not has_role:
                await member.add_roles(
                    role, reason="VRChat Verified 18+ badge shown"
                )
                result["discord_role"] = {"role_id": role.id, "action": "added"}
            elif not is_18plus and has_role:
                await member.remove_roles(
                    role, reason="VRChat Verified 18+ badge not shown"
                )
                result["discord_role"] = {"role_id": role.id, "action": "removed"}
        except (discord.Forbidden, discord.HTTPException) as exc:
            result["errors"].append(
                f"Could not update Discord role {role.mention}: {exc}"
            )

    @staticmethod
    def _format_entry(entry: Dict[str, Any]) -> str:
        return f"`{entry['group_id']}/{entry['role_id']}`"

    @classmethod
    def _format_sync_result(
        cls, member: discord.Member, result: Dict[str, Any]
    ) -> str:
        lines = [f"Sync result for {member.display_name}:"]
        lines.append(f"Added {len(result['added'])} VRChat role(s).")
        if result["added"]:
            lines.append(
                "Added: "
                + ", ".join(cls._format_entry(item) for item in result["added"])
            )
        lines.append(f"Removed {len(result['removed'])} VRChat role(s).")
        if result["removed"]:
            lines.append(
                "Removed: "
                + ", ".join(cls._format_entry(item) for item in result["removed"])
            )
        discord_role = result.get("discord_role")
        if discord_role:
            action = "Added" if discord_role.get("action") == "added" else "Removed"
            role_id = discord_role.get("role_id")
            lines.append(f"{action} Discord 18+ role <@&{role_id}> (`{role_id}`).")
        if result["errors"]:
            lines.append("Errors:")
            lines.extend(f"- {error}" for error in result["errors"])
        return "\n".join(lines)[:2000]

    # ------------------------------------------------------------------ logging

    async def _get_log_channel(
        self, guild: discord.Guild
    ) -> Optional[discord.TextChannel]:
        channel_id = await self.config.guild(guild).log_channel_id()
        if not channel_id:
            return None
        channel = guild.get_channel(int(channel_id))
        if channel is None:
            channel = self.bot.get_channel(int(channel_id))
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return None
        if channel.guild.id != guild.id:
            return None
        return channel

    async def _send_log(self, guild: discord.Guild, embed: discord.Embed) -> None:
        channel = await self._get_log_channel(guild)
        if channel is None:
            return
        try:
            await channel.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException) as exc:
            log.warning(
                "Could not send VRChat sync log to channel %s in guild %s: %s",
                channel.id,
                guild.id,
                exc,
            )

    async def _log_link_event(
        self,
        guild: discord.Guild,
        user: discord.abc.User,
        link: Dict[str, Any],
        *,
        linked: bool,
        failure_reason: Optional[str] = None,
    ) -> None:
        if failure_reason is not None:
            embed = discord.Embed(
                title="VRChat link failed",
                color=discord.Color.red(),
                timestamp=discord.utils.utcnow(),
            )
            embed.add_field(
                name="Discord user",
                value=f"{user.mention} (`{user.id}`)",
                inline=False,
            )
            attempted = str(link.get("vrchat_id") or "unknown")[:1000]
            embed.add_field(
                name="Attempted VRChat profile",
                value=attempted or "unknown",
                inline=False,
            )
            embed.add_field(
                name="Reason",
                value=str(failure_reason)[:1024] or "Unknown error",
                inline=False,
            )
            embed.set_footer(text="No link was saved.")
            await self._send_log(guild, embed)
            return

        embed = discord.Embed(
            title="VRChat account linked" if linked else "VRChat account unlinked",
            color=discord.Color.green() if linked else discord.Color.orange(),
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(
            name="Discord user",
            value=f"{user.mention} (`{user.id}`)",
            inline=False,
        )
        embed.add_field(
            name="VRChat account",
            value=f"{link.get('vrchat_name') or link.get('vrchat_id')} (`{link.get('vrchat_id')}`)",
            inline=False,
        )
        age = link.get("age") if isinstance(link.get("age"), dict) else {}
        if age.get("is_18plus"):
            age_text = "Verified 18+ badge shown"
        elif linked:
            age_text = "Verified 18+ badge not shown (hidden or not 18+ verified)"
        else:
            age_text = "Verified 18+ badge not shown"
        embed.add_field(name="18+ badge", value=age_text, inline=False)
        if linked:
            embed.set_footer(text="Link verified from the VRChat profile bio code.")
        await self._send_log(guild, embed)

    async def _log_link_for_user(
        self, user: discord.abc.User, link: Dict[str, Any], *, linked: bool
    ) -> None:
        for guild in self.bot.guilds:
            member = guild.get_member(user.id)
            if member is None:
                continue
            await self._log_link_event(guild, user, link, linked=linked)

    async def _log_link_failure_for_user(
        self,
        user: discord.abc.User,
        attempted: Dict[str, Any],
        reason: str,
    ) -> None:
        for guild in self.bot.guilds:
            member = guild.get_member(user.id)
            if member is None:
                continue
            await self._log_link_event(
                guild,
                user,
                attempted,
                linked=False,
                failure_reason=reason,
            )

    async def _log_role_sync(
        self, member: discord.Member, result: Dict[str, Any]
    ) -> None:
        guild = member.guild
        if await self._get_log_channel(guild) is None:
            return

        links = await self.config.links()
        link = links.get(str(member.id), {})
        vr_name = link.get("vrchat_name") or link.get("vrchat_id") or "unknown"
        vr_id = link.get("vrchat_id") or "unknown"

        changed_groups = {
            entry["group_id"]
            for entry in result["added"] + result["removed"]
            if isinstance(entry, dict) and entry.get("group_id")
        }
        role_names: Dict[Tuple[str, str], str] = {}
        for group_id in changed_groups:
            try:
                roles = await self._vr_get_group_roles(group_id)
            except VRChatError:
                continue
            for role in roles:
                if isinstance(role, dict) and role.get("id"):
                    role_names[(group_id, str(role["id"]))] = str(
                        role.get("name") or ""
                    )

        group_changes = bool(result.get("added") or result.get("removed"))
        discord_role = result.get("discord_role")
        if group_changes:
            title = "VRChat group roles updated"
        elif discord_role:
            title = "Discord 18+ role updated"
        else:
            title = "VRChat role sync"
        embed = discord.Embed(
            title=title,
            color=discord.Color.blurple(),
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(
            name="Discord user",
            value=f"{member.mention} (`{member.id}`)",
            inline=False,
        )
        embed.add_field(
            name="VRChat account",
            value=f"{vr_name} (`{vr_id}`)",
            inline=False,
        )
        if discord_role:
            action = "Added" if discord_role.get("action") == "added" else "Removed"
            role_id = discord_role.get("role_id")
            embed.add_field(
                name="Discord 18+ role",
                value=f"{action} <@&{role_id}> (`{role_id}`)",
                inline=False,
            )

        def describe(entry: Dict[str, Any], *, removed: bool) -> str:
            group_id = str(entry.get("group_id"))
            role_id = str(entry.get("role_id"))
            name = role_names.get((group_id, role_id))
            role_label = f"**{name}** (`{role_id}`)" if name else f"`{role_id}`"
            confirmed = entry.get("confirmed")
            if confirmed is True:
                if removed:
                    status = "confirmed removed from the group"
                else:
                    status = "confirmed on the VRChat account"
            elif confirmed is False:
                if removed:
                    status = "VRChat response still lists this role; removal is not confirmed"
                else:
                    status = "VRChat response does not list this role; addition is not confirmed"
            else:
                if removed:
                    status = "removal accepted by VRChat; VRChat returned no role list to confirm"
                else:
                    status = "addition accepted by VRChat; VRChat returned no role list to confirm"
            return f"- {role_label} in group `{group_id}` - {status}"

        if result["added"]:
            value = "\n".join(
                describe(entry, removed=False) for entry in result["added"]
            )
            embed.add_field(name="Roles added", value=value[:1024], inline=False)
        if result["removed"]:
            value = "\n".join(
                describe(entry, removed=True) for entry in result["removed"]
            )
            embed.add_field(name="Roles removed", value=value[:1024], inline=False)
        if result["errors"]:
            value = "\n".join(f"- {error}" for error in result["errors"])
            embed.add_field(name="Errors", value=value[:1024], inline=False)

        await self._send_log(guild, embed)

    @staticmethod
    def _is_group_id(value: str) -> bool:
        return value.startswith("grp_") and len(value) > 4

    @staticmethod
    def _is_group_role_id(value: str) -> bool:
        return value.startswith("grol_") and len(value) > 5

    @staticmethod
    def _is_user_id(value: str) -> bool:
        return value.startswith("usr_") and len(value) > 4

    # ------------------------------------------------------------------ event

    @commands.Cog.listener()
    async def on_member_update(
        self, before: discord.Member, after: discord.Member
    ) -> None:
        if before.roles == after.roles or after.bot:
            return
        mappings = await self.config.guild(after.guild).mappings()
        age_role_id = await self.config.guild(after.guild).age_role_id()
        if not mappings and not age_role_id:
            return
        links = await self.config.links()
        if str(after.id) not in links:
            return
        try:
            # Role changes can come from other bots or admins. Do not let them
            # change the Discord 18+ role, or the bots can fight in a loop.
            await self._sync_member(
                after,
                mappings=mappings,
                reason="role update",
                manage_age_role=False,
            )
        except VRChatAuthError as exc:
            log.warning("Skipped VRChat role sync for user %s: %s", after.id, exc)
            await self._notify_owner_auth_failure(exc)
        except Exception:
            log.exception("Unexpected error during VRChat role sync for user %s", after.id)

    # ------------------------------------------------------------------ commands

    @commands.group(name="vrchatsync", aliases=["vrcsync"], invoke_without_command=True)
    async def vrchatsync(self, ctx: commands.Context) -> None:
        """Link Discord to VRChat and sync Discord roles to VRChat group roles."""
        await ctx.send_help(ctx.command)

    # ---- service account (bot owner only)

    @vrchatsync.command(name="setaccount")
    @commands.is_owner()
    async def setaccount(
        self,
        ctx: commands.Context,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ) -> None:
        """Set the VRChat service account in a private form. The password is never posted in chat."""
        if username is not None or password is not None:
            delete_failed = False
            try:
                await ctx.message.delete()
            except (discord.Forbidden, discord.HTTPException):
                delete_failed = True
            message = (
                "Do not type the VRChat password in chat. Nothing was saved. "
                "Run `setaccount` with no arguments and use the private form."
            )
            if delete_failed:
                message += " I could not delete your message, so delete it now."
            await ctx.send(message)
            return

        prompt = (
            "Click the button to open a private form for the VRChat service account. "
            "The password is typed in the form and is not posted in chat."
        )
        if ctx.guild is not None:
            try:
                await ctx.author.send(prompt, view=SetAccountView(self))
            except (discord.Forbidden, discord.HTTPException):
                await ctx.send(
                    "I could not send you a DM. Check your privacy settings, or use this button here. "
                    + prompt,
                    view=SetAccountView(self),
                )
            else:
                await ctx.send(
                    "I sent you a DM with the button to set the VRChat service account."
                )
            return
        await ctx.send(prompt, view=SetAccountView(self))

    @vrchatsync.command(name="login")
    @commands.is_owner()
    async def login(self, ctx: commands.Context) -> None:
        """Sign in to the VRChat service account."""
        username = await self.config.service_username()
        password = await self.config.service_password()
        if not username or not password:
            await ctx.send(
                "No VRChat service account is set. Run `setaccount` first to open the private form."
            )
            return

        client = self._get_client()
        async with ctx.typing():
            try:
                state, cookies, methods = await client.login_start(username, password)
            except VRChatError as exc:
                await ctx.send(f"Login failed: {exc}")
                return

            if state == "2fa":
                await self.config.cookies.set(cookies)
                await self.config.twofa_methods.set(methods)
                await self.config.service_user_id.set(None)
                await self.config.service_display_name.set(None)
                await ctx.send(
                    "VRChat needs a two-factor code. Run `verify <code>` with your current "
                    "authenticator code or email code."
                )
                return

            try:
                user = await client.get_auth_user()
            except VRChatError as exc:
                await ctx.send(f"Login failed: {exc}")
                return
            finally:
                await self._persist_cookies()

        await self._finish_login(ctx, user)

    async def _finish_login(self, ctx: commands.Context, user: Dict[str, Any]) -> None:
        await self.config.service_user_id.set(str(user.get("id")))
        await self.config.service_display_name.set(
            str(user.get("displayName") or user.get("id"))
        )
        await self.config.twofa_methods.set([])
        await self.config.auth_alert_last.set(0)
        await self._persist_cookies()
        await ctx.send(
            f"Logged in to VRChat as **{user.get('displayName') or user.get('id')}**."
        )

    @vrchatsync.command(name="verify")
    @commands.is_owner()
    async def verify(self, ctx: commands.Context, code: str) -> None:
        """Verify the VRChat two-factor code and finish login."""
        cookies = await self.config.cookies()
        methods = await self.config.twofa_methods()
        if not cookies:
            await ctx.send("Start with `login` first.")
            return

        client = self._get_client()
        async with ctx.typing():
            try:
                user, new_cookies = await client.verify_2fa(cookies, methods, code)
            except VRChatError as exc:
                await ctx.send(f"Verification failed: {exc}")
                return
            client.cookies = dict(new_cookies)

        await self._finish_login(ctx, user)

    @vrchatsync.command(name="logout")
    @commands.is_owner()
    async def logout(self, ctx: commands.Context) -> None:
        """Sign out the VRChat service account and clear its session."""
        await self.config.cookies.set({})
        await self.config.twofa_methods.set([])
        await self.config.service_user_id.set(None)
        await self.config.service_display_name.set(None)
        await ctx.send("Logged out of the VRChat service account.")

    @vrchatsync.command(name="status")
    @commands.is_owner()
    async def status(self, ctx: commands.Context) -> None:
        """Show the VRChat service account status."""
        username = await self.config.service_username()
        display_name = await self.config.service_display_name()
        cookies = await self.config.cookies()
        links = await self.config.links()
        pending = await self.config.pending()
        if not username:
            await ctx.send("No VRChat service account is set.")
            return
        lines = [
            f"Username: `{username}`",
            f"Login: {'logged in as ' + str(display_name) if await self.config.service_user_id() else 'not logged in'}",
            f"Session cookies stored: {'yes' if cookies else 'no'}",
            f"Linked Discord users: {len(links)}",
            f"Pending links: {len(pending)}",
        ]
        await ctx.send("\n".join(lines))

    # ---- linking (all users)

    @staticmethod
    def _extract_vrchat_user_id(text: str) -> str:
        match = re.search(r"usr_[A-Za-z0-9_-]+", text or "")
        return match.group(0) if match else ""

    async def _remove_pending(self, user_id: str) -> None:
        pending = await self.config.pending()
        if pending.pop(user_id, None) is not None:
            await self.config.pending.set(pending)

    @staticmethod
    def _link_code_message(entry: Dict[str, Any]) -> str:
        return (
            f"Found VRChat user **{entry.get('vrchat_name') or entry.get('vrchat_id')}**.\n"
            "1. Open your VRChat profile and edit your bio.\n"
            f"2. Add this code to your bio and save: `{entry.get('code')}`\n"
            "3. Click **Verify profile code** below within 15 minutes.\n"
            "You can remove the code from your bio after linking."
        )

    @vrchatsync.command(name="link")
    async def link(self, ctx: commands.Context) -> None:
        """Link your Discord account to a VRChat account. The bot starts in a DM."""
        user_id = str(ctx.author.id)
        pending = await self.config.pending()
        now = time.time()
        entry = pending.get(user_id)
        if entry and now > float(entry.get("expires", 0)):
            pending.pop(user_id, None)
            entry = None

        resend = bool(entry and entry.get("stage") == "await_confirm")
        if resend:
            prompt = self._link_code_message(entry)
            view: Optional[discord.ui.View] = self._link_view
        else:
            origin_guild_id = None
            if ctx.guild is not None:
                origin_guild_id = ctx.guild.id
            entry = {
                "stage": "await_url",
                "expires": now + PENDING_SECONDS,
                "origin_guild_id": origin_guild_id,
            }
            pending[user_id] = entry
            prompt = (
                "Send me the link to your VRChat profile, like "
                "`https://vrchat.com/home/user/usr_...`.\n"
                "You can also send your VRChat user ID (it starts with `usr_`).\n"
                "You have 15 minutes to send it."
            )
            view = None

        await self.config.pending.set(pending)

        if ctx.guild is None:
            if view is not None:
                await ctx.send(prompt, view=view)
            else:
                await ctx.send(prompt)
            return

        try:
            if view is not None:
                await ctx.author.send(prompt, view=view)
            else:
                await ctx.author.send(prompt)
        except (discord.Forbidden, discord.HTTPException):
            if not resend:
                await self._remove_pending(user_id)
            await ctx.send(
                "I could not DM you. Enable direct messages from server members, "
                "then run `link` again."
            )
            return

        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.guild is not None:
            return
        pending = await self.config.pending()
        user_id = str(message.author.id)
        entry = pending.get(user_id)
        if not entry or entry.get("stage") != "await_url":
            return

        ctx = await self.bot.get_context(message)
        if ctx.valid:
            return

        if time.time() > float(entry.get("expires", 0)):
            pending.pop(user_id, None)
            await self.config.pending.set(pending)
            await message.channel.send(
                "Your VRChat link request expired. Run `link` again."
            )
            await self._log_link_failure_for_user(
                message.author,
                {"vrchat_id": "not set"},
                "The link request expired before a VRChat profile link was sent.",
            )
            return

        vrchat_id = self._extract_vrchat_user_id(message.content)
        if not vrchat_id or not self._is_user_id(vrchat_id):
            await message.channel.send(
                "That is not a VRChat profile link. Send a link like "
                "`https://vrchat.com/home/user/usr_...` or your VRChat user ID."
            )
            await self._log_link_failure_for_user(
                message.author,
                {"vrchat_id": (message.content or "").strip()[:300] or "empty message"},
                "The message was not a valid VRChat profile link.",
            )
            return

        links = await self.config.links()
        for discord_id, existing in links.items():
            if discord_id != user_id and existing.get("vrchat_id") == vrchat_id:
                pending.pop(user_id, None)
                await self.config.pending.set(pending)
                await message.channel.send(
                    "That VRChat account is already linked to another Discord account. "
                    "That user must unlink it first."
                )
                await self._log_link_failure_for_user(
                    message.author,
                    {"vrchat_id": vrchat_id},
                    "That VRChat account is already linked to another Discord account.",
                )
                return

        try:
            vr_user = await self._vr_get_public_profile(vrchat_id)
        except VRChatError as exc:
            pending.pop(user_id, None)
            await self.config.pending.set(pending)
            await message.channel.send(f"I could not check that VRChat account: {exc}")
            await self._log_link_failure_for_user(
                message.author,
                {"vrchat_id": vrchat_id},
                f"Could not check the VRChat account: {exc}",
            )
            return

        code = CODE_PREFIX + "".join(
            secrets.choice(CODE_ALPHABET) for _ in range(8)
        )
        entry.update(
            {
                "vrchat_id": vrchat_id,
                "vrchat_name": str(vr_user.get("displayName") or vrchat_id),
                "age": self._age_info(vr_user),
                "code": code,
                "expires": time.time() + PENDING_SECONDS,
                "stage": "await_confirm",
            }
        )
        pending[user_id] = entry
        await self.config.pending.set(pending)
        await message.channel.send(self._link_code_message(entry), view=self._link_view)

    async def _handle_link_button(self, interaction: discord.Interaction) -> None:
        user = interaction.user
        user_id = str(user.id)
        pending = await self.config.pending()
        entry = pending.get(user_id)
        if not entry or entry.get("stage") != "await_confirm":
            await interaction.response.send_message(
                "You have no pending VRChat link. Run `link` first."
            )
            return
        if time.time() > float(entry.get("expires", 0)):
            pending.pop(user_id, None)
            await self.config.pending.set(pending)
            await interaction.response.send_message(
                "Your linking code expired. Run `link` again."
            )
            await self._log_link_failure_for_user(
                user,
                entry,
                "The linking code expired before verification.",
            )
            return

        await interaction.response.defer()
        try:
            vr_user = await self._vr_get_public_profile(str(entry["vrchat_id"]))
        except VRChatError as exc:
            await interaction.followup.send(f"Could not check your VRChat bio: {exc}")
            await self._log_link_failure_for_user(
                user,
                entry,
                f"Could not check the VRChat profile bio: {exc}",
            )
            return

        entry["vrchat_name"] = str(vr_user.get("displayName") or entry.get("vrchat_id"))
        entry["age"] = self._age_info(vr_user)
        pending[user_id] = entry
        await self.config.pending.set(pending)

        code = str(entry["code"])
        bio = str(vr_user.get("bio") or "")
        if code.upper() not in bio.upper():
            await interaction.followup.send(
                f"I did not find the code `{code}` in the bio of "
                f"**{entry.get('vrchat_name')}**. Save the bio in VRChat, then click "
                "**Verify profile code** again."
            )
            await self._log_link_failure_for_user(
                user,
                entry,
                "The code was not found in the VRChat profile bio "
                f"(bio length: {len(bio)}).",
            )
            return

        message = await self._complete_link(user, entry)
        await interaction.followup.send(message)

    async def _complete_link(
        self, user: discord.abc.User, entry: Dict[str, Any]
    ) -> str:
        vrchat_user_id = str(entry["vrchat_id"])
        user_id = str(user.id)
        links = await self.config.links()
        for discord_id, existing in links.items():
            if discord_id != user_id and existing.get(
                "vrchat_id"
            ) == vrchat_user_id:
                await self._remove_pending(user_id)
                message = (
                    "That VRChat account is already linked to another Discord account. "
                    "That user must unlink it first."
                )
                await self._log_link_failure_for_user(
                    user,
                    entry,
                    "That VRChat account is already linked to another Discord account.",
                )
                return message

        new_link = {
            "vrchat_id": vrchat_user_id,
            "vrchat_name": str(entry.get("vrchat_name") or vrchat_user_id),
            "age": entry.get("age") if isinstance(entry.get("age"), dict) else {},
        }
        if not new_link["age"]:
            try:
                vr_user = await self._vr_get_public_profile(vrchat_user_id)
            except VRChatError:
                pass
            else:
                new_link["vrchat_name"] = str(
                    vr_user.get("displayName") or new_link["vrchat_name"]
                )
                new_link["age"] = self._age_info(vr_user)
        links[user_id] = new_link
        await self.config.links.set(links)
        await self._remove_pending(user_id)
        await self._log_link_for_user(user, new_link, linked=True)

        lines = [
            f"Linked your Discord account to VRChat user **{entry.get('vrchat_name') or vrchat_user_id}** "
            f"(`{vrchat_user_id}`).",
            "You can now remove the code from your VRChat bio.",
        ]
        age = new_link.get("age") if isinstance(new_link.get("age"), dict) else {}
        if age.get("is_18plus"):
            lines.append("VRChat 18+ check: **Verified 18+** badge is shown.")
        else:
            lines.append(
                "VRChat 18+ check: Verified 18+ badge is not shown "
                "(hidden or not 18+ verified)."
            )

        synced_guilds = 0
        errors: List[str] = []
        for guild in self.bot.guilds:
            member = guild.get_member(user.id)
            if member is None:
                continue
            mappings = await self.config.guild(guild).mappings()
            age_role_id = await self.config.guild(guild).age_role_id()
            if not mappings and not age_role_id:
                continue
            try:
                result = await self._sync_member(member, mappings=mappings, reason="link")
            except VRChatError as exc:
                errors.append(f"{guild.name}: {exc}")
                continue
            synced_guilds += 1
            for error in result["errors"]:
                errors.append(f"{guild.name}: {error}")

        if synced_guilds:
            lines.append(f"Synced VRChat roles in {synced_guilds} server(s).")
        if errors:
            lines.append("Some roles could not be synced:")
            lines.extend(f"- {error}" for error in errors[:10])
            if len(errors) > 10:
                lines.append(f"...and {len(errors) - 10} more.")
        return "\n".join(lines)[:2000]

    @vrchatsync.command(name="agecheck")
    async def agecheck(
        self, ctx: commands.Context, member: Optional[discord.Member] = None
    ) -> None:
        """Check if a linked VRChat account shows the Verified 18+ badge."""
        target = member or ctx.author
        if target.id != ctx.author.id:
            allowed = await self.bot.is_owner(ctx.author)
            if not allowed and getattr(ctx, "guild", None) is not None:
                permissions = getattr(ctx.author, "guild_permissions", None)
                allowed = bool(permissions and permissions.manage_roles)
            if not allowed:
                await ctx.send(
                    "Only server admins can check another member's VRChat 18+ status."
                )
                return

        links = await self.config.links()
        link = links.get(str(target.id))
        if link is None:
            await ctx.send(f"{target.display_name} has not linked a VRChat account.")
            return
        try:
            user = await self._vr_get_user(str(link["vrchat_id"]))
        except VRChatError as exc:
            await ctx.send(f"Could not check the VRChat 18+ badge: {exc}")
            return

        age = self._age_info(user)
        link["age"] = age
        links[str(target.id)] = link
        await self.config.links.set(links)

        name = link.get("vrchat_name") or link.get("vrchat_id")
        if age["is_18plus"]:
            message = f"VRChat account **{name}** shows the **Verified 18+** badge."
        else:
            status = age["status"] or "unknown"
            message = (
                f"VRChat account **{name}** does not show the **Verified 18+** badge. "
                f"Current VRChat age status: `{status}`."
            )
            if status.strip().lower() == "verified":
                message += " That is the age verified badge, not the 18+ badge."
            message += (
                " VRChat only shows 18+ to other users when the user displays the Verified 18+ badge. "
                "A hidden badge or age verification alone does not count."
            )

        if isinstance(target, discord.Member):
            target_guilds = [target.guild]
        else:
            target_guilds = [
                guild
                for guild in self.bot.guilds
                if guild.get_member(target.id) is not None
            ]
        applied: List[str] = []
        for guild in target_guilds:
            age_role_id = await self.config.guild(guild).age_role_id()
            if not age_role_id:
                continue
            member = guild.get_member(target.id)
            if member is None:
                continue
            result: Dict[str, Any] = {
                "added": [],
                "removed": [],
                "errors": [],
                "discord_role": None,
            }
            await self._sync_discord_age_role(
                member,
                int(age_role_id),
                age_known=True,
                is_18plus=bool(age["is_18plus"]),
                result=result,
            )
            if result["discord_role"] or result["errors"]:
                await self._log_role_sync(member, result)
            if result["discord_role"]:
                action = (
                    "Added"
                    if result["discord_role"]["action"] == "added"
                    else "Removed"
                )
                applied.append(f"{action} the 18+ role in **{guild.name}**.")
            for error in result["errors"]:
                applied.append(f"{guild.name}: {error}")
        if applied:
            message += "\n" + "\n".join(applied)
        await ctx.send(message[:2000])

    @vrchatsync.command(name="unlink")
    async def unlink(self, ctx: commands.Context) -> None:
        """Remove your Discord-to-VRChat link."""
        links = await self.config.links()
        old_link = links.get(str(ctx.author.id))
        if old_link is None:
            await ctx.send("Your Discord account is not linked to a VRChat account.")
            return
        links.pop(str(ctx.author.id), None)
        await self.config.links.set(links)
        pending = await self.config.pending()
        pending.pop(str(ctx.author.id), None)
        await self.config.pending.set(pending)
        await self._log_link_for_user(ctx.author, old_link, linked=False)
        await ctx.send(
            "Unlinked your VRChat account. Existing VRChat group roles are left as they are."
        )

    # ---- role mapping (server admins)

    @vrchatsync.group(name="roles", invoke_without_command=True)
    @commands.guild_only()
    async def roles(self, ctx: commands.Context) -> None:
        """Manage Discord role to VRChat group role mappings."""
        await ctx.send_help(ctx.command)

    @roles.command(name="add")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_roles=True)
    async def roles_add(
        self,
        ctx: commands.Context,
        discord_role: discord.Role,
        group_id: str,
        vrchat_role_id: str,
        require_18plus: bool = False,
    ) -> None:
        """Map a Discord role to a VRChat group role. Set require_18plus to true to require the Verified 18+ badge."""
        if not self._is_group_id(group_id):
            await ctx.send("That is not a VRChat group ID. It must start with `grp_`.")
            return
        if not self._is_group_role_id(vrchat_role_id):
            await ctx.send(
                "That is not a VRChat group role ID. It must start with `grol_`. "
                "Use `grouproles <group_id>` to list role IDs."
            )
            return

        mappings = await self.config.guild(ctx.guild).mappings()
        for mapping in mappings:
            if (
                int(mapping.get("discord_role_id", 0)) == discord_role.id
                and mapping.get("group_id") == group_id
                and mapping.get("role_id") == vrchat_role_id
            ):
                mapping["require_18plus"] = bool(require_18plus)
                await self.config.guild(ctx.guild).mappings.set(mappings)
                await ctx.send(
                    "Updated the existing mapping. Require Verified 18+ badge: "
                    f"{'yes' if require_18plus else 'no'}."
                )
                return

        mappings.append(
            {
                "discord_role_id": discord_role.id,
                "group_id": group_id,
                "role_id": vrchat_role_id,
                "require_18plus": bool(require_18plus),
            }
        )
        await self.config.guild(ctx.guild).mappings.set(mappings)
        await ctx.send(
            f"Mapped Discord role {discord_role.mention} to VRChat group `{group_id}` "
            f"role `{vrchat_role_id}`. Require Verified 18+ badge: "
            f"{'yes' if require_18plus else 'no'}. Run `sync` to apply it now."
        )

    @roles.command(name="remove")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_roles=True)
    async def roles_remove(
        self,
        ctx: commands.Context,
        discord_role: discord.Role,
        group_id: str,
        vrchat_role_id: str,
    ) -> None:
        """Remove one Discord role to VRChat group role mapping."""
        mappings = await self.config.guild(ctx.guild).mappings()
        kept = [
            mapping
            for mapping in mappings
            if not (
                int(mapping.get("discord_role_id", 0)) == discord_role.id
                and mapping.get("group_id") == group_id
                and mapping.get("role_id") == vrchat_role_id
            )
        ]
        if len(kept) == len(mappings):
            await ctx.send("No mapping matches that Discord role, group ID and VRChat role ID.")
            return
        await self.config.guild(ctx.guild).mappings.set(kept)
        await ctx.send(
            f"Removed the mapping for {discord_role.mention} to group `{group_id}` "
            f"role `{vrchat_role_id}`."
        )

    @roles.command(name="list")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_roles=True)
    async def roles_list(self, ctx: commands.Context) -> None:
        """List the Discord role to VRChat group role mappings."""
        mappings = await self.config.guild(ctx.guild).mappings()
        if not mappings:
            await ctx.send(
                "No role mappings are set. Use `roles add <discord_role> <group_id> <vrchat_role_id>`."
            )
            return
        lines = ["VRChat role mappings:"]
        for mapping in mappings:
            role_id = int(mapping.get("discord_role_id", 0))
            discord_role = ctx.guild.get_role(role_id)
            role_label = (
                discord_role.mention if discord_role else f"deleted role ({role_id})"
            )
            age_note = (
                " (requires VRChat Verified 18+ badge)"
                if mapping.get("require_18plus")
                else ""
            )
            lines.append(
                f"{role_label} -> group `{mapping.get('group_id')}` "
                f"role `{mapping.get('role_id')}`{age_note}"
            )
        await ctx.send("\n".join(lines)[:2000])

    @vrchatsync.command(name="grouproles")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_roles=True)
    async def grouproles(self, ctx: commands.Context, group_id: str) -> None:
        """List the roles of a VRChat group so you can copy their IDs."""
        if not self._is_group_id(group_id):
            await ctx.send("That is not a VRChat group ID. It must start with `grp_`.")
            return
        try:
            roles = await self._vr_get_group_roles(group_id)
        except VRChatError as exc:
            await ctx.send(f"Could not load the VRChat group roles: {exc}")
            return
        if not roles:
            await ctx.send(f"No roles found for VRChat group `{group_id}`.")
            return
        lines = [f"Roles in VRChat group `{group_id}`:"]
        for role in roles:
            if not isinstance(role, dict):
                continue
            flags = []
            if role.get("defaultRole"):
                flags.append("default")
            if role.get("isManagementRole"):
                flags.append("management")
            suffix = f" ({', '.join(flags)})" if flags else ""
            lines.append(f"`{role.get('id')}` - {role.get('name')}{suffix}")
        await ctx.send("\n".join(lines)[:2000])

    @vrchatsync.command(name="setagerole")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_roles=True)
    async def setagerole(
        self, ctx: commands.Context, role: Optional[discord.Role] = None
    ) -> None:
        """Set the Discord role given to linked members who show the VRChat Verified 18+ badge. Leave empty to disable."""
        if role is None:
            await self.config.guild(ctx.guild).age_role_id.set(None)
            await ctx.send("Disabled the Discord 18+ role for this server.")
            return
        me = ctx.guild.me
        if not me.guild_permissions.manage_roles:
            await ctx.send("I need the Manage Roles permission to manage that role.")
            return
        if role.position >= me.top_role.position:
            await ctx.send(
                f"I cannot manage {role.mention} because it is above my top role. "
                "Move my role above it and try again."
            )
            return
        await self.config.guild(ctx.guild).age_role_id.set(role.id)
        await ctx.send(
            f"Linked members who show the VRChat **Verified 18+** badge will get "
            f"{role.mention}. Run `sync` to apply it now."
        )

    @vrchatsync.command(name="setlogchannel")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    async def setlogchannel(
        self, ctx: commands.Context, channel: Optional[discord.TextChannel] = None
    ) -> None:
        """Set the channel for VRChat link and role sync logs. Leave empty to disable."""
        if channel is None:
            await self.config.guild(ctx.guild).log_channel_id.set(None)
            await ctx.send("Disabled VRChat sync logging for this server.")
            return
        permissions = channel.permissions_for(ctx.guild.me)
        if not (permissions.send_messages and permissions.embed_links):
            await ctx.send(
                "I need Send Messages and Embed Links permissions in that channel."
            )
            return
        await self.config.guild(ctx.guild).log_channel_id.set(channel.id)
        await ctx.send(f"VRChat sync logs will go to {channel.mention}.")

    @vrchatsync.command(name="sync")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_roles=True)
    async def sync(
        self, ctx: commands.Context, member: Optional[discord.Member] = None
    ) -> None:
        """Sync VRChat group roles and the Discord 18+ role for linked members in this server."""
        mappings = await self.config.guild(ctx.guild).mappings()
        age_role_id = await self.config.guild(ctx.guild).age_role_id()
        if not mappings and not age_role_id:
            await ctx.send(
                "No role mappings or Discord 18+ role are set for this server. "
                "Use `roles add` or `setagerole` first."
            )
            return

        cookies = await self.config.cookies()
        service_user_id = await self.config.service_user_id()
        if not cookies or not service_user_id:
            await ctx.send(
                "The VRChat service account is not logged in. A bot owner must run `login` first."
            )
            return

        links = await self.config.links()
        if member is not None:
            if str(member.id) not in links:
                await ctx.send(f"{member.display_name} has not linked a VRChat account.")
                return
            try:
                async with ctx.typing():
                    result = await self._sync_member(member, mappings=mappings, reason="manual sync")
            except VRChatError as exc:
                await ctx.send(f"Sync failed: {exc}")
                return
            await ctx.send(self._format_sync_result(member, result))
            return

        targets: List[discord.Member] = []
        for discord_id in links:
            try:
                member_id = int(discord_id)
            except (TypeError, ValueError):
                continue
            target = ctx.guild.get_member(member_id)
            if target is not None:
                targets.append(target)
        if not targets:
            await ctx.send("No linked members were found in this server.")
            return

        added = 0
        removed = 0
        errors: List[str] = []
        semaphore = asyncio.Semaphore(3)

        async def run(target: discord.Member) -> None:
            nonlocal added, removed
            async with semaphore:
                result = await self._sync_member(
                    target, mappings=mappings, reason="bulk sync"
                )
            added += len(result["added"])
            removed += len(result["removed"])
            for error in result["errors"]:
                errors.append(f"{target.display_name}: {error}")

        try:
            async with ctx.typing():
                await asyncio.gather(*(run(target) for target in targets))
        except VRChatError as exc:
            await ctx.send(f"Sync failed: {exc}")
            return

        lines = [
            f"Synced {len(targets)} linked member(s). "
            f"Added {added} VRChat role(s), removed {removed}."
        ]
        if errors:
            lines.append("Errors:")
            lines.extend(f"- {error}" for error in errors[:10])
            if len(errors) > 10:
                lines.append(f"...and {len(errors) - 10} more.")
        await ctx.send("\n".join(lines)[:2000])
