"""Willkommensnachricht mit GIF für neue Mitglieder (nur wer durch Anti-Raid durchgekommen ist).

Testen ohne dass jemand joint: /config willkommen-test (Vorschau nur für dich oder echt im Kanal).
"""

from __future__ import annotations

import logging
from pathlib import Path

import discord
from discord.ext import commands

from core.bot import LunasBot
from core.config import ASSETS_DIR

log = logging.getLogger(__name__)

WELCOME_GIF = ASSETS_DIR / "join.gif"


def build_welcome(member: discord.Member, gif: Path = WELCOME_GIF) -> tuple[discord.Embed, discord.File | None]:
    """Embed (+ GIF als Datei, falls vorhanden) für ein neues Mitglied."""
    embed = discord.Embed(
        title="Willkommen auf dem Server!",
        description=f"Hallo {member.mention}, wir freuen uns, dich hier zu haben!",
        color=discord.Color.green(),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.set_footer(text=f"Du bist Mitglied Nr. {member.guild.member_count}" if member.guild.member_count else "")

    file = None
    if gif.is_file():
        # Eine Datei kann nur einmal gesendet werden → bei jedem Aufruf neu erzeugen
        file = discord.File(gif, filename="welcome.gif")
        embed.set_image(url="attachment://welcome.gif")
    return embed, file


class Welcome(commands.Cog):
    def __init__(self, bot: LunasBot):
        self.bot = bot

    def channel(self, guild: discord.Guild) -> discord.TextChannel | None:
        channel_id = self.bot.storage.get(guild.id, "welcome_channel")
        channel = guild.get_channel(channel_id) if channel_id else None
        return channel if isinstance(channel, discord.TextChannel) else None

    async def send_welcome(self, member: discord.Member) -> bool:
        """Schickt die Willkommensnachricht in den eingestellten Kanal. True = gesendet."""
        channel = self.channel(member.guild)
        if channel is None:
            return False
        embed, file = build_welcome(member)
        kwargs = {"embed": embed, "file": file} if file else {"embed": embed}
        try:
            await channel.send(**kwargs)
        except discord.HTTPException:
            log.warning("Willkommensnachricht in #%s (%s) fehlgeschlagen", channel, member.guild)
            return False
        return True

    @commands.Cog.listener()
    async def on_member_accepted(self, member: discord.Member):  # Event kommt aus antiraid.py
        await self.send_welcome(member)


async def setup(bot: LunasBot) -> None:
    await bot.add_cog(Welcome(bot))
