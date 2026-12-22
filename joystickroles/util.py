"""Pure helpers for JoystickRoles: no Discord, no network.

Everything here is unit tested (see tests/test_util.py). The Joystick docs do not
yet document the subscription-tier fields, so the extractors are deliberately
defensive: they try several plausible key names and return None when unsure.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, Mapping, Optional, Set, Tuple
from urllib.parse import parse_qs, urlparse

# Unambiguous alphabet (no 0/O, 1/I/L) so codes are easy to type in chat.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
LINK_TTL_SECONDS = 600

_LINK_RE = re.compile(r"^\s*!link\s+([A-Za-z0-9-]{4,24})\s*$")

_TIER_KEYS = (
    "tier_name",
    "tier",
    "tier_id",
    "tier_level",
    "subscription_tier",
    "plan_name",
    "plan",
    "level",
)
_TIER_INNER_KEYS = ("name", "title", "slug", "id", "level")
_USER_KEYS = ("username", "subscriber", "user", "viewer", "author")


# --------------------------------------------------------------------------- names


def normalize_username(name: Any) -> Optional[str]:
    """Lowercase, strip whitespace and a leading '@'. Returns None if empty/not text."""
    if not isinstance(name, str):
        return None
    cleaned = name.strip().lstrip("@").strip().lower()
    return cleaned or None


def normalize_tier(value: Any) -> Optional[str]:
    """Tier values may be names ("Gold"), numbers (2) or ids; compare them as lowercase text."""
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (str, int, float)):
        return None
    text = str(value).strip().lower()
    return text or None


# --------------------------------------------------------------------------- link codes


def new_link_code(length: int = 8) -> str:
    """Random code like 'K7QM-3XWD'. Uses `secrets`, so it is not guessable."""
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))
    half = length // 2
    return f"{raw[:half]}-{raw[half:]}"


def parse_link_command(text: Any) -> Optional[str]:
    """Return the code from a chat line like '!link K7QM-3XWD', else None."""
    if not isinstance(text, str):
        return None
    match = _LINK_RE.match(text)
    return match.group(1).upper() if match else None


# --------------------------------------------------------------------------- OAuth input


def parse_auth_input(text: str) -> Tuple[Optional[str], Optional[str]]:
    """Accept either a bare code or the full redirected URL; return (code, state)."""
    text = (text or "").strip().strip("<>").strip()
    if not text:
        return None, None
    if "://" in text or text.startswith("?") or "code=" in text:
        # A full URL has its query after '?'; a pasted fragment like "code=abc&state=s" is the query itself.
        query_string = urlparse(text).query if "://" in text or "?" in text else text
        query = parse_qs(query_string)
        code = (query.get("code") or [None])[0]
        state = (query.get("state") or [None])[0]
        return code, state
    return text, None


# --------------------------------------------------------------------------- event payloads


def _inner_tier(value: Any) -> Optional[str]:
    if isinstance(value, Mapping):
        for key in _TIER_INNER_KEYS:
            if key in value:
                tier = normalize_tier(value[key])
                if tier:
                    return tier
        return None
    return normalize_tier(value)


def _tier_from(source: Any) -> Optional[str]:
    if source is None or isinstance(source, bool):
        return None
    if isinstance(source, (str, int, float)):
        # A bare value, e.g. a chat message whose `subscription` is just "Gold".
        return normalize_tier(source)
    if isinstance(source, Mapping):
        for key in _TIER_KEYS:
            if key in source:
                tier = _inner_tier(source[key])
                if tier:
                    return tier
        if "subscription" in source:
            return _tier_from(source["subscription"])
    return None


def extract_tier(*sources: Any) -> Optional[str]:
    """First tier found in any source (dicts or bare values), normalised; None if unknown."""
    for source in sources:
        tier = _tier_from(source)
        if tier:
            return tier
    return None


def extract_username(data: Any) -> Optional[str]:
    """Pull a username out of an event's `data` object, whatever shape it takes."""
    if not isinstance(data, Mapping):
        return None
    for key in _USER_KEYS:
        value = data.get(key)
        if isinstance(value, str):
            name = normalize_username(value)
        elif isinstance(value, Mapping):
            name = normalize_username(value.get("username"))
        else:
            name = None
        if name:
            return name
    return None


# --------------------------------------------------------------------------- role planning


@dataclass(frozen=True)
class RolePlan:
    add: FrozenSet[int]
    remove: FrozenSet[int]
    target: Optional[int]


def plan_roles(
    *,
    is_subscriber: bool,
    tier: Optional[str],
    tier_roles: Mapping[str, int],
    default_role: Optional[int],
    current_role_ids: Iterable[int],
    base_role: Optional[int] = None,
) -> RolePlan:
    """Decide which managed roles to add/remove for one member.

    * Only roles this cog manages (base role + mapped tier roles + default role) are ever touched.
    * Not a subscriber -> every managed role they hold is removed.
    * Subscriber -> the base role (if set, every subscriber gets it) plus their tier role.
      Tier role = the mapped role for their tier, else the default role if set.
    * If the tier part can't be placed (unmapped tier, no default role) we only add the base
      role and never strip anything: removing a role we can't justify is worse than keeping it.
    """
    current: Set[int] = set(current_role_ids)
    managed: Set[int] = {int(r) for r in tier_roles.values()}
    if default_role:
        managed.add(int(default_role))
    if base_role:
        managed.add(int(base_role))

    if not is_subscriber:
        return RolePlan(frozenset(), frozenset(managed & current), None)

    tier_target: Optional[int] = None
    if tier is not None and tier in tier_roles:
        tier_target = int(tier_roles[tier])
    elif default_role:
        tier_target = int(default_role)

    wanted: Set[int] = set()
    if base_role:
        wanted.add(int(base_role))
    if tier_target is not None:
        wanted.add(tier_target)

    if tier_target is None:
        return RolePlan(frozenset(wanted - current), frozenset(), int(base_role) if base_role else None)

    return RolePlan(
        add=frozenset(wanted - current),
        remove=frozenset((managed & current) - wanted),
        target=tier_target,
    )


def merge_subscribers(
    known: Mapping[str, Mapping[str, Any]],
    current: Iterable[str],
    now: int,
) -> Tuple[Dict[str, Dict[str, Any]], Set[str], Set[str]]:
    """Merge the authoritative subscriber list into our remembered tier state.

    Returns (new_state, added, expired). Known tiers are kept for people still subscribed;
    people missing from `current` are dropped (expired).
    """
    current_set = {n for n in (normalize_username(u) for u in current) if n}
    new_state: Dict[str, Dict[str, Any]] = {}
    for username in current_set:
        previous = known.get(username)
        new_state[username] = {
            "tier": previous.get("tier") if previous else None,
            "ts": previous.get("ts", now) if previous else now,
        }
    return new_state, current_set - set(known), set(known) - current_set
