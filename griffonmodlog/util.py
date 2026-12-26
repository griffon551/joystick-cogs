"""Small helpers with no Redbot imports, so tests can load them alone."""

from __future__ import annotations

from typing import Dict, Iterable, Tuple

EVENT_COLORS = {
    "message_edit": 0xE67E22,
    "message_delete": 0x992D22,
    "user_change": 0x99AAB5,
    "role_change": 0x3498DB,
    "role_create": 0x3498DB,
    "role_delete": 0x206694,
    "voice_change": 0xE91E63,
    "user_join": 0x2ECC71,
    "user_left": 0x1ABC9C,
    "channel_change": 0x1ABC9C,
    "channel_create": 0x1ABC9C,
    "channel_delete": 0x11806A,
    "thread_change": 0x1ABC9C,
    "thread_create": 0x1ABC9C,
    "thread_delete": 0x11806A,
    "guild_change": 0x7289DA,
    "emoji_change": 0xF1C40F,
    "stickers_change": 0xF1C40F,
    "invite_created": 0x7289DA,
    "invite_deleted": 0x7289DA,
}


def invite_deltas(old_uses: Dict[str, int], current: Iterable[Tuple[str, int]]) -> Dict[str, int]:
    """Return invite codes whose use count went up since the last snapshot.

    An invite code that is not in the snapshot yet counts as starting at zero.
    That way an invite created while the bot was offline can still be matched.
    """
    deltas: Dict[str, int] = {}
    for code, uses in current:
        delta = int(uses) - int(old_uses.get(code, 0))
        if delta > 0:
            deltas[code] = delta
    return deltas


def pick_used_invite(deltas: Dict[str, int], named_codes: Iterable[str]) -> str | None:
    """Pick the invite code most likely used by one join.

    Named (tracked) invites win over other invites. Within a group, the
    biggest use increase wins, then the code, so the result is stable.
    """
    if not deltas:
        return None
    named = set(named_codes)
    return max(deltas.items(), key=lambda item: (item[0] in named, item[1], item[0]))[0]


def format_duration(seconds: float) -> str:
    """Turn a number of seconds into a short readable duration."""
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    if not parts:
        parts.append(f"{secs} second{'s' if secs != 1 else ''}")
    return ", ".join(parts)
