# VRChatGroupSync: VRChat account links and group roles for Red-DiscordBot

Links Discord users to VRChat accounts and adds or removes VRChat group roles based on mapped Discord roles. It also checks the VRChat **Verified 18+** badge, can give a Discord 18+ role when the badge is shown, can require it for a mapping, and logs link results and role changes to a channel.

This cog is separate from other VRChat linking cogs. It keeps its own links, mappings, and VRChat service account. You can run it next to another linking cog.

## What it does

* **Account links**: a user runs `link` and gets a DM. The user sends their VRChat profile link in the DM. The bot sends a one-time code and a **Verify profile code** button. The bot checks the VRChat profile bio, then DMs success or failure and logs the result.
* **Role sync**: server admins map a Discord role to a VRChat group and role. The bot adds or removes the VRChat role when the Discord role changes. It also syncs on demand and after linking.
* **18+ check**: the bot checks the VRChat profile field `ageVerificationStatus` for exactly `"18+"`. This is the **Verified 18+** badge. Age verification alone (`ageVerified`) does not pass. When the badge is shown, the bot can give a linked member a chosen Discord 18+ role. When the badge is not shown, the bot removes that Discord role.
* **Logs**: link results (linked, unlinked, or failed), role additions, and role removals can go to a log channel. Role removal logs confirm when VRChat no longer lists the role.
* **Automatic sync**: when a Discord role changes, the bot updates the linked VRChat account.

## Requirements

* Redbot 3.5 or newer on Python 3.8 to 3.11. Redbot 3.5 does not support Python 3.12 or newer.
* Discord **Server Members Intent** and **Message Content Intent** enabled for the bot.
* A separate VRChat service account that is in your VRChat group and can assign group roles.
* The cog uses `aiohttp`, which comes with Redbot. There are no extra packages to install.

## Install the cog

```
[p]load downloader
[p]repo add joystick-cogs https://github.com/griffon551/joystick-cogs main
[p]cog install joystick-cogs vrchatgroupsync
[p]load vrchatgroupsync
```

`[p]` is your bot's command prefix. This cog uses prefix commands only. It does not add slash commands.

## Discord settings

1. In the Discord Developer Portal, enable **Server Members Intent** and **Message Content Intent** for the bot.
2. Give the bot **Send Messages** and **Embed Links** in the log channel you plan to use.
3. Optional: give the bot **Manage Messages** in servers so it can delete `link` commands and keep the channel clean. Without it, the command message stays.
4. To manage the Discord 18+ role, give the bot **Manage Roles** and move its role above the 18+ role in Server Settings > Roles.

## Prepare the VRChat service account

1. Create a separate VRChat account for the bot. Do not use your personal account.
2. Join the VRChat group with that account.
3. Give it a group role with the **Assign Roles** permission. If the bot cannot read members, also allow it to view all group members.
4. Users must join the VRChat group themselves before the bot can give them roles.

## Sign in the VRChat account (bot owner only)

Use a DM with the bot so the login messages stay private:

1. `[p]vrchatsync setaccount`
2. Click the **Set VRChat account** button. A private Discord form opens.
3. Type the VRChat username and password in the form and submit it.
4. `[p]vrchatsync login`
5. If VRChat asks for a code: `[p]vrchatsync verify <code>`
6. Check with `[p]vrchatsync status`

The password goes only in the private form, not in a channel message. If you type a password after `setaccount`, the bot does not save it and asks you to use the form instead.

If you run `setaccount` in a server, the bot sends the button to you in a DM and posts a short note in the server. It does not post the form in the channel. If the bot cannot DM you, it shows the button in the channel instead, but the password still goes only in the private form. Run `login` and `verify` in a DM with the bot.

The password is stored in Redbot's config in plain text, like other Red secrets. Protect the bot's data folder. VRChat may expire the session later. Run `login` again when that happens.

If the session expires during an automatic role sync, the bot DMs the bot owner. It sends at most one alert per hour. The alert says to run `login` again. After you sign in, run `vrchatsync sync` in each server to apply roles missed while the session was down. A new login resets the alert cooldown.

## Set up a server (server admins)

1. Get the group and role IDs: `[p]vrchatsync grouproles <grp_id>`
2. Map a Discord role to a VRChat role:
   `[p]vrchatsync roles add @DiscordRole <grp_id> <grol_id>`
   Add `true` at the end to require the **Verified 18+** badge.
3. Check your mappings: `[p]vrchatsync roles list`
4. Optional: set the Discord 18+ role: `[p]vrchatsync setagerole @18Plus`
5. Set the log channel: `[p]vrchatsync setlogchannel #logs`
6. Apply roles to linked users now: `[p]vrchatsync sync`

After this, the bot syncs roles by itself when a Discord role changes.

## User steps

