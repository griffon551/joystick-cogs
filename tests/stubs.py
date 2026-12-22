"""Minimal stand-ins for `discord` and `redbot` so the cog can be imported and driven in tests.

These are NOT a Red emulator: they cover only the surface JoystickRoles touches, which is
enough to test its event handling, linking and role-sync logic. Command decorators are no-ops.
"""

from __future__ import annotations

import copy
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _Accessor:
    """What `conf.value()` returns: awaitable AND an async context manager (like Red's)."""

    def __init__(self, value):
        self._value = value

    def __await__(self):
        return self._get().__await__()

    async def _get(self):
        return copy.deepcopy(self._value._read())

    async def __aenter__(self):
        self._tmp = copy.deepcopy(self._value._read())
        return self._tmp

    async def __aexit__(self, *exc):
        if exc[0] is None:
            self._value._write(self._tmp)


class _Value:
    def __init__(self, store, path, defaults):
        self._store, self._path, self._defaults = store, path, defaults

    def _read(self):
        node = self._store
        for key in self._path:
            if not isinstance(node, dict) or key not in node:
                return copy.deepcopy(self._defaults.get(self._path[-1]))
            node = node[key]
        return node

    def _write(self, value):
        node = self._store
        for key in self._path[:-1]:
            node = node.setdefault(key, {})
        node[self._path[-1]] = value

    def __call__(self):
        return _Accessor(self)

    async def set(self, value):
        self._write(value)


class _Group:
    def __init__(self, store, path, defaults):
        self._store, self._path, self._defaults = store, path, defaults

    def __getattr__(self, name):
        return _Value(self._store, self._path + [name], self._defaults)

    async def all(self):
        out = copy.deepcopy(self._defaults)
        node = self._store
        for key in self._path:
            node = node.get(key, {})
        out.update(copy.deepcopy(node))
        return out


class FakeConfig:
    def __init__(self):
        self._store = {"GLOBAL": {}, "GUILD": {}}
        self._gdefaults, self._globaldefaults = {}, {}

    @classmethod
    def get_conf(cls, *a, **k):
        return cls()

    def register_global(self, **d):
        self._globaldefaults.update(d)

    def register_guild(self, **d):
        self._gdefaults.update(d)

    def guild(self, guild):
        return self.guild_from_id(guild.id)

    def guild_from_id(self, gid):
        return _Group(self._store["GUILD"], [gid], self._gdefaults)

    async def all_guilds(self):
        return copy.deepcopy(self._store["GUILD"])

    def __getattr__(self, name):
        return _Value(self._store["GLOBAL"], [name], self._globaldefaults)

    async def all(self):
        out = copy.deepcopy(self._globaldefaults)
        out.update(copy.deepcopy(self._store["GLOBAL"]))
        return out


class _Cmd:
    def __init__(self, fn):
        self.fn = fn

    def command(self, *a, **k):
        return lambda fn: fn

    def group(self, *a, **k):
        return lambda fn: _Cmd(fn)


def _identity_decorator(*a, **k):
    return lambda fn: fn


def install():
    if "redbot" in sys.modules and getattr(sys.modules["redbot"], "_is_stub", False):
        return

    discord = types.ModuleType("discord")

    class HTTPException(Exception):
        pass

    class AllowedMentions:
        @staticmethod
        def none():
            return None

    for name in ("Guild", "Member", "Role", "TextChannel"):
        setattr(discord, name, type(name, (), {}))
    discord.HTTPException = HTTPException
    discord.AllowedMentions = AllowedMentions
    sys.modules["discord"] = discord

    class Cog:
        @staticmethod
        def listener(*a, **k):
            return lambda fn: fn

    commands = types.ModuleType("redbot.core.commands")
    commands.Cog = Cog
    commands.Context = object
    commands.group = lambda *a, **k: (lambda fn: _Cmd(fn))
    commands.guild_only = _identity_decorator
    commands.is_owner = _identity_decorator
    commands.admin_or_permissions = _identity_decorator

    core = types.ModuleType("redbot.core")
    core.Config = FakeConfig
    core.commands = commands

    bot_mod = types.ModuleType("redbot.core.bot")
    bot_mod.Red = object

    chat = types.ModuleType("redbot.core.utils.chat_formatting")
    chat.box = lambda text, lang="": f"```{lang}\n{text}\n```"
    chat.humanize_list = lambda items: ", ".join(items)
    chat.inline = lambda text: f"`{text}`"
    chat.pagify = lambda text, **k: [text]

    utils = types.ModuleType("redbot.core.utils")
    root = types.ModuleType("redbot")
    root._is_stub = True

    sys.modules.update(
        {
            "redbot": root,
            "redbot.core": core,
            "redbot.core.commands": commands,
            "redbot.core.bot": bot_mod,
            "redbot.core.utils": utils,
            "redbot.core.utils.chat_formatting": chat,
        }
    )
    core.utils = utils
    root.core = core
