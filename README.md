# Joystick Cogs

Red-DiscordBot cogs for Joystick.tv and VRChat community role sync.

## Cogs in this repo

### [JoystickRoles](joystickroles/README.md) (`joystickroles`)

Gives Discord roles to Joystick.tv subscribers, **per subscription tier**, and removes them when the subscription ends. It links Joystick accounts with a one-time chat code, keeps a live gateway connection, and rechecks the real subscriber list every 30 minutes.

### [VRChatGroupSync](vrchatgroupsync/README.md) (`vrchatgroupsync`)

Links Discord users to VRChat accounts, then adds or removes VRChat group roles based on mapped Discord roles. It also checks the VRChat **Verified 18+** badge, can give a Discord 18+ role when the badge is shown, can require it for a mapping, and logs links and role changes to a channel. It is separate from other VRChat linking cogs and keeps its own data.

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
[p]load joystickroles
[p]load vrchatgroupsync
```

`[p]` is your bot's command prefix.

## Setup for each cog

Full setup steps are in each cog's folder:

- [JoystickRoles setup](joystickroles/README.md)
- [VRChatGroupSync setup](vrchatgroupsync/README.md)

## Updates

```
[p]repo update joystick-cogs
[p]cog update
```

If a cog does not reload by itself after an update, run `[p]reload <cogname>`.
