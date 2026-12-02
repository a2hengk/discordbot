"""Datenbank, Tickets, Logging-Helfer, /help, /userinfo und Utils."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import discord

from cogs.audit_log import diff_attrs, voice_change
from cogs.help import build_help
from cogs.tickets import looks_like_emoji, slug
from cogs.userinfo import build_userinfo
from core.db import MIGRATIONS
from core.utils import format_duration, parse_duration
from tests.conftest import make_guild, make_member


def test_dauer_parsen_und_formatieren():
    assert parse_duration("1h30m") == timedelta(minutes=90)
    assert parse_duration("10x") is None
    assert format_duration(5400) == "1h 30m"


async def test_migrationen_laufen_komplett(bot):
    assert await bot.db.fetchval("PRAGMA user_version") == len(MIGRATIONS)
    tables = {r["name"] for r in await bot.db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"reaction_messages", "reaction_roles", "tickets", "raid_events"} <= tables


async def test_alte_tickets_werden_uebernommen(bot):
    await bot.storage.set(1000, "tickets", {"4242": {"creator": 7, "type": "Allgemeine Anfrage", "claimed_by": 8}})
    await bot.get_cog("Tickets")._import_legacy()
    row = await bot.db.fetchone("SELECT * FROM tickets WHERE channel_id = 4242")
    assert (row["creator_id"], row["type_label"], row["claimed_by"]) == (7, "Allgemeine Anfrage", 8)
    assert bot.storage.get(1000, "tickets") is None


def test_ticket_helfer():
    assert slug("Entbannungs Antrag!") == "entbannungs-antrag"
    assert looks_like_emoji("📝") and looks_like_emoji("<:pepe:123>")
    assert not looks_like_emoji("abc")


async def test_ticket_panel_nutzt_eigene_arten(bot):
    await bot.storage.set(1000, "ticket_types", [{"key": "unban", "label": "Entbannung", "emoji": "📝"}])
    _, view = bot.get_cog("Tickets").panel_message(1000)
    assert [item.custom_id for item in view.children] == ["ticket:open:unban"]


def test_voice_change():
    a, b = SimpleNamespace(mention="<#1>"), SimpleNamespace(mention="<#2>")
    assert voice_change(SimpleNamespace(channel=None), SimpleNamespace(channel=a))[0] == "🔊 Voice beigetreten"
    assert voice_change(SimpleNamespace(channel=a), SimpleNamespace(channel=None))[0] == "🔇 Voice verlassen"
    assert voice_change(SimpleNamespace(channel=a), SimpleNamespace(channel=b))[0] == "🔀 Voice gewechselt"
    assert voice_change(SimpleNamespace(channel=a), SimpleNamespace(channel=a)) is None  # nur gemutet o.ä.


def test_diff_attrs_ignoriert_position():
    before, after = discord.AuditLogDiff(), discord.AuditLogDiff()
    before.name, after.name = "alt", "neu"
    before.position, after.position = 1, 2
    assert diff_attrs(before, after) == ["Name: `alt` → `neu`"]


async def test_help_zeigt_nur_erlaubte_befehle(bot):
    admin = build_help(bot.tree, discord.Permissions.all())
    user = build_help(bot.tree, discord.Permissions.none())
    admin_text = "\n".join(f.value for f in admin.fields)
    user_text = "\n".join(f.value for f in user.fields)
    assert "/ban" in admin_text and "/antinuke status" in admin_text
    assert "/ban" not in user_text and "/automod" not in user_text
    assert "/userinfo" in user_text and "/help" in user_text
    assert "/rank" not in admin_text  # Leveling ist raus
    assert len(admin) <= 6000  # Discord-Limit für ein Embed


async def test_userinfo_zeigt_mod_infos_nur_fuer_mods(bot):
    guild = make_guild()
    member = make_member(guild)
    member.color, member.nick, member.premium_since = discord.Color.default(), None, None
    member.joined_at = discord.utils.utcnow()
    member.is_timed_out.return_value = False
    member.__str__ = lambda self: "neuling"
    await bot.db.execute("INSERT INTO mod_cases (guild_id, user_id, moderator_id, action, created_at) "
                         "VALUES (?, ?, 1, 'warn', 100)", (guild.id, member.id))

    mod_view = await build_userinfo(bot, guild, member, show_mod_info=True)
    user_view = await build_userinfo(bot, guild, member, show_mod_info=False)
    assert any("Aktive Verwarnungen: **1**" in f.value for f in mod_view.fields)
    assert not any(f.name == "🛡️ Moderation" for f in user_view.fields)
