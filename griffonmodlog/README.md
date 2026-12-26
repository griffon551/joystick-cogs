# GriffonModLog

A rework of [ExtendedModLog](https://github.com/TrustyJAID/Trusty-cogs/tree/master/extendedmodlog) by RePulsR and TrustyJAID, for Red-DiscordBot 3.5+.

It logs server changes and adds two things the original does not have:

1. **Split log channels.** All message and thread logs can go to one channel, and all join, leave and invite logs can go to another channel.
2. **Named permanent invites.** You can create several never-expiring invites to the same channel, give each a name, and the join and leave embeds show the invite link and the name.

## Install

```
[p]repo add joystick-cogs https://github.com/griffon551/joystick-cogs main
[p]cog install joystick-cogs griffonmodlog
[p]load griffonmodlog
```

You need the **Manage Server** permission for invite tracking and creating named invites. The bot also needs **Embed Links** in each log channel. Message content logging needs the **Message Content** intent in the bot settings.

## Quick setup

```
[p]gmodlog setchannel messages #message-logs
[p]gmodlog setchannel joins #join-logs
```

`setchannel` sets the channel for every event in the group and turns those events on.

| Group | Events |
| --- | --- |
| `messages` | `message_edit`, `message_delete`, `thread_change`, `thread_delete` |
| `joins` | `user_join`, `user_left`, `invite_created`, `invite_deleted` |

To put one event in its own channel, name the event directly:

```
[p]gmodlog setchannel message_delete #delete-logs
[p]gmodlog setchannel role_change #role-logs
[p]gmodlog setchannel all #everything
```

If an event has no channel of its own, it uses the core modlog channel set with `[p]modlogset channel`.

## Named invites

Create one permanent invite per source, for example YouTube, a Discord partner, or a TikTok:

```
[p]gmodlog invites add #general youtube
[p]gmodlog invites add #general partner-server
[p]gmodlog invites list
[p]gmodlog invites remove youtube
[p]gmodlog invites revoke youtube
```

- `add` makes a permanent invite (never expires, no use limit) and saves the name next to the invite code.
- `list` shows each name, code, link, channel, creator, and use count.
- `remove` stops tracking the invite. The invite still works on Discord.
- `revoke` deletes the invite on Discord and stops tracking it.

Names must be unique in a server. An invite made by hand in Discord can also be tracked: delete it if the bot should not log it, or leave it out of the list.

## Join and leave embeds

**Member joined (`user_join`)**

| Field | Value |
| --- | --- |
| Joined | Member mention |
| Username | Name |
| User ID | Snowflake ID |
| Account Created | Date and relative time |
| Invited By | Inviter |
| Invite Link | Full `discord.gg` link |
| Invite Name | Saved name, `Unnamed invite` for untracked invites, or `Unknown` |

**Member left (`user_left`)**

| Field | Value |
| --- | --- |
| Left | Member mention |
| Username | Name |
| User ID | Snowflake ID |
| Joined | Join date |
| Time in Server | Join time to leave time |
| Invite Link | Invite used to join |
| Invite Name | Saved name |
| Invited By | Inviter |
| Kicked By | Moderator, only if the member was kicked |

## How invite tracking works

Discord does not tell bots which invite a member used. The bot compares each invite's use count before and after the join. It checks every 5 minutes and after every join, and it prefers named invites when two counts rise together.

Limits to know:

- If two members join at almost the same moment, the bot may link both to one invite. It cannot tell them apart.
- A member who joined before the cog was loaded has no saved join record. The leave embed shows `Unknown` for the invite and uses the member's own join date for the duration.
- A named invite deleted by hand on Discord is removed from the list by the `invite_deleted` event.
- Join records are removed when the member leaves. Members can also request deletion.

## All events

`message_edit`, `message_delete`, `user_change`, `role_change`, `role_create`, `role_delete`, `voice_change`, `user_join`, `user_left`, `channel_change`, `channel_create`, `channel_delete`, `thread_change`, `thread_create`, `thread_delete`, `guild_change`, `emoji_change`, `stickers_change`, `commands_used`, `invite_created`, `invite_deleted`.

Each event has settings for: on/off, channel, embed or plain text, colour, and emoji. Use the commands below.

## Commands

All commands need **Manage Server**.

| Command | What it does |
| --- | --- |
| `[p]gmodlog` or `[p]gmodlog settings` | Show each event, its on/off state, and its channel |
| `[p]gmodlog setchannel <event\|group> <channel>` | Set the channel and turn the event or group on |
| `[p]gmodlog toggle <event\|group> [true\|false]` | Turn an event or group on or off |
| `[p]gmodlog embeds <event\|group> [true\|false]` | Use embeds or plain text |
| `[p]gmodlog bots <event> [true\|false]` | Include bot activity for `message_edit`, `message_delete`, `user_change`, or `voice_change` |
| `[p]gmodlog commandlevel <levels...>` | Command privilege levels to log with `commands_used`, for example `MOD ADMIN` |
| `[p]gmodlog ignore channel\|user <target>` | Skip a channel or user in logs |
| `[p]gmodlog unignore channel\|user <target>` | Stop skipping it |
| `[p]gmodlog invites add\|list\|remove\|revoke ...` | Named invite management |

The command group also answers to `[p]griffonmodlog`.

## Notes

- The cog keeps its own settings. It does not read settings from ExtendedModLog. Remove ExtendedModLog before you load this one, so the two do not both log.
- Data is stored with Red's Config under its own identifier.
- Credits: original ExtendedModLog by RePulsR and TrustyJAID; this rework is by griffon551.
