"""Automod-Grenzwerte, Anti-Raid-Massenaktion und Anti-Nuke."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from cogs.antinuke import NukeTracker, summarize
from cogs.automod import SpamTracker, forbidden_links, has_invite, is_exempt_channel, too_much_caps
from tests.conftest import OWNER_ID, make_guild, make_interaction, make_member, make_role

# ---------- Automod ---------- #


def test_automod_erkennungen():
    assert has_invite("komm auf discord.gg/abc")
    assert forbidden_links("https://evil.com/x https://www.youtube.com", ["youtube.com"]) == ["evil.com"]
    assert too_much_caps("DAS IST VIEL ZU LAUT HIER")
    assert not too_much_caps("DAS IST VIEL zu laut", percent=100)  # 100 % → alles groß nötig
    assert not too_much_caps("Hallo zusammen, wie geht's?")


def test_spam_tracker_mit_eigenen_grenzen():
    tracker = SpamTracker.new({"spam_messages": 3, "spam_seconds": 2})
    assert not tracker.hit("a", 0.0)
    assert not tracker.hit("b", 0.5)
    assert tracker.hit("c", 1.0)          # 3 in 1 s → Spam
    slow = SpamTracker.new({"spam_messages": 3, "spam_seconds": 2})
    for i, t in enumerate((0.0, 5.0, 10.0)):
        assert not slow.hit(f"m{i}", t)   # langsam genug


def test_spam_tracker_gleiche_nachricht():
    tracker = SpamTracker.new({"duplicate_count": 2})
    assert not tracker.hit("Kauft meinen Kram", 0)
    assert tracker.hit("kauft meinen kram ", 3)


def test_ausnahme_gilt_fuer_kategorie_und_threads():
    channel = SimpleNamespace(id=1, category_id=10)
    thread = SimpleNamespace(id=2, parent=SimpleNamespace(id=1, category_id=10))
    assert is_exempt_channel(channel, [10])
    assert is_exempt_channel(thread, [1])
    assert is_exempt_channel(thread, [10])
    assert not is_exempt_channel(channel, [99])


async def test_automod_ignoriert_ausgenommene_rolle(bot):
    guild = make_guild()
    vip = make_role(77, 3)
    member = make_member(guild, roles=[vip])
    message = MagicMock(spec=discord.Message)
    message.guild, message.author = guild, member
    message.channel = MagicMock()
    message.channel.id, message.channel.category_id, message.channel.parent = 5, None, None
    message.channel.permissions_for.return_value = discord.Permissions.none()

    automod = bot.get_cog("Automod")
    assert automod.exempt(message) is False
    await bot.storage.set(guild.id, "automod_exempt", {"channels": [], "roles": [77]})
    assert automod.exempt(message) is True


# ---------- Anti-Raid: Massenaktion aus dem Alarm ---------- #


async def test_raid_buttons_kicken_alle_verdaechtigen_einmal(bot):
    guild = make_guild()
    suspects = [make_member(guild, member_id=200 + i) for i in range(3)]
    guild.get_member.side_effect = lambda uid: next((m for m in suspects if m.id == uid), None)
    event_id = await bot.db.execute("INSERT INTO raid_events (guild_id, user_ids, created_at) VALUES (?, ?, 0)",
                                    (guild.id, json.dumps([m.id for m in suspects])))
    mod = make_member(guild, member_id=OWNER_ID, top_position=40)
    guild.owner = mod
    interaction = make_interaction(guild, mod, discord.Permissions(kick_members=True))
    interaction.message = None

    cog = bot.get_cog("AntiRaid")
    await cog.handle_raid_action(interaction, event_id, "kick")
    for m in suspects:
        m.kick.assert_awaited_once()
    assert await bot.db.fetchval("SELECT COUNT(*) FROM mod_cases WHERE action = 'kick'") == 3

    # zweiter Klick macht nichts doppelt
    interaction2 = make_interaction(guild, mod, discord.Permissions(kick_members=True))
    await cog.handle_raid_action(interaction2, event_id, "kick")
    assert "Schon erledigt" in interaction2.response.send_message.await_args.args[0]
    for m in suspects:
        m.kick.assert_awaited_once()


async def test_raid_button_ohne_rechte(bot):
    guild = make_guild()
    interaction = make_interaction(guild, make_member(guild), discord.Permissions.none())
    await bot.get_cog("AntiRaid").handle_raid_action(interaction, 1, "ban")
    assert "Rechte" in interaction.response.send_message.await_args.args[0]


async def test_raid_pausiert_einladungen_wenn_eingestellt(bot):
    guild = make_guild()
    await bot.storage.set(guild.id, "antiraid", {"enabled": True, "joins": 2, "seconds": 10, "pause_invites": True})
    cog = bot.get_cog("AntiRaid")
    for i in range(2):
        await cog.on_member_join(make_member(guild, member_id=300 + i))
    assert "invites_disabled_until" in guild.edit.await_args.kwargs
    assert cog.raid_active(guild.id)


# ---------- Anti-Nuke ---------- #


def test_nuke_tracker_zeitfenster():
    t = NukeTracker()
    assert t.hit(1, 5, "Kanal gelöscht", 0, limit=3, window=10) is None
    assert t.hit(1, 5, "Kanal gelöscht", 1, limit=3, window=10) is None
    assert t.hit(1, 5, "Bann", 2, limit=3, window=10) == ["Kanal gelöscht", "Kanal gelöscht", "Bann"]
    # nach Auslösen wieder bei 0
    assert t.hit(1, 5, "Bann", 3, limit=3, window=10) is None
    # zu langsam → nie
    slow = NukeTracker()
    assert all(slow.hit(1, 5, "x", i * 20, limit=3, window=10) is None for i in range(10))


def test_summarize():
    assert summarize(["Bann", "Bann", "Kick"]) == "2× Bann, 1× Kick"


def _entry(guild, user_id, action=discord.AuditLogAction.channel_delete):
    return SimpleNamespace(guild=guild, user_id=user_id, action=action)


async def test_antinuke_entfernt_rollen_des_taeters(bot):
    guild = make_guild()
    admin_role = make_role(70, 30, "Admin")
    nuker = make_member(guild, member_id=666, roles=[admin_role], top_position=30)
    guild.get_member.return_value = nuker
    await bot.storage.set(guild.id, "antinuke", {"enabled": True, "limit": 3, "seconds": 60})

    cog = bot.get_cog("AntiNuke")
    for _ in range(3):
        await cog.on_audit_log_entry_create(_entry(guild, nuker.id))
    nuker.remove_roles.assert_awaited_once()
    assert admin_role in nuker.remove_roles.await_args.args
    assert await bot.db.fetchval("SELECT COUNT(*) FROM mod_cases WHERE action = 'antinuke'") == 1


async def test_antinuke_ignoriert_owner_vertraute_und_harmloses(bot):
    guild = make_guild()
    trusted = make_member(guild, member_id=50)
    await bot.storage.set(guild.id, "antinuke", {"enabled": True, "limit": 2, "seconds": 60, "trusted": [50]})
    cog = bot.get_cog("AntiNuke")
    cog.stop_nuker = AsyncMock()
    for _ in range(5):
        await cog.on_audit_log_entry_create(_entry(guild, OWNER_ID))
        await cog.on_audit_log_entry_create(_entry(guild, trusted.id))
        await cog.on_audit_log_entry_create(_entry(guild, 77, discord.AuditLogAction.message_pin))
    cog.stop_nuker.assert_not_awaited()


async def test_antinuke_einstellungen_nur_fuer_owner(bot):
    guild = make_guild()
    admin = make_member(guild, member_id=2)
    interaction = make_interaction(guild, admin, discord.Permissions(administrator=True))
    cog = bot.get_cog("AntiNuke")
    await cog.einstellen.callback(cog, interaction, aktiv=False)
    assert "Owner" in interaction.response.send_message.await_args.args[0]
    assert bot.storage.get(guild.id, "antinuke") is None
