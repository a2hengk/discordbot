"""Tests für die Willkommensnachricht – vom Join über Anti-Raid bis zur Nachricht im Kanal."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import discord
import pytest

from cogs.welcome import WELCOME_GIF, build_welcome
from tests.conftest import make_guild, make_interaction, make_member, make_text_channel

# ---------- build_welcome: wie die Nachricht aussieht ---------- #


def test_embed_begruesst_das_mitglied():
    member = make_member(make_guild(member_count=42), name="lisa")
    embed, _ = build_welcome(member)
    assert embed.title == "Willkommen auf dem Server!"
    assert member.mention in embed.description
    assert embed.thumbnail.url == member.display_avatar.url
    assert embed.footer.text == "Du bist Mitglied Nr. 42"


def test_gif_wird_angehaengt_wenn_vorhanden():
    assert WELCOME_GIF.is_file(), "assets/join.gif fehlt im Repo"
    embed, file = build_welcome(make_member(make_guild()))
    assert isinstance(file, discord.File)
    assert file.filename == "welcome.gif"
    assert embed.image.url == "attachment://welcome.gif"


def test_ohne_gif_nur_embed(tmp_path):
    embed, file = build_welcome(make_member(make_guild()), gif=tmp_path / "gibts-nicht.gif")
    assert file is None
    assert embed.image.url is None


def test_jedes_mal_eine_neue_datei():
    # Eine discord.File kann nur einmal gesendet werden – zwei Joins dürfen sich keine teilen
    _, first = build_welcome(make_member(make_guild()))
    _, second = build_welcome(make_member(make_guild()))
    assert first is not second


# ---------- send_welcome: wohin die Nachricht geht ---------- #


async def test_ohne_willkommenskanal_wird_nichts_gesendet(bot):
    guild = make_guild()
    assert await bot.get_cog("Welcome").send_welcome(make_member(guild)) is False


async def test_nachricht_landet_im_eingestellten_kanal(bot):
    guild = make_guild()
    channel = make_text_channel(555, guild)
    guild.get_channel.side_effect = lambda cid: channel if cid == 555 else None
    await bot.storage.set(guild.id, "welcome_channel", 555)

    member = make_member(guild)
    assert await bot.get_cog("Welcome").send_welcome(member) is True

    channel.send.assert_awaited_once()
    kwargs = channel.send.await_args.kwargs
    assert member.mention in kwargs["embed"].description
    assert isinstance(kwargs["file"], discord.File)


async def test_geloeschter_kanal_crasht_nicht(bot):
    guild = make_guild()  # get_channel liefert None → Kanal existiert nicht mehr
    await bot.storage.set(guild.id, "welcome_channel", 555)
    assert await bot.get_cog("Welcome").send_welcome(make_member(guild)) is False


async def test_fehlende_rechte_im_kanal_crasht_nicht(bot):
    guild = make_guild()
    channel = make_text_channel(555, guild)
    channel.send.side_effect = discord.Forbidden(AsyncMock(status=403, reason="Forbidden"), "Missing Permissions")
    guild.get_channel.return_value = channel
    await bot.storage.set(guild.id, "welcome_channel", 555)
    assert await bot.get_cog("Welcome").send_welcome(make_member(guild)) is False


# ---------- Join-Ablauf: wer überhaupt begrüßt wird ---------- #


@pytest.fixture
def accepted(bot):
    """Fängt das Event 'member_accepted' ab, das antiraid.py nach bestandenen Checks feuert."""
    with patch.object(bot, "dispatch") as dispatch:
        yield lambda: [c.args[1] for c in dispatch.call_args_list if c.args[0] == "member_accepted"]


async def test_normaler_join_wird_begruesst(bot, accepted):
    member = make_member(make_guild())
    await bot.get_cog("AntiRaid").on_member_join(member)
    assert accepted() == [member]


async def test_join_im_lockdown_wird_nicht_begruesst(bot, accepted):
    guild = make_guild()
    await bot.storage.set(guild.id, "lockdown", {"active": True})
    member = make_member(guild)
    await bot.get_cog("AntiRaid").on_member_join(member)
    assert accepted() == []
    member.kick.assert_awaited_once()


async def test_zu_neuer_account_wird_nicht_begruesst(bot, accepted):
    guild = make_guild()
    await bot.storage.set(guild.id, "antiraid", {"enabled": True, "min_age_days": 7})
    member = make_member(guild, account_age_days=2)
    await bot.get_cog("AntiRaid").on_member_join(member)
    assert accepted() == []
    member.kick.assert_awaited_once()


async def test_alter_account_wird_trotz_mindestalter_begruesst(bot, accepted):
    guild = make_guild()
    await bot.storage.set(guild.id, "antiraid", {"enabled": True, "min_age_days": 7})
    member = make_member(guild, account_age_days=30)
    await bot.get_cog("AntiRaid").on_member_join(member)
    assert accepted() == [member]


async def test_raid_joins_werden_nicht_begruesst(bot, accepted):
    guild = make_guild()
    await bot.storage.set(guild.id, "antiraid", {"enabled": True, "joins": 3, "seconds": 10})
    members = [make_member(guild, member_id=100 + i) for i in range(5)]
    for m in members:
        await bot.get_cog("AntiRaid").on_member_join(m)
    # Die ersten 2 kamen vor dem Raid rein, der 3. löst ihn aus, 4 + 5 werden gekickt
    assert accepted() == members[:2]
    members[3].kick.assert_awaited_once()
    members[4].kick.assert_awaited_once()


async def test_bots_werden_immer_durchgelassen(bot, accepted):
    guild = make_guild()
    await bot.storage.set(guild.id, "lockdown", {"active": True})
    other_bot = make_member(guild, bot=True)
    await bot.get_cog("AntiRaid").on_member_join(other_bot)
    assert accepted() == [other_bot]


async def test_member_accepted_loest_willkommen_aus(bot):
    welcome = bot.get_cog("Welcome")
    member = make_member(make_guild())
    with patch.object(welcome, "send_welcome", AsyncMock()) as send:
        await welcome.on_member_accepted(member)
    send.assert_awaited_once_with(member)


# ---------- /config willkommen-test ---------- #


async def _run_test_command(bot, interaction, oeffentlich=False):
    cog = bot.get_cog("Config")
    await cog.willkommen_test.callback(cog, interaction, oeffentlich)


async def test_testbefehl_ohne_kanal_erklaert_was_fehlt(bot):
    guild = make_guild()
    interaction = make_interaction(guild, make_member(guild))
    await _run_test_command(bot, interaction)
    text = interaction.response.send_message.await_args.args[0]
    assert "/config willkommen" in text


async def test_testbefehl_vorschau_nur_fuer_mich(bot):
    guild = make_guild()
    channel = make_text_channel(555, guild)
    guild.get_channel.return_value = channel
    await bot.storage.set(guild.id, "welcome_channel", 555)
    me = make_member(guild, name="admin")
    interaction = make_interaction(guild, me)

    await _run_test_command(bot, interaction, oeffentlich=False)

    channel.send.assert_not_awaited()  # nichts Öffentliches
    kwargs = interaction.response.send_message.await_args.kwargs
    assert kwargs["ephemeral"] is True
    assert me.mention in kwargs["embed"].description


async def test_testbefehl_oeffentlich_postet_in_den_kanal(bot):
    guild = make_guild()
    channel = make_text_channel(555, guild)
    guild.get_channel.return_value = channel
    await bot.storage.set(guild.id, "welcome_channel", 555)
    me = make_member(guild, name="admin")
    interaction = make_interaction(guild, me)

    await _run_test_command(bot, interaction, oeffentlich=True)

    channel.send.assert_awaited_once()
    assert me.mention in channel.send.await_args.kwargs["embed"].description
    assert "gepostet" in interaction.followup.send.await_args.args[0]
