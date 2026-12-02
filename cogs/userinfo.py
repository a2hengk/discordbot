"""/userinfo – und dasselbe per Rechtsklick auf einen User (Apps → Userinfo).

Für alle: Konto-Alter, Beitritt, Rollen. Wer "Mitglieder moderieren" hat, sieht zusätzlich
Verwarnungen und Mod-Fälle aus der Datenbank.
"""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from core.bot import LunasBot

MAX_ROLES_SHOWN = 30


async def build_userinfo(bot: LunasBot, guild: discord.Guild, user: discord.User | discord.Member,
                         show_mod_info: bool) -> discord.Embed:
    member = user if isinstance(user, discord.Member) else guild.get_member(user.id)
    color = member.color if member and member.color.value else discord.Color.blurple()
    embed = discord.Embed(title=f"{'🤖 ' if user.bot else ''}{user}", color=color)
    embed.set_thumbnail(url=user.display_avatar.url)
    embed.add_field(name="ID", value=f"`{user.id}`")
    embed.add_field(name="Erwähnung", value=user.mention)
    embed.add_field(name="Konto erstellt",
                    value=f"{discord.utils.format_dt(user.created_at, 'D')}\n{discord.utils.format_dt(user.created_at, 'R')}")

    if member is None:
        embed.description = "_Ist (gerade) nicht auf diesem Server._"
    else:
        if member.nick:
            embed.add_field(name="Nickname", value=member.nick)
        if member.joined_at:
            embed.add_field(name="Beigetreten",
                            value=f"{discord.utils.format_dt(member.joined_at, 'D')}\n"
                                  f"{discord.utils.format_dt(member.joined_at, 'R')}")
        if member.premium_since:
            embed.add_field(name="Booster seit", value=discord.utils.format_dt(member.premium_since, "R"))
        if member.is_timed_out() and member.timed_out_until:
            embed.add_field(name="🔇 Timeout bis", value=discord.utils.format_dt(member.timed_out_until, "F"))

        roles = [r for r in reversed(member.roles) if not r.is_default()]
        shown = " ".join(r.mention for r in roles[:MAX_ROLES_SHOWN]) or "—"
        if len(roles) > MAX_ROLES_SHOWN:
            shown += f" … (+{len(roles) - MAX_ROLES_SHOWN})"
        embed.add_field(name=f"Rollen ({len(roles)})", value=shown[:1024], inline=False)

    if show_mod_info:
        stats = await bot.db.fetchone(
            """SELECT COUNT(*) AS total,
                      SUM(action = 'warn' AND active = 1) AS warns,
                      MAX(created_at) AS last
               FROM mod_cases WHERE guild_id = ? AND user_id = ?""",
            (guild.id, user.id),
        )
        if stats and stats["total"]:
            embed.add_field(
                name="🛡️ Moderation",
                value=f"Aktive Verwarnungen: **{stats['warns'] or 0}**\n"
                      f"Fälle insgesamt: **{stats['total']}** · letzter <t:{stats['last']}:R>\n"
                      f"Details: `/verlauf`",
                inline=False,
            )
        else:
            embed.add_field(name="🛡️ Moderation", value="✨ Keine Mod-Fälle", inline=False)

    embed.set_footer(text=f"Angefragt in {guild.name}")
    return embed


class UserInfo(commands.Cog):
    def __init__(self, bot: LunasBot):
        self.bot = bot
        self.context_menu = app_commands.ContextMenu(name="Userinfo", callback=self.userinfo_context)
        self.context_menu.guild_only = True

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.context_menu)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.context_menu.name, type=self.context_menu.type)

    async def _send(self, interaction: discord.Interaction, user: discord.User | discord.Member) -> None:
        is_mod = interaction.permissions.moderate_members
        embed = await build_userinfo(self.bot, interaction.guild, user, show_mod_info=is_mod)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="userinfo", description="Infos zu einem User (Konto-Alter, Beitritt, Rollen …).")
    @app_commands.describe(user="Wen? (leer = du selbst)")
    @app_commands.guild_only()
    async def userinfo(self, interaction: discord.Interaction, user: discord.User | None = None):
        await self._send(interaction, user or interaction.user)

    async def userinfo_context(self, interaction: discord.Interaction, user: discord.User) -> None:
        await self._send(interaction, user)


async def setup(bot: LunasBot) -> None:
    await bot.add_cog(UserInfo(bot))
