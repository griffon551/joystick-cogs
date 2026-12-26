# Joystick Cogs

Red-DiscordBot cogs for Joystick.tv and VRChat community role sync.

## Cogs in this repo

### [JoystickRoles](joystickroles/README.md) (`joystickroles`)

Gives Discord roles to Joystick.tv subscribers, **per subscription tier**, and removes them when the subscription ends. It links Joystick accounts with a one-time chat code, keeps a live gateway connection, and rechecks the real subscriber list every 30 minutes.

### [VRChatGroupSync](vrchatgroupsync/README.md) (`vrchatgroupsync`)

Links Discord users to VRChat accounts: the user runs `link`, the bot deletes the command and sends a DM, the user sends their VRChat profile link in that DM, and clicks a button after adding a one-time code to the VRChat profile bio. The bot DMs the result. It then syncs roles in both directions:

* **Discord role to VRChat group role**: map a Discord role to a VRChat group and role. The bot adds or removes the VRChat role when the Discord role changes. Add `true` to a mapping to also require the VRChat Verified 18+ badge.
* **VRChat Verified 18+ badge to Discord role**: choose a Discord 18+ role with `setagerole`. The bot adds it when the linked VRChat account shows the **Verified 18+** badge and removes it when the badge is not shown. Age verification alone or a hidden badge does not count as 18+.

The bot checks the 18+ badge on link, `agecheck`, `sync`, and role changes. It changes the Discord 18+ role only on link, `agecheck`, and `sync`, not on role changes. It logs link results (linked, unlinked, or failed), role additions, role removals, and 18+ role changes to a channel, with confirmation when VRChat returns the role list. If the VRChat session expires during an automatic role sync, the bot DMs the bot owner at most once per hour. The VRChat service account is set up with a private form: running `setaccount` in a server sends the button to the bot owner by DM, so the password is never typed in a channel. It is separate from other VRChat linking cogs and keeps its own data.

### [GriffonModLog](griffonmodlog/README.md) (`griffonmodlog`)

A rework of ExtendedModLog. It logs message edits and deletes, threads, member changes, roles, channels, voice, server changes, emojis, stickers, invites, and commands. It can send all message and thread logs to one channel, and all join, leave, and invite logs to another channel. It can also create several permanent named invites to the same channel, and shows the invite link, invite name, and inviter on join and leave embeds, with the time in the server on the leave embed.

## Install on Redbot

Load Downloader first:

```
[p]load downloader
```

Add this repo:

```
[p]repo add joystick-cogs https://github.com/griffon551/joystick-cogs main
```

List and install the cogs you want:

```
[p]cog list joystick-cogs
[p]cog install joystick-cogs joystickroles
[p]cog install joystick-cogs vrchatgroupsync
[p]cog install joystick-cogs griffonmodlog
[p]load joystickroles
[p]load vrchatgroupsync
[p]load griffonmodlog
```

`[p]` is your bot's command prefix.

## Setup for each cog

Full setup steps are in each cog's folder:

- [JoystickRoles setup](joystickroles/README.md)
- [VRChatGroupSync setup](vrchatgroupsync/README.md)
- [GriffonModLog setup](griffonmodlog/README.md)

## Updates

```
[p]repo update joystick-cogs
[p]cog update
```

If a cog does not reload by itself after an update, run `[p]reload <cogname>`.