1. Run `[p]vrchatsync link` in the server. The bot deletes your command and sends you a DM. The bot needs **Manage Messages** to delete the command. If the bot cannot DM you, enable direct messages from server members and run `link` again. In that case only, the bot posts a short error in the channel.
2. In the DM, send the link to your VRChat profile, like `https://vrchat.com/home/user/usr_...`. You can also send your VRChat user ID, which starts with `usr_`. You have 15 minutes.
3. The bot finds your VRChat account and sends a code and a **Verify profile code** button.
4. Put the code in your VRChat profile bio and save it.
5. Click **Verify profile code** in the DM.
6. The bot checks the bio and DMs success or failure. On success, it saves the link, checks the 18+ badge, updates the Discord 18+ role if one is set, and syncs roles right away. On failure, it says why and keeps the pending link so you can fix it and click again. If the code expired, run `link` again.
7. You can remove the code from your bio after linking.
8. Run `[p]vrchatsync agecheck` to check the 18+ badge again later and update the Discord 18+ role.
9. Run `[p]vrchatsync unlink` to remove the link. It does not remove VRChat roles.

## Log channel

Run `[p]vrchatsync setlogchannel #channel` to set the log channel. Run it with no channel to turn logging off. The bot needs **Send Messages** and **Embed Links** in that channel.

Logs include:

* Account linked: Discord user, VRChat name and ID, and 18+ badge status.
* Account unlinked: the same details.
* Account link failed: Discord user, the attempted VRChat profile or ID, and the reason. No link is saved.
* VRChat roles added or removed: Discord user, VRChat account, group, role name and ID. Each removed role says **confirmed removed from the group** when the VRChat response no longer lists that role. If VRChat returns no role list, the log says the change is not confirmed.
* Discord 18+ role added or removed when the badge check changes it.
* Errors from VRChat or Discord.

Link logs go to every server where the user is a member and a log channel is set. Role logs go to the server where the role changed.

## 18+ badge check

The check passes only when `ageVerificationStatus` is exactly `"18+"`. The old `"verified"` status and the `ageVerified` field do not pass.

VRChat shows 18+ to other users only when the user chooses to display the Verified 18+ badge. A hidden badge, or age verification alone, counts as not 18+.

To set the Discord 18+ role, run `[p]vrchatsync setagerole @YourRole`. Run it with no role to turn this off. The bot needs **Manage Roles**, and its role must be above the 18+ role in Server Settings > Roles.

When the linked VRChat account shows the Verified 18+ badge, the bot adds the Discord 18+ role to the member. When the badge is not shown, the bot removes the Discord role. This happens on link, `agecheck`, and `sync`. The bot does not change the Discord 18+ role when a member's Discord roles change. This stops a loop with other bots or admins that also change roles.

For an 18+-only VRChat mapping, the bot only adds the VRChat group role when the user has the Discord role **and** shows the 18+ badge. It removes the VRChat role when the badge is not shown.

The badge status is saved on the link and refreshed on link, `sync`, `agecheck`, and role changes. Users can show or hide the badge in VRChat at any time, so run `agecheck` or `sync` to refresh it and update the Discord 18+ role.

## Commands

| Command | Who | What |
|---|---|---|
| `vrchatsync setaccount` | bot owner | Open a private form to store the VRChat service account. Do not pass the password as a command argument |
| `vrchatsync login` / `verify <code>` / `logout` / `status` | bot owner | Sign in, verify 2FA, sign out, or check the account |
| `vrchatsync link` | anyone | Start the link flow in a DM. The bot asks for your VRChat profile link and sends a code and **Verify profile code** button |
| `vrchatsync unlink` | anyone | Remove your VRChat account link |
| `vrchatsync agecheck [member]` | anyone (self); admins (other members) | Check the Verified 18+ badge and update the Discord 18+ role |
| `vrchatsync roles add <discord_role> <grp_id> <grol_id> [true]` | admin | Add or update a role mapping. `true` requires the 18+ badge |
| `vrchatsync roles remove <discord_role> <grp_id> <grol_id>` | admin | Remove a mapping |
| `vrchatsync roles list` | admin | List mappings |
| `vrchatsync grouproles <grp_id>` | admin | List VRChat group roles and IDs |
| `vrchatsync setagerole [@role]` | admin | Set or clear the Discord 18+ role given when the VRChat 18+ badge is shown |
| `vrchatsync setlogchannel [#channel]` | admin | Set or clear the log channel |
| `vrchatsync sync [member]` | admin | Sync VRChat roles and the Discord 18+ role for linked members |

## Notes and limits

* VRChat has no official public login for third-party bots. This cog uses the community VRChat API with a service account. The API is unofficial and can change.
* The bio check reads the VRChat public profile endpoint (`GET /profile/{user_id}`), not the user endpoint. The user endpoint can return an empty or old bio after the VRChat profile update.
* The cog cannot add users to a VRChat group. Linked users must already be group members.
* The bot does not take VRChat roles back when a user unlinks, unless a mapped Discord role changes.
* The bot removes the Discord 18+ role when the badge is hidden or not shown. Members who hide the badge are treated as not 18+.

## What has not been tested

The cog compiles and imports in Redbot 3.5.26 with 17 commands. It has not been tested live against Discord or VRChat. Expect to fix small things on first run.
