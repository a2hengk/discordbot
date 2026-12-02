from __future__ import annotations

from types import SimpleNamespace

import discord
import pytest

from cogs.reaction_roles import build_embed, emoji_key, parse_message_ref, parse_role_pairs
from tests.conftest import BOT_ID, make_guild, make_member, make_role


def test_emoji_key_unicode_mit_und_ohne_variation_selector():
    assert emoji_key("❤️") == emoji_key("❤") == "❤"
    assert emoji_key(discord.PartialEmoji(name="❤️")) == "❤"


def test_emoji_key_server_emoji_ueber_id():
    assert emoji_key("<:pepe:1234567890123456789>") == "1234567890123456789"
    assert emoji_key("<a:dance:1111111111111111111>") == "1111111111111111111"
    assert emoji_key(discord.PartialEmoji(name="umbenannt", id=1234567890123456789)) == "1234567890123456789"


def test_parse_message_ref():
    assert parse_message_ref("https://discord.com/channels/1/22/333") == (22, 333)
    assert parse_message_ref("https://ptb.discord.com/channels/1/22/333") == (22, 333)
    assert parse_message_ref(" 333 ") == (None, 333)
    with pytest.raises(ValueError):
        parse_message_ref("quatsch")


def test_parse_role_pairs():
    text = "🎮 <@&11> 🎨<@&22>  <:pepe:99> <@&33>"
    assert parse_role_pairs(text) == [("🎮", 11), ("🎨", 22), ("<:pepe:99>", 33)]
    assert parse_role_pairs("keine rollen hier") == []


def test_embed_listet_alle_rollen():
    embed = build_embed("Spiele", "Wähl aus", [("🎮", 11), ("🎨", 22)])
    assert "🎮 → <@&11>" in embed.description and "🎨 → <@&22>" in embed.description
    assert embed.description.startswith("Wähl aus")


def _payload(message_id, emoji, user_id, member=None):
    return SimpleNamespace(guild_id=1000, message_id=message_id, user_id=user_id,
                           emoji=discord.PartialEmoji(name=emoji), member=member)


async def _setup_mapping(bot, guild, role):
    cog = bot.get_cog("ReactionRoles")
    message = SimpleNamespace(id=777, guild=guild, channel=SimpleNamespace(id=555))
    await cog._add_entry(message, emoji_key("🎮"), "🎮", role)
    bot.get_guild = lambda gid: guild if gid == guild.id else None
    guild.get_role.side_effect = lambda rid: role if rid == role.id else None
    return cog


async def test_reaktion_gibt_und_nimmt_rolle(bot):
    guild, role = make_guild(), make_role(11, 5, "Gamer")
    cog = await _setup_mapping(bot, guild, role)
    member = make_member(guild)
    guild.get_member.return_value = member

    await cog.on_raw_reaction_add(_payload(777, "🎮", member.id, member))
    member.add_roles.assert_awaited_once_with(role, reason="Reaktionsrolle")

    member.roles = [role]
    await cog.on_raw_reaction_remove(_payload(777, "🎮", member.id))
    member.remove_roles.assert_awaited_once()


async def test_falsches_emoji_oder_bot_reaktion_tut_nichts(bot):
    guild, role = make_guild(), make_role(11, 5)
    cog = await _setup_mapping(bot, guild, role)
    member = make_member(guild)
    await cog.on_raw_reaction_add(_payload(777, "🎨", member.id, member))       # anderes Emoji
    await cog.on_raw_reaction_add(_payload(888, "🎮", member.id, member))       # andere Nachricht
    await cog.on_raw_reaction_add(_payload(777, "🎮", BOT_ID, member))          # Bot selbst
    member.add_roles.assert_not_awaited()


async def test_rolle_ueber_dem_bot_wird_nicht_vergeben(bot):
    guild, role = make_guild(bot_top_position=5), make_role(11, 10)
    cog = await _setup_mapping(bot, guild, role)
    member = make_member(guild)
    await cog.on_raw_reaction_add(_payload(777, "🎮", member.id, member))
    member.add_roles.assert_not_awaited()


async def test_zuordnung_ueberlebt_neustart_und_wird_aufgeraeumt(bot):
    guild, role = make_guild(), make_role(11, 5)
    cog = await _setup_mapping(bot, guild, role)

    cog.mapping.clear()
    await cog.cog_load()  # wie nach einem Neustart: aus der DB laden
    assert cog.mapping == {777: {"🎮": 11}}

    await cog.on_raw_message_delete(SimpleNamespace(message_id=777))
    assert 777 not in cog.mapping
    assert await bot.db.fetchval("SELECT COUNT(*) FROM reaction_roles") == 0


async def test_geloeschte_rolle_wird_aus_zuordnung_entfernt(bot):
    guild, role = make_guild(), make_role(11, 5)
    cog = await _setup_mapping(bot, guild, role)
    await cog.on_guild_role_delete(role)
    assert cog.mapping == {}
