"""Default settings for GriffonModLog."""

from __future__ import annotations

import copy

# Events that go to the shared "messages" log channel by default.
MESSAGE_LOG_EVENTS = ("message_edit", "message_delete", "thread_change", "thread_delete")
# Events that go to the shared "server joins" log channel by default.
JOIN_LOG_EVENTS = ("user_join", "user_left", "invite_created", "invite_deleted")

BASE_EVENT = {
    "enabled": False,
    "channel": None,
    "colour": None,
    "emoji": "",
    "embed": True,
}

DEFAULT_EVENTS = {
    "message_edit": {
        **BASE_EVENT,
        "emoji": "\N{MEMO}",
        "bots": False,
    },
    "message_delete": {
        **BASE_EVENT,
        "emoji": "\N{WASTEBASKET}\N{VARIATION SELECTOR-16}",
        "bots": False,
        "ignore_commands": False,
        "bulk_enabled": True,
        "bulk_individual": False,
        "cached_only": False,
    },
    "user_change": {
        **BASE_EVENT,
        "emoji": "\N{MAN}\N{ZERO WIDTH JOINER}\N{WRENCH}",
        "bots": True,
        "nicknames": True,
        "roles": True,
        "timeout": True,
        "flags": True,
        "boost": True,
    },
    "role_change": {**BASE_EVENT, "emoji": "\N{WAVING WHITE FLAG}\N{VARIATION SELECTOR-16}"},
    "role_create": {**BASE_EVENT, "emoji": "\N{WAVING WHITE FLAG}\N{VARIATION SELECTOR-16}"},
    "role_delete": {**BASE_EVENT, "emoji": "\N{WAVING WHITE FLAG}\N{VARIATION SELECTOR-16}"},
    "voice_change": {
        **BASE_EVENT,
        "emoji": "\N{MICROPHONE}",
        "bots": False,
    },
    "user_join": {**BASE_EVENT, "emoji": "\N{INBOX TRAY}\N{VARIATION SELECTOR-16}"},
    "user_left": {**BASE_EVENT, "emoji": "\N{OUTBOX TRAY}\N{VARIATION SELECTOR-16}"},
    "channel_change": {**BASE_EVENT},
    "channel_create": {**BASE_EVENT},
    "channel_delete": {**BASE_EVENT},
    "thread_change": {**BASE_EVENT},
    "thread_create": {**BASE_EVENT},
    "thread_delete": {**BASE_EVENT},
    "guild_change": {**BASE_EVENT, "emoji": "\N{HAMMER AND WRENCH}\N{VARIATION SELECTOR-16}"},
    "emoji_change": {**BASE_EVENT},
    "stickers_change": {**BASE_EVENT},
    "commands_used": {
        **BASE_EVENT,
        "emoji": "\N{ROBOT FACE}",
        "privs": ["MOD", "ADMIN", "GUILD_OWNER", "BOT_OWNER"],
    },
    "invite_created": {**BASE_EVENT},
    "invite_deleted": {**BASE_EVENT},
}

EVENT_NAMES = tuple(DEFAULT_EVENTS.keys())


def default_events() -> dict:
    return copy.deepcopy(DEFAULT_EVENTS)
