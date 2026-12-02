"""Fehlerbehandlung für Slash-Commands: darf selbst nie abstürzen."""

from __future__ import annotations

from types import SimpleNamespace

import discord
from discord import app_commands

from tests.conftest import make_guild, make_interaction, make_member


def _http_error(cls, status: int, code: int, message: str):
    return cls(SimpleNamespace(status=status, reason=message), {"code": code, "message": message})


def _interaction():
    guild = make_guild()
    interaction = make_interaction(guild, make_member(guild))
    interaction.command = SimpleNamespace(name="Userinfo")
    interaction.response.is_done = lambda: False
    return interaction


async def test_abgelaufene_interaktion_wird_nur_geloggt(bot, caplog):
    # Genau der Fall aus dem Log: Klick kam nach einem Verbindungsabbruch zu spät an
    expired = _http_error(discord.NotFound, 404, 10062, "Unknown interaction")
    error = app_commands.CommandInvokeError(SimpleNamespace(name="Userinfo"), expired)
    interaction = _interaction()

    await bot.on_app_command_error(interaction, error)

    interaction.response.send_message.assert_not_awaited()  # kein zweiter Versuch auf den toten Klick
    assert "abgelaufen" in caplog.text


async def test_fehlermeldung_die_nicht_ankommt_crasht_nicht(bot):
    interaction = _interaction()
    interaction.response.send_message.side_effect = _http_error(discord.NotFound, 404, 10062, "Unknown interaction")
    error = app_commands.CommandInvokeError(SimpleNamespace(name="x"), RuntimeError("kaputt"))

    await bot.on_app_command_error(interaction, error)  # darf keine Exception werfen


async def test_normale_fehler_bekommen_weiter_eine_meldung(bot):
    interaction = _interaction()
    error = app_commands.CommandInvokeError(SimpleNamespace(name="x"), RuntimeError("kaputt"))
    await bot.on_app_command_error(interaction, error)
    assert "schiefgelaufen" in interaction.response.send_message.await_args.args[0]
