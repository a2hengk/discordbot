"""Gemeinsame Test-Helfer.

Der `bot`-Fixture baut einen echten LunasBot mit allen Cogs und einer frischen Test-Datenbank
(temporäre Datei), OHNE sich bei Discord anzumelden. Discord-Objekte (Mitglieder, Kanäle, …)
werden mit Mocks nachgebaut – es wird also nie etwas wirklich an Discord geschickt.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.bot import LunasBot, discover_extensions  # noqa: E402
from core.config import Config  # noqa: E402
from core.db import Database  # noqa: E402
from core.storage import GuildStorage  # noqa: E402

BOT_ID = 999
GUILD_ID = 1000
OWNER_ID = 1


@pytest.fixture
async def bot(tmp_path):
    bot = LunasBot(Config(token="test", dev_guild_id=None))
    bot.loop = asyncio.get_running_loop()  # sonst setzt das erst der Login – bot.dispatch() braucht sie
    bot.db = Database(tmp_path / "test.db")
    bot.storage = GuildStorage(bot.db)
    await bot.db.connect()
    await bot.storage.load()
    for ext in discover_extensions():
        await bot.load_extension(ext)
    bot._connection.user = SimpleNamespace(id=BOT_ID, mention=f"<@{BOT_ID}>")
    yield bot
    await bot.db.close()


def make_role(role_id: int, position: int, name: str = "rolle", **kwargs) -> MagicMock:
    role = MagicMock(spec=discord.Role)
    role.id, role.position, role.name = role_id, position, name
    role.mention = f"<@&{role_id}>"
    role.managed = kwargs.get("managed", False)
    role.is_default.return_value = kwargs.get("default", False)
    role.permissions = kwargs.get("permissions", discord.Permissions.none())
    # Rollen-Vergleich (role >= other) wie bei Discord über die Position
    role.__ge__ = lambda self, other: self.position >= other.position
    role.__gt__ = lambda self, other: self.position > other.position
    role.__lt__ = lambda self, other: self.position < other.position
    role.__le__ = lambda self, other: self.position <= other.position
    return role


def make_guild(member_count: int = 42, bot_top_position: int = 50) -> MagicMock:
    guild = MagicMock(spec=discord.Guild)
    guild.id = GUILD_ID
    guild.name = "Testserver"
    guild.owner_id = OWNER_ID
    guild.member_count = member_count
    guild.features = []
    guild.me = MagicMock(spec=discord.Member)
    guild.me.id = BOT_ID
    guild.me.top_role = make_role(9999, bot_top_position, "Bot")
    guild.me.guild_permissions = discord.Permissions.all()
    guild.default_role = make_role(GUILD_ID, 0, "@everyone", default=True)
    guild.get_channel.return_value = None
    guild.get_member.return_value = None
    guild.get_role.return_value = None
    guild.edit = AsyncMock()
    return guild


def make_member(guild: MagicMock, member_id: int = 123, name: str = "neuling", *, bot: bool = False,
                account_age_days: int = 365, roles: list | None = None, top_position: int = 1) -> MagicMock:
    member = MagicMock(spec=discord.Member)
    member.id = member_id
    member.name = name
    member.display_name = name
    member.mention = f"<@{member_id}>"
    member.bot = bot
    member.guild = guild
    member.display_avatar = SimpleNamespace(url=f"https://cdn.example/{member_id}.png")
    member.created_at = discord.utils.utcnow() - __import__("datetime").timedelta(days=account_age_days)
    member.roles = roles if roles is not None else []
    member.top_role = make_role(member_id + 1, top_position)
    member.send = AsyncMock()
    member.kick = AsyncMock()
    member.ban = AsyncMock()
    member.add_roles = AsyncMock()
    member.remove_roles = AsyncMock()
    member.__str__ = lambda self: name
    return member


def make_text_channel(channel_id: int = 555, guild: MagicMock | None = None) -> MagicMock:
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = channel_id
    channel.mention = f"<#{channel_id}>"
    channel.guild = guild
    channel.send = AsyncMock()
    channel.category_id = None
    return channel


def make_interaction(guild: MagicMock, user: MagicMock, perms: discord.Permissions | None = None) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild
    interaction.guild_id = guild.id
    interaction.user = user
    interaction.permissions = perms or discord.Permissions.none()
    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()
    return interaction
