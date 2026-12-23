from pathlib import Path

path = Path("vrchatgroupsync/vrchatgroupsync.py")
text = path.read_text(encoding="utf-8")

replacements = [
    (
        'PENDING_SECONDS = 900\nCODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"',
        'PENDING_SECONDS = 900\nAUTH_ALERT_COOLDOWN_SECONDS = 3600\nCODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"',
    ),
    (
        '            links={},\n            pending={},\n        )\n        self.config.register_guild(mappings=[], log_channel_id=None, age_role_id=None)\n        self.session: Optional[aiohttp.ClientSession] = None\n        self.client: Optional[VRChatClient] = None',
        '            links={},\n            pending={},\n            auth_alert_last=0,\n        )\n        self.config.register_guild(mappings=[], log_channel_id=None, age_role_id=None)\n        self.session: Optional[aiohttp.ClientSession] = None\n        self.client: Optional[VRChatClient] = None\n        self._auth_alert_lock = asyncio.Lock()',
    ),
    (
        '    async def _persist_cookies(self) -> None:\n        if self.client is not None:\n            await self.config.cookies.set(dict(self.client.cookies))',
        '''    async def _persist_cookies(self) -> None:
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
                    )''',
    ),
    (
        '        except VRChatAuthError as exc:\n            log.warning("Skipped VRChat role sync for user %s: %s", after.id, exc)\n        except Exception:',
        '        except VRChatAuthError as exc:\n            log.warning("Skipped VRChat role sync for user %s: %s", after.id, exc)\n            await self._notify_owner_auth_failure(exc)\n        except Exception:',
    ),
    (
        "        await self.config.twofa_methods.set([])\n        await self._persist_cookies()\n        await ctx.send(\n            f\"Logged in to VRChat as **{user.get('displayName') or user.get('id')}**.\"\n        )",
        "        await self.config.twofa_methods.set([])\n        await self.config.auth_alert_last.set(0)\n        await self._persist_cookies()\n        await ctx.send(\n            f\"Logged in to VRChat as **{user.get('displayName') or user.get('id')}**.\"\n        )",
    ),
]
for old, new in replacements:
    if old not in text:
        raise SystemExit("Missing target block: " + old[:80])
    if text.count(old) != 1:
        raise SystemExit("Target block is not unique: " + old[:80])
    text = text.replace(old, new, 1)
path.write_text(text, encoding="utf-8")

readme = Path("vrchatgroupsync/README.md")
readme_text = readme.read_text(encoding="utf-8")
old = "The password is stored in Redbot's config in plain text, like other Red secrets. Protect the bot's data folder. VRChat may expire the session later. Run `login` again when that happens."
new = old + "\n\nIf the session expires during an automatic role sync, the bot DMs the bot owner. It sends at most one alert per hour. The alert says to run `login` again. After you sign in, run `vrchatsync sync` in each server to apply roles missed while the session was down. A new login resets the alert cooldown."
if readme_text.count(old) != 1:
    raise SystemExit("README target missing or not unique")
readme.write_text(readme_text.replace(old, new, 1), encoding="utf-8")

root = Path("README.md")
root_text = root.read_text(encoding="utf-8")
old = "The bot checks the 18+ badge on link, `agecheck`, `sync`, and role changes. It logs links, unlinks, role additions, role removals, and 18+ role changes to a channel, with confirmation when VRChat returns the role list."
new = old + " If the VRChat session expires during an automatic role sync, the bot DMs the bot owner at most once per hour."
if root_text.count(old) != 1:
    raise SystemExit("Root README target missing or not unique")
root.write_text(root_text.replace(old, new, 1), encoding="utf-8")
print("Patch applied")
